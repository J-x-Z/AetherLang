// Differential failure prefixes and the private ABI 1 collision guards.
// Only this test mutates an opaque model, to force a matching layout token.
#include "device.h"
#include <assert.h>
#include <string.h>
#ifdef NDEBUG
#error run with assertions
#endif

static AVSpec spec;
static AVReg regs[64];
static AVDispatch const io=avd_bank_mmio_arm64;

static void put32(uint8_t *p,uint32_t value) {
    for(unsigned j=0;j<4;j++) p[spec.endian?3-j:j]=(uint8_t)(value>>(8*j));
}

static void prefixes(AVDevice *d) {
    // Stop on the first error after each possible length of a bank traversal.
    // Compare every slot, including those preceding and following the error.
    for(unsigned cut=0;cut<=64;cut++) {
        uint64_t expected[64];
        uint8_t before[6];
        _Alignas(8) uint8_t bytes[6];
        for(unsigned j=0;j<64;j++) expected[j]=regs[j].initial;
        assert(!asdev_reset(d) && !asdev_start(d,0));
        for(unsigned j=0;j<cut;j++) {
            unsigned i=(j*29)&63;
            uint32_t value=UINT32_C(0xfad07265)^(j*7919+cut);
            bytes[0]=0x67; bytes[5]=0xc7;
            put32(bytes+1,value);
            memcpy(before,bytes,6);
            assert(!io(d,spec.base+i*4,4,1,bytes+1) && !memcmp(bytes,before,6));
            memset(bytes+1,0,4);
            assert(!io(d,spec.base+i*4,4,0,bytes+1) && !memcmp(bytes,before,6));
            expected[i]=value;
        }
        memset(bytes,0x53,6);
        memcpy(before,bytes,6);
        uint64_t addr=spec.base+4*((cut*29)&63);
        switch(cut%8) {
        case 0: assert(io(d,addr+3,4,1,bytes+1)==AS_RANGE); break;
        case 1: assert(io(d,addr,UINT32_MAX,1,bytes+1)==AS_RANGE); break;
        case 2: assert(io(d,addr,4,UINT32_MAX,bytes+1)==AS_INVALID); break;
        case 3: assert(io(NULL,addr+1,0,0,bytes+1)==AS_INVALID); break;
        case 4: assert(io(d,addr+2,4,0,NULL)==AS_INVALID); break;
        case 5: assert(io(d,addr^(UINT64_C(1)<<63),4,0,bytes+1)==AS_RANGE); break;
        case 6: assert(io(NULL,spec.base-1,0,2,NULL)==AS_RANGE); break;
        default: assert(io(d,spec.base+256,4,1,bytes+1)==AS_RANGE); break;
        }
        assert(!memcmp(before,bytes,6));
        for(unsigned i=0;i<64;i++) {
            AVReg r;
            uint64_t value;
            assert(!asdev_debug(d,i,&r,&value) && value==expected[i]);
        }
    }
}

static void collide(AVDevice *d) {
    _Static_assert(sizeof(AVSpec)==72, "AVD1 prefix");
    uint64_t token=avd_bank_layout;
    AVSpec s;
    uint64_t layout;
    uint32_t n;
    assert(!asdev_caps(d,&s,&n,&layout) && n==64 && layout!=token);
    memcpy((uint8_t *)(void *)d+sizeof(AVSpec),&token,sizeof token);
    assert(!asdev_caps(d,&s,&n,&layout) && layout==token);
    assert(!asdev_start(d,0));
}

static void fallbacks(void) {
    AVDevice *d;
    AVReg r;
    AVMessage msg;
    uint64_t v;
    uint8_t p[4],q[4];
    AVSpec other=spec;
    other.base^=spec.span;
    assert(!asdev_new(&other,regs,64,&d));
    collide(d);
    put32(p,7);
    assert(io(d,spec.base,4,1,p)==AS_RANGE);
    assert(!asdev_debug(d,0,&r,&v) && v==regs[0].initial);
    assert(!asdev_close(d));

    // Zero tag on a real mixed device. Each successful access must retain
    // exactly one effect, including when it arrives through the tail edge.
    regs[0]=(AVReg){0x4321,0xff,0,4,AV_RC,AV_STORAGE};
    regs[1]=(AVReg){0xffff,0xff,4,4,AV_W1C,AV_STORAGE};
    regs[2]=(AVReg){0,UINT32_MAX,8,4,AV_WO,AV_TX};
    regs[3]=(AVReg){0,UINT32_MAX,12,4,AV_RO,AV_RX};
    assert(!asdev_new(&spec,regs,64,&d));
    collide(d);
    assert(io(d,spec.base,4,1,p)==AS_PERMISSION);
    assert(!io(d,spec.base,4,0,p));
    put32(q,0x4321);
    assert(!memcmp(p,q,4) && !asdev_debug(d,0,&r,&v) && v==0x4300);
    put32(p,0x80a5);
    assert(!io(d,spec.base+4,4,1,p) && !asdev_debug(d,1,&r,&v) && v==0xff5a);
    assert(io(d,spec.base+8,4,0,p)==AS_PERMISSION);
    assert(!io(d,spec.base+8,4,1,p) && !asdev_take(d,&msg) && msg.value==0x80a5);
    assert(!asdev_finish(d,msg.ticket,1,0) && asdev_take(d,&msg)==AS_EMPTY);
    assert(!asdev_offer(d,0xabcdef12));
    assert(io(d,spec.base+13,4,0,p)==AS_RANGE);
    assert(!io(d,spec.base+12,4,0,p));
    put32(q,0xabcdef12);
    assert(!memcmp(p,q,4) && io(d,spec.base+12,4,0,p)==AS_EMPTY && !memcmp(p,q,4));
    assert(!asdev_close(d));
}

int main(void) {
    AVDevice *d;
    uint32_t count;
    uint64_t layout,v;
    assert(asdev_abi()==1 && !avd_bank_new(&d));
    assert(!asdev_caps(d,&spec,&count,&layout) && count==64 && layout==avd_bank_layout);
    for(unsigned i=0;i<count;i++) assert(!asdev_debug(d,i,&regs[i],&v));
    prefixes(d);
    assert(!asdev_close(d));
    fallbacks();
}
