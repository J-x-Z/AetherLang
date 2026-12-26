// Separate translation unit and per-instance state. This C control implements
// the exact generated bank's access contract, independent of AVDevice internals.
#include "device.h"
#include <assert.h>
#include <stddef.h>
#include <stdlib.h>
#ifdef AETHER_MMIO_PEERS
#include "cbank/device.h"
int32_t mmio_rust(AVDevice *,uint64_t,uint32_t,uint32_t,uint8_t *);
#endif
#include <string.h>

typedef struct {
    uint64_t layout;
    uint32_t phase;
    uint64_t slot[64];
} CBank;
_Static_assert(offsetof(CBank,slot)==16 && sizeof(CBank)==528,"C and Rust checked layout");

int32_t mmio_checked(AVDevice *opaque, uint64_t addr, uint32_t width,
                     uint32_t write, uint8_t *bytes) {
    CBank *b=(CBank *)(void *)opaque;
    if(addr<avd_bank_base || addr-avd_bank_base>=256) return AS_RANGE;
    if(!b || !bytes || write>1) return AS_INVALID;
    if(b->layout!=avd_bank_layout) return AS_VERSION;
    if((addr&3) || width!=4) return AS_RANGE;
    if(b->phase!=AV_RUNNING) return AS_STATE;
    uint32_t i=(uint32_t)(addr-avd_bank_base)/4;
    if(write) {
        b->slot[i]=(uint32_t)bytes[0] | ((uint32_t)bytes[1]<<8) |
                   ((uint32_t)bytes[2]<<16) | ((uint32_t)bytes[3]<<24);
    } else {
        uint32_t x=(uint32_t)b->slot[i];
        for(unsigned j=0;j<4;j++) bytes[j]=(uint8_t)(x>>(j*8));
    }
    return 0;
}

static void compare(AVDevice *d,CBank *b,uint64_t addr,uint32_t n,uint32_t wr) {
    CBank saved=*b;
    const uint8_t bytes[6]={0x81,0x02,0x04,0xab,0xfa,0x90};
    _Alignas(8) uint8_t expected[6];
    memcpy(expected,bytes,sizeof expected);
    int rc=mmio_checked((AVDevice *)(void *)b,addr,n,wr,expected+1);
    if(rc) assert(!memcmp(bytes,expected,sizeof bytes) && !memcmp(saved.slot,b->slot,sizeof b->slot));
    const AVDispatch paths[]={avd_bank_mmio,
#ifdef AETHER_DIRECT_IR
        avd_bank_mmio_ir,
#endif
#ifdef AETHER_DIRECT_ARM64
        avd_bank_mmio_arm64,
#endif
#ifdef AETHER_MMIO_PEERS
        avd_cbank_mmio,mmio_rust,
#endif
    };
    for(size_t k=0;k<sizeof paths/sizeof paths[0];k++) {
        _Alignas(8) uint8_t actual[6];
        memcpy(actual,bytes,sizeof actual);
        AVDevice *tested=d;
#ifdef AETHER_MMIO_PEERS
        if(paths[k]==mmio_rust) tested=(AVDevice *)(void *)&saved;
#endif
        assert(paths[k](tested,addr,n,wr,actual+1)==rc);
        assert(!memcmp(expected,actual,sizeof expected));
#ifdef AETHER_MMIO_PEERS
        if(paths[k]==mmio_rust) assert(!memcmp(saved.slot,b->slot,sizeof b->slot));
#endif
    }
    if(rc && addr>=avd_bank_base && addr-avd_bank_base<256) {
        AVReg r;
        uint64_t v;
        uint32_t i=(uint32_t)(addr-avd_bank_base)/4;
        assert(!asdev_debug(d,i,&r,&v) && v==b->slot[i]);
    }
}

AVDevice *mmio_checked_new(AVDevice *d) {
    CBank *b=calloc(1,sizeof *b);
    assert(b);
    AVSpec s;
    uint32_t n;
    assert(!asdev_caps(d,&s,&n,&b->layout) && b->layout==avd_bank_layout);
    assert(n==64 && s.base==avd_bank_base && !s.endian);
    for(unsigned i=0;i<n;i++) {
        AVReg r;
        assert(!asdev_debug(d,i,&r,&b->slot[i]));
        assert(r.offset==4*i && r.width==4 && r.access==AV_RW &&
               r.role==AV_STORAGE && r.mask==UINT32_MAX && !r.initial && !b->slot[i]);
    }
    AVDevice *c=(AVDevice *)(void *)b;
    const AVDispatch controls[]={mmio_checked,
#ifdef AETHER_MMIO_PEERS
        mmio_rust,
#endif
    };
    for(size_t k=0;k<sizeof controls/sizeof controls[0];k++) {
        uint8_t p[4]={1,2,3,4};
        assert(controls[k](NULL,s.base,4,1,p)==AS_INVALID);
        assert(controls[k](c,s.base,4,1,NULL)==AS_INVALID);
        b->layout^=1;
        assert(controls[k](c,s.base,4,1,p)==AS_VERSION && !b->slot[0]);
        b->layout^=1;
    }
    for(unsigned step=0;step<3;step++) {
        b->phase=step==0 ? AV_CONFIG : step==1 ? AV_RUNNING : AV_SUSPENDED;
        if(step==1) assert(!asdev_start(d,0));
        if(step==2) assert(!asdev_suspend(d));
        const uint32_t widths[]={0,1,2,3,4,5,8,UINT32_MAX};
        for(int off=-1;off<=256;off++) for(unsigned wr=0;wr<=2;wr++)
            for(size_t w=0;w<sizeof widths/sizeof widths[0];w++)
                compare(d,b,avd_bank_base+off,widths[w],wr);
        compare(d,b,UINT64_MAX,4,1);
        compare(d,b,avd_bank_base+(UINT64_C(1)<<32),4,1);
    }
    assert(!asdev_resume(d));
    b->phase=AV_RUNNING;
    for(unsigned i=0;i<n;i++) {
        AVReg r;
        uint64_t v;
        assert(!asdev_debug(d,i,&r,&v) && v==b->slot[i] && v==UINT32_C(0xfaab0402));
    }
    return c;
}
