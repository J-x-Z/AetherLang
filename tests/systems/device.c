// Independent guest-side byte vectors. All devices run through generated
// dispatch and the general register table. No compiler is needed by this host.
#include "devices/console/device.h"
#include "devices/timer/device.h"
#include "devices/input/device.h"
#include "devices/sensor/device.h"
#include "devices/shared_mem/device.h"
#include "devices/gpu/device.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#ifdef NDEBUG
#error Device verification requires assertions
#endif
_Static_assert(sizeof(AVSpec)==72 && sizeof(AVReg)==32 && sizeof(AVMessage)==32,"device ABI");
typedef struct { AVCreate open; AVDispatch dispatch; uint64_t base,layout; } Driver;
#define MODEL(n) {avd_##n##_new,avd_##n##_mmio,avd_##n##_base,avd_##n##_layout}
static const Driver drivers[]={MODEL(console),MODEL(timer),MODEL(input),MODEL(sensor),MODEL(shared_mem),MODEL(gpu)};
static AVDevice *d;
static AVDispatch io;
static AVSpec s;
static uint32_t count;
static int put(uint32_t off,uint32_t n,uint64_t x) {
    uint8_t bytes[8];
    for(unsigned i=0;i<n;i++) bytes[s.endian?n-1-i:i]=(uint8_t)(x>>(8*i));
    return io(d,s.base+off,n,1,bytes);
}
static uint64_t get(uint32_t off,uint32_t n) {
    uint8_t bytes[8];
    assert(!io(d,s.base+off,n,0,bytes));
    uint64_t x=0;
    for(unsigned i=0;i<n;i++) x|=(uint64_t)bytes[s.endian?n-1-i:i]<<(8*i);
    return x;
}
static void common(unsigned which,int fast) {
    const Driver *x=&drivers[which];
    io=fast?x->dispatch:asdev_mmio;
    assert(!x->open(&d));
    uint64_t k;
    assert(!asdev_caps(d,&s,&count,&k) && s.base==x->base && k==x->layout && count>=7);
    assert(s.version==1 && s.vendor==65534 && s.device==16384+which && s.irq==33+which);
    uint8_t b[8]={0x7a,0xaa};
    assert(!asdev_pci(d,0,4,b) && b[0]==254 && b[1]==255 && b[2]==which && b[3]==64);
    assert(!asdev_pci(d,20,4,b) && b[0]==1 && !b[1] && !b[2] && !b[3]);
    assert(asdev_pci(d,63,4,b)==AS_RANGE && asdev_pci(d,9,4,b)==AS_ALIGN);
    assert(get(0,4)==s.vendor+65536u*s.device && get(8,8)==7 && get(24,4)==AV_CONFIG);
    assert(put(16,8,2)==AS_VERSION && put(16,8,15)==AS_VERSION);
    assert(!put(16,8,3) && put(16,8,3)==AS_STATE && get(24,4)==AV_RUNNING);
    assert(put(8,8,0)==AS_PERMISSION && io(d,s.base+16,8,0,b)==AS_PERMISSION);
    assert(io(d,UINT64_MAX,4,0,b)==AS_RANGE && io(d,s.base-1,1,0,b)==AS_RANGE);
    assert(io(d,s.base+4,4,0,b)==AS_RANGE && io(d,s.base+2,4,0,b)==AS_RANGE);
    assert(io(d,s.base,2,0,b)==AS_RANGE && io(d,s.base,4,2,b)==AS_INVALID);
    assert(asdev_selected(d,k^1,0,s.base,4,0,b)==AS_VERSION);
    assert(asdev_selected(d,k,1,s.base,4,0,b)==AS_RANGE);
    assert(asdev_resume(d)==AS_STATE && asdev_save(d,b,8)==AS_STATE);
    assert(!asdev_suspend(d) && asdev_suspend(d)==AS_STATE && !asdev_pending(d));
    assert(io(d,s.base,4,0,b)==AS_STATE && asdev_offer(d,9)==AS_STATE);
    assert(!asdev_resume(d));
}
static void console(void) {
    assert(!put(44,4,UINT32_MAX) && get(44,4)==143);
    assert(!put(48,1,255) && get(48,1)==192);
    assert(get(49,1)==170 && get(49,1)==160);
    const uint8_t *message=(const uint8_t *)"Aether\r\n";
    for(unsigned i=0;i<8;i++) assert(!put(32,1,message[i]));
    assert(get(40,4)==24 && asdev_offer(d,256)==AS_RANGE);
    for(unsigned i=0;i<32;i++) assert(!asdev_offer(d,31-i));
    assert(asdev_offer(d,0)==AS_FULL && get(36,4)==32 && get(28,4)==AV_RX_BIT);
    for(unsigned i=0;i<20;i++) assert(get(33,1)==31-i);
    for(unsigned i=0;i<20;i++) assert(!asdev_offer(d,i+40));
    AVReg r;
    uint64_t v;
    assert(!asdev_debug(d,6,&r,&v) && r.role==AV_RX && v==11 && get(36,4)==32);
    assert(!asdev_suspend(d));
    uint8_t buf[9000], original[9000];
    uint32_t n=asdev_snapshot_size(d);
    assert(n==80+8*(count+32)+24*8 && n<sizeof buf);
    assert(asdev_save(d,buf,n-1)==AS_RANGE && !asdev_save(d,buf,n) && !memcmp(buf,"AVD1",4));
    assert(!asdev_reset(d) && !asdev_start(d,1) && get(44,4)==128 && get(36,4)==0);
    assert(!asdev_suspend(d));
    uint32_t before=asdev_snapshot_size(d);
    assert(!asdev_save(d,original,before));
    assert(asdev_restore(d,buf,n-1)==AS_RANGE);
    buf[4]^=2;
    assert(asdev_restore(d,buf,n)==AS_VERSION);
    buf[4]^=2;buf[48]^=1;
    assert(asdev_restore(d,buf,n)==AS_FORMAT);
    buf[48]^=1;buf[40]=33;
    assert(asdev_restore(d,buf,n)==AS_RANGE);
    buf[40]=32;
    uint8_t verify[9000];
    assert(!asdev_save(d,verify,before) && !memcmp(original,verify,before));
    assert(!asdev_restore(d,buf,n) && !asdev_save(d,verify,n) && !memcmp(buf,verify,n));
    assert(!asdev_resume(d) && get(44,4)==143 && get(49,1)==160 && get(36,4)==32);
    for(unsigned i=0;i<32;i++) assert(get(33,1)==(i<12?11-i:i+28));
    AVMessage m;
    for(unsigned i=0;i<8;i++) {
        assert(!asdev_take(d,&m) && m.value==message[i] && !m.length);
        assert(!asdev_finish(d,m.ticket,1,0));
    }
    assert(asdev_take(d,&m)==AS_EMPTY && get(40,4)==32 && asdev_pending(d)==3);
    assert(!put(28,4,1) && asdev_pending(d)==2);
    assert(!put(28,4,2) && !asdev_pending(d));
}
static void timer(void) {
    assert(!put(40,8,65537) && !asdev_advance(d,65536) && !asdev_pending(d));
    assert(!asdev_advance(d,1) && get(32,8)==65537 && get(40,8)==0);
    assert(asdev_pending(d)==AV_TIMER_BIT && !put(28,4,4));
    assert(!put(40,8,42) && asdev_pending(d)==AV_TIMER_BIT);
    assert(asdev_advance(d,UINT64_MAX)==AS_RANGE && get(32,8)==65537);
    assert(!asdev_suspend(d) && asdev_advance(d,1)==AS_STATE && !asdev_resume(d));
}
static void input(void) {
    uint8_t b[8]={13};
    assert(io(d,s.base+40,8,0,b)==AS_EMPTY && b[0]==13);
    for(unsigned j=0;j<4096;j++) {
        uint64_t event=(UINT64_C(7)<<56)+j;
        assert(!asdev_offer(d,event) && get(32,4)==1 && get(40,8)==event);
    }
    assert(get(32,4)==0 && asdev_sample(d,0)==AS_PERMISSION);
}
static void sensor(void) {
    uint8_t b[8];
    assert(s.endian==1 && !asdev_sample(d,0x12345678) && asdev_pending(d)==AV_SAMPLE_BIT);
    assert(!io(d,s.base+32,4,0,b) && !memcmp(b,"\x12\x34\x56\x78",4));
    assert(put(36,2,3)==AS_PERMISSION && get(36,2)==271 && !put(28,4,8));
    assert(asdev_sample(d,UINT64_MAX)==AS_RANGE && get(32,4)==0x12345678 && !asdev_pending(d));
}
static void shared(int gpu) {
    assert(!put(32,8,s.aperture-4) && !put(40,8,5));
    assert(put(64,4,7)==AS_RANGE && get(48,4)==32);
    assert(!put(32,8,UINT64_MAX) && put(64,4,1)==AS_RANGE);
    uint64_t offset=gpu?4096:16384, len=gpu?120:8192;
    assert(!put(40,8,len));
    for(unsigned i=0;i<32;i++) assert(!put(32,8,offset+i*len) && !put(64,4,i+1));
    assert(get(48,4)==0 && put(64,4,88)==AS_FULL);
    AVMessage m;
    assert(!asdev_take(d,&m) && m.value==1 && m.offset==offset && m.length==len);
    assert(asdev_take(d,&m)==AS_BUSY && asdev_close(d)==AS_BUSY && asdev_reset(d)==AS_BUSY);
    assert(asdev_suspend(d)==AS_BUSY && asdev_finish(d,m.ticket+1,1,9)==AS_STALE);
    uint64_t old=m.ticket;
    assert(!asdev_finish(d,old,0,0) && get(48,4)==0 && !asdev_pending(d));
    for(unsigned i=0;i<32;i++) {
        assert(!asdev_take(d,&m) && m.value==i+1 && m.offset==offset+i*len && m.length==len);
        assert(asdev_finish(d,old,1,9)==AS_STALE && !asdev_finish(d,m.ticket,1,m.ticket+9));
        assert(get(56,8)==m.ticket+9 && get(48,4)==i+1 && asdev_pending(d)==AV_DONE_BIT);
        assert(!put(28,4,AV_DONE_BIT) && !asdev_pending(d));
    }
}
int main(void) {
    assert(asdev_abi()==AV_ABI);
    for(int mode=0;mode<2;mode++) for(unsigned i=0;i<6;i++) {
        common(i,mode);
        switch(i) {
        case 0: console();break;
        case 1: timer();break;
        case 2: input();break;
        case 3: sensor();break;
        default: shared(i==5);
        }
        assert(!asdev_close(d));
    }
    puts("{\"models\":6,\"dispatchers\":2,\"events\":8192,\"snapshot_rejections\":4,\"mmio\":true}");
    return 0;
}
