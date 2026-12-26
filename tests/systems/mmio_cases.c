// The same generated ABI is tested against the generic and selected paths.
// Keep byte canaries on both sides, including when a call fails.
#include "device.h"
#include <assert.h>
#ifdef AETHER_MMIO_PEERS
#include "cbank/device.h"
#endif
#include <string.h>
#ifdef AETHER_MMIO_CHECKED
#include <stdio.h>
#endif
#ifdef NDEBUG
#error run with assertions
#endif

static AVSpec s;
static AVReg regs[64];
static uint32_t count;
static int selected(AVDevice *d,uint64_t addr,uint32_t n,uint32_t wr,uint8_t *p) {
    for(uint32_t i=0;i<count;i++)
        if(addr==s.base+regs[i].offset)
            return asdev_selected(d,avd_bank_layout,i,addr,n,wr,p);
    return asdev_selected(d,avd_bank_layout,count,addr,n,wr,p);
}

static void check(AVDevice *d,AVDispatch io) {
    _Alignas(8) uint8_t p[10];
    uint8_t before[10],snapshot[80+64*8];
    AVReg r;
    uint64_t v,expect[64];
    memset(p,0xa5,sizeof p);
    memcpy(before,p,sizeof p);
    assert(io(d,s.base,regs[0].width,0,p+1)==AS_STATE);
    assert(io(d,s.base,0,1,p+1)==AS_RANGE);
    assert(io(d,s.base,1,2,p+1)==AS_INVALID);
    assert(io(NULL,s.base,1,0,p+1)==AS_INVALID);
    assert(io(d,s.base,1,0,NULL)==AS_INVALID);
    assert(io(d,s.base-1,1,0,p+1)==AS_RANGE);
    assert(io(d,s.base+(UINT64_C(1)<<32),1,0,p+1)==AS_RANGE);
    assert(io(d,UINT64_MAX,1,0,p+1)==AS_RANGE);
    assert(asdev_selected(d,avd_bank_layout^1,0,s.base,1,0,p+1)==AS_VERSION);
    assert(asdev_selected(d,avd_bank_layout,UINT32_MAX,s.base,1,0,p+1)==AS_RANGE);
    assert(asdev_selected(d,avd_bank_layout,0,s.base+1,regs[0].width,0,p+1)==AS_RANGE);
    assert(!memcmp(p,before,sizeof p) && !asdev_start(d,0));
    for(uint32_t i=0;i<count;i++) {
        const uint64_t addr=s.base+regs[i].offset;
        const uint32_t w=regs[i].width;
        uint64_t x=0;
        assert(!asdev_debug(d,i,&r,&v) && v==regs[i].initial);
        for(uint32_t j=0;j<w;j++) {
            uint8_t b=(uint8_t)(0xf3u+31*i+17*j);
            p[1+(s.endian?w-1-j:j)]=b;
            x|=(uint64_t)b<<(8*j);
        }
        memcpy(before,p,sizeof p);
        assert(io(d,addr,w+1,1,p+1)==AS_RANGE);
        if(w>1) assert(io(d,addr+1,w,0,p+1)==AS_RANGE);
        if(i+1<count && addr+w<s.base+regs[i+1].offset)
            assert(io(d,addr+w,w,0,p+1)==AS_RANGE);
        assert(!memcmp(p,before,sizeof p));
        int ok=r.access!=AV_RO && r.access!=AV_RC;
        assert(io(d,addr,w,1,p+1)==(ok?AS_OK:AS_PERMISSION));
        assert(!memcmp(p,before,sizeof p));
        if(ok) v=r.access==AV_W1C ? v&~(x&r.mask) : (v&~r.mask)|(x&r.mask);
        assert(!asdev_debug(d,i,&r,&expect[i]) && expect[i]==v);
        memset(p,0x4f,sizeof p);
        memcpy(before,p,sizeof p);
        int readable=r.access!=AV_WO;
        assert(io(d,addr,w,0,p+1)==(readable?AS_OK:AS_PERMISSION));
        if(readable) for(uint32_t j=0;j<w;j++)
            before[1+(s.endian?w-1-j:j)]=(uint8_t)(v>>(8*j));
        assert(!memcmp(p,before,sizeof p));
        if(r.access==AV_RC) expect[i]&=~r.mask;
    }
    uint64_t end=s.base+regs[count-1].offset+regs[count-1].width;
    assert(io(d,end,regs[count-1].width,1,p+1)==AS_RANGE);
    assert(!asdev_suspend(d));
    assert(io(d,s.base,regs[0].width,1,p+1)==AS_STATE);
    assert(!memcmp(p,before,sizeof p));
    uint32_t size=asdev_snapshot_size(d);
    assert(size==80+count*8 && !asdev_save(d,snapshot,size));
    static uint8_t reference[sizeof snapshot];
    static uint32_t reference_size;
    if(!reference_size) {
        memcpy(reference,snapshot,size);
        reference_size=size;
#ifdef AETHER_MMIO_CHECKED
        for(uint32_t i=0;i<size;i++) printf("%02x",(unsigned)snapshot[i]);
        putchar('\n');
#endif
    } else assert(size==reference_size && !memcmp(reference,snapshot,size));
    assert(!asdev_reset(d));
    for(uint32_t i=0;i<count;i++)
        assert(!asdev_debug(d,i,&r,&v) && v==regs[i].initial);
    assert(!asdev_start(d,0) && !asdev_suspend(d) && !asdev_restore(d,snapshot,size));
    assert(!asdev_resume(d));
    for(uint32_t i=0;i<count;i++)
        assert(!asdev_debug(d,i,&r,&v) && v==expect[i]);
    assert(!asdev_reset(d));
}

