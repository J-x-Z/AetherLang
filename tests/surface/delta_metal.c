/* Optional devicec + Graphics SDK demonstration of the ADeltaGpuDiff hook.
 * Borrow two retained, mapped Metal views. Complete dispatch before reading
 * flags or touching either image. Overflow requests a CPU rescan. */
#include "adelta.h"
#include "gfx_metal.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define OK(x) do { int rc=(x); if(rc) {fprintf(stderr,"%d: %s -> %d\n",__LINE__,#x,rc);abort();} } while(0)
enum { W=1919,H=1079,P=1920,O=16,COLS=(W+7)/8,ROWS=(H+7)/8,TILES=COLS*ROWS };
typedef struct {
    ag_metal_context *ctx;
    ag_metal_pipeline *pipeline;
    ag_metal_buffer *prev,*curr,*flags;
    uint64_t gpu_ns,elapsed_ns;
} Diff;

static int32_t diff(void *user,const ADeltaConfig *cfg,const ADeltaView *prev,
                    const ADeltaView *curr,ADeltaRect *out,uint32_t capacity,uint32_t *count) {
    Diff *d=user;
    if(cfg->width!=W || cfg->height!=H || prev->pitch!=P || curr->pitch!=P ||
       prev->offset!=O || curr->offset!=O || prev->words!=P*H+O || curr->words!=P*H+O ||
       curr->pixels!=ag_metal_contents(d->curr) || prev->pixels!=ag_metal_contents(d->prev))
        return ADELTA_BOUNDS;
    uint32_t p[32]={W,H,P,P,COLS};
    ag_metal_frame *frame=NULL;
    ag_metal_timing t={0};
    int status=ag_metal_begin(d->ctx,&frame);
    if(!status) status=ag_metal_dispatch(frame,d->pipeline,p,
        (ag_metal_view){d->curr,O,P*H},(ag_metal_view){d->prev,O,P*H},
        (ag_metal_view){d->flags,0,TILES},TILES,64);
    if(!status) status=ag_metal_submit(frame,NULL,NULL);
    if(!status) status=ag_metal_wait(frame,&t);
    if(frame) ag_metal_release(frame);
    if(status || t.fault || t.dispatches!=1) return ADELTA_UNAVAILABLE;
    d->gpu_ns+=t.gpu_ns;d->elapsed_ns+=t.elapsed_ns;
    uint32_t *bits=ag_metal_contents(d->flags);
    *count=0;
    for(unsigned i=0;i<TILES;i++) {
        if(!bits[i]) continue;
        if(*count==capacity) {*count=0;return ADELTA_BOUNDS;}
        unsigned x=i%COLS*8,y=i/COLS*8;
        out[(*count)++]=(ADeltaRect){x,y,W-x<8?W-x:8,H-y<8?H-y:8};
    }
    return 0;
}
int main(int argc,char **argv) {
    assert(argc==2 && ag_metal_abi()==1);
    Diff d={0};
    FILE *f=fopen(argv[1],"rb");
    assert(f && fseek(f,0,SEEK_END)==0);
    long len=ftell(f);assert(len>0 && len<1024*1024);rewind(f);
    char *src=malloc(len);assert(src && fread(src,1,len,f)==(size_t)len);fclose(f);
    OK(ag_metal_open(NULL,NULL,1,1,&d.ctx));
    OK(ag_metal_prepare(d.ctx,src,len,0,&d.pipeline));
    free(src);
    OK(ag_metal_alloc(d.ctx,(P*H+O)*4,&d.prev));
    OK(ag_metal_alloc(d.ctx,(P*H+O)*4,&d.curr));
    OK(ag_metal_alloc(d.ctx,TILES*4,&d.flags));
    uint32_t *p=ag_metal_contents(d.curr),*old=ag_metal_contents(d.prev);
    ADeltaView current={p,P*H+O,0,0,O,P},previous={old,P*H+O,0,0,O,P};
    for(unsigned i=0;i<P*H+O;i++) p[i]=i*2654435761u;
    ADeltaGpuDiff callback=diff;
    ADeltaConfig c={17,22,1,64*1024*1024,W,H,16,ADELTA_EDITOR,0,0,ADELTA_TX,1};
    ADelta *tx,*rx;
    OK(adelta_new(&c,&tx));c.role=ADELTA_RX;OK(adelta_new(&c,&rx));c.role=ADELTA_TX;
    unsigned fallback=0,patches=0,repeats=0;
    for(unsigned i=0;i<=16;i++) {
        ADeltaFrame frame={i+1,0,0};
        ADeltaRect rects[ADELTA_MAX_DAMAGE];
        ADeltaPacket packet;
        ADeltaStats stats;
        unsigned count=0;
        if(i) {
            if(i==16) for(unsigned x=0;x<P*H;x++) p[O+x]^=1;
            else if(i%4) {
                p[O]^=i;p[O+(H-1)*P+W-1]^=i;
                p[O+i*P*37+i*59]^=i;
            } else p[O+W]^=1; /* padding only */
            int rc=callback(&d,&c,&previous,&current,rects,ADELTA_MAX_DAMAGE,&count);
            if(rc==ADELTA_BOUNDS && i==16) {assert(!count);fallback++;}
            else {assert(!rc && count==(i%4?3u:0u));frame.flags=ADELTA_DAMAGE;}
        }
        OK(adelta_encode(tx,&frame,&current,rects,count,&packet,&stats));
        OK(adelta_decode(rx,&packet,NULL,NULL));
        OK(adelta_finish(tx,frame.sequence,1));
        ADeltaView out;OK(adelta_view(rx,&out));
        for(unsigned y=0;y<H;y++) assert(!memcmp(p+O+y*P,out.pixels+y*W,W*4));
        memcpy(old,p,(P*H+O)*4);
        patches+=stats.mode==ADELTA_PATCH;repeats+=stats.mode==ADELTA_REPEAT;
    }
    assert(patches==12 && repeats==3 && fallback==1);
    printf("{\"width\":%u,\"height\":%u,\"dispatches\":16,\"patches\":%u,\"repeats\":%u,"
           "\"cpu_fallback\":%u,\"gpu_ns\":%" PRIu64 ",\"submit_to_complete_ns\":%" PRIu64 "}\n",
           W,H,patches,repeats,fallback,d.gpu_ns,d.elapsed_ns);
    adelta_drop(rx);adelta_drop(tx);
    ag_metal_release(d.flags);ag_metal_release(d.curr);ag_metal_release(d.prev);
    ag_metal_release(d.pipeline);ag_metal_release(d.ctx);
    return 0;
}
