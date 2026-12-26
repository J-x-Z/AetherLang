/* Feed exactly the same little-endian frames and damage used by the Waypipe
 * fixture to ADL1. These times cover an in-process codec, no socket round trip. */
#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#endif
#include "adelta.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { W=640,H=360,BYTES=W*H*4 };
static uint64_t now(void) {
    struct timespec t;
#ifdef __APPLE__
    assert(!clock_gettime(CLOCK_UPTIME_RAW,&t));
#else
    assert(!clock_gettime(CLOCK_MONOTONIC,&t));
#endif
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
int main(int argc,char **argv) {
    if(argc!=4) return 2;
    unsigned cap=atoi(argv[1]),scene=atoi(argv[2]),samples=atoi(argv[3]);
    if((cap!=0 && cap!=ADELTA_LZ4 && cap!=ADELTA_ZSTD) || scene>8 || !samples || samples>31) return 2;
    ADeltaConfig cfg={17,22,1,8*1024*1024,W,H,16,scene,12,cap,ADELTA_TX,1};
    ADelta *tx,*rx;
    assert(adelta_abi()==1 && !(cap&~adelta_capabilities()));
    assert(adelta_new(&cfg,&tx)==0);
    cfg.role=ADELTA_RX;assert(!adelta_new(&cfg,&rx));
    uint32_t *p=malloc(BYTES);assert(p);
    ADeltaView src={p,W*H,0,0,0,W},dst;
    for(unsigned i=0;i<=samples;i++) {
        ADeltaRect rect;
        assert(fread(&rect,sizeof rect,1,stdin)==1 && fread(p,BYTES,1,stdin)==1);
        unsigned partial=rect.w!=W || rect.h!=H;
        ADeltaFrame frame={i+1,partial?ADELTA_DAMAGE:0,0};
        ADeltaPacket packet;
        ADeltaStats a,b;
        uint64_t begin=now();
        assert(!adelta_encode(tx,&frame,&src,&rect,partial,&packet,NULL));
        assert(!adelta_decode(rx,&packet,NULL,&b));
        assert(!adelta_finish(tx,i+1,1));
        uint64_t ns=now()-begin;
        assert(!adelta_stats(tx,&a));
        assert(!adelta_view(rx,&dst) && dst.pitch==W && !memcmp(dst.pixels,p,BYTES));
        printf("%u,%"PRIu64",%u,%u,%"PRIu64",%"PRIu64"\n",i,a.wire_bytes,a.mode,
               a.codec,a.copied_bytes+b.copied_bytes,ns);
    }
    assert(getchar()==EOF);
    free(p);adelta_drop(tx);adelta_drop(rx);
    return 0;
}
