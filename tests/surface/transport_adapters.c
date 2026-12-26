#include "atransport_pixels.h"
#include "atransport_region.h"
#include <assert.h>
#include <stdio.h>

static void release(void *p) { (*(int *)p)++; }
int main(void) {
    _Alignas(128) uint32_t storage[1024]={0};
    uint32_t output[32];
    for (unsigned i=0;i<32;i++) {
        storage[32+i]=0xff123400u|i;
        output[i]=0xadd00dad;
    }
    void *pool=ag_pool_new((uint8_t *)storage,4096,4096,1,7);
    uint64_t lease;
    assert(pool && !ag_pool_alloc(pool,4096,128,1,&lease));
    ASMapping m={.object=51,.generation=10,.bytes=4096,.guest=0x12340000,
                 .rights=AS_RIGHTS(AS_HOST,AS_READ)|AS_RIGHTS(AS_GUEST,AS_READ)};
    ASRegion *region;
    assert(!asys_region_open(pool,lease,&m,AS_HOST,&region));
    ATransportRegion token={0};
    ATransportDesc d={{51,9},128,0,ATR_GUEST_REGION,ATR_READ,1,0};
    ATransportDesc target={{52,1},128,0,ATR_BUFFER,ATR_WRITE,1,0};
    ATransport *c;
    assert(!atr_open(2,&c));
    assert(atr_attach_region(c,&d,&token,region,128,128,0)==ATR_WAIT);
    assert(atr_attach_region(c,&d,&token,region,128,128,AS_ACQUIRED)==ATR_STALE && !token.region);
    d.ref.generation++;
    assert(!atr_attach_region(c,&d,&token,region,128,128,AS_ACQUIRED));
    assert(token.view.domain==AS_HOST && !token.view.address && asys_region_close(region)==AS_BUSY);
    int done=0;
    assert(!atr_attach(c,&target,output,release,&done));
    ATransportView src,dst;
    assert(!atr_acquire(c,d.ref,1,ATR_READ,&src) && src.data==(uint8_t *)&storage[32]);
    assert(!atr_acquire(c,target.ref,1,ATR_WRITE,&dst));
    ATransportRect rect={8,4,1,1,3,2,8,8,AG_X_RGBA,AG_X_BGRA};
    AGTransferPlan plan;
    assert(!atr_pixels(c,&src,&dst,&rect,&plan));
    assert(plan.path==AG_X_CPU_FORMAT && plan.copied_bytes==24 && plan.avoided_bytes==104);
    rect.h=4;
    assert(atr_pixels(c,&src,&dst,&rect,&plan)==ATR_BOUNDS);
    for (unsigned i=0;i<32;i++) {
        int damaged=(i%8>=1 && i%8<=3 && i/8>=1 && i/8<=2);
        assert(output[i]==(damaged?(0xff003412u|(i<<16)):0xadd00dad));
    }
    assert(atr_revoke(c,d.ref)==ATR_DEFERRED && asys_region_close(region)==AS_BUSY);
    assert(!atr_release(c,&src,1,0) && !token.release_status && !token.region);
    assert(!atr_release(c,&dst,1,0));
    ATransportStats stats;
    assert(!atr_stats(c,&stats) && stats.copies==1 && stats.copied_bytes==24);
    assert(!atr_close(c) && done==1);
    assert(!asys_region_close(region));
    assert(!ag_pool_retire(pool,lease) && !ag_pool_destroy(pool));
    puts("ASRegion pin, release and CPU damage conversion passed");
    return 0;
}