int main(void) {
    AVDevice *d,*other;
    uint64_t layout,v;
    assert(asdev_abi()==1 && !avd_bank_new(&d));
    assert(!asdev_caps(d,&s,&count,&layout) && layout==avd_bank_layout);
    assert(count>=1 && count<=64 && s.base==avd_bank_base);
    for(uint32_t i=0;i<count;i++) assert(!asdev_debug(d,i,&regs[i],&v));
    check(d,asdev_mmio);
    check(d,selected);
    check(d,avd_bank_mmio);
#ifdef AETHER_MMIO_PEERS
    check(d,avd_cbank_mmio);
#endif
#ifdef AETHER_DIRECT_IR
    check(d,avd_bank_mmio_ir);
    // Range precedes a malformed argument outside the compiled window.
    assert(avd_bank_mmio_ir(NULL,s.base-1,0,2,NULL)==AS_RANGE);
    assert(avd_bank_mmio(NULL,s.base-1,0,2,NULL)==AS_RANGE);
#endif
#ifdef AETHER_DIRECT_ARM64
    check(d,avd_bank_mmio_arm64);
    assert(avd_bank_mmio_arm64(NULL,s.base-1,0,2,NULL)==AS_RANGE);
    assert(avd_bank_mmio_arm64(NULL,s.base+255,0,2,NULL)==AS_INVALID);
    assert(avd_bank_mmio_arm64(NULL,s.base+256,0,2,NULL)==AS_RANGE);
#endif
    AVSpec diff=s;
    diff.version++;
    assert(!asdev_new(&diff,regs,count,&other));
    uint8_t p[8]={0};
    assert(avd_bank_mmio(other,s.base,regs[0].width,1,p)==AS_VERSION);
    assert(avd_bank_mmio(other,s.base,regs[0].width,2,p)==AS_INVALID);
#ifdef AETHER_DIRECT_IR
    assert(avd_bank_mmio_ir(other,s.base,regs[0].width,1,p)==AS_VERSION);
    assert(avd_bank_mmio_ir(other,s.base,regs[0].width,2,p)==AS_INVALID);
    assert(avd_bank_mmio_ir(other,s.base,0,0,p)==AS_VERSION);
#endif
#ifdef AETHER_DIRECT_ARM64
    assert(avd_bank_mmio_arm64(other,s.base,regs[0].width,1,p)==AS_VERSION);
    assert(avd_bank_mmio_arm64(other,s.base,regs[0].width,2,p)==AS_INVALID);
    assert(avd_bank_mmio_arm64(other,s.base+1,0,0,p)==AS_VERSION);
#endif
    assert(!asdev_close(other) && !asdev_close(d));
}
