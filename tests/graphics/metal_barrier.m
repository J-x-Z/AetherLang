/* Shipped example kernel, specialized to x / p[0] + 5. */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include "gfx_metal.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#ifdef NDEBUG
#error Barrier checks require assertions
#endif

enum { N=4099, STRIDE=4128, WORDS=3*STRIDE };
typedef struct { ag_metal_frame *frame; unsigned calls; ag_metal_timing result; } Receipt;

static void notify(void *user,const ag_metal_timing *t) {
    Receipt *r=user;
    ag_metal_timing copy;
    assert(ag_metal_wait(r->frame,&copy)==t->status && copy.dispatches==t->dispatches);
    r->result=*t;
    r->calls++;
}

static void pass(ag_metal_frame *f,ag_metal_pipeline *k,ag_metal_view from,
                 ag_metal_view to,uint32_t denominator) {
    uint32_t p[32]={denominator};
    assert(!ag_metal_dispatch(f,k,p,from,from,to,to.count,64));
    assert(!ag_metal_buffer_barrier(f));
    assert(!ag_metal_buffer_barrier(f));  /* repeated and trailing boundaries coalesce */
}

static void finish(ag_metal_frame *f,uint32_t count,uint32_t first_fault) {
    Receipt r={.frame=f};
    ag_metal_timing t;
    int status=first_fault?AG_METAL_FAULT:AG_METAL_OK;
    assert(!ag_metal_submit(f,notify,&r));
    assert(ag_metal_buffer_barrier(f)==AG_METAL_STATE);
    assert(ag_metal_wait(f,&t)==status && r.calls==1 && r.result.status==status);
    assert(t.dispatches==count && t.metadata_bytes==32*count && t.parameter_bytes==128*count);
    assert(t.fault_dispatch==first_fault && r.result.fault_dispatch==first_fault);
    if (first_fault) assert(t.fault==1 && strstr(ag_metal_frame_error(f),"dispatch 2"));
    ag_metal_release(f);
}

int main(int argc,const char **argv) {
    @autoreleasepool {
        assert(argc==2 && ag_metal_abi()==1 && ag_metal_buffer_barrier(NULL)==AG_METAL_ARGUMENT);
        id<MTLDevice> dev=MTLCreateSystemDefaultDevice();
        assert(dev);
        ag_metal_context *c=NULL;
        assert(!ag_metal_open((__bridge void *)dev,NULL,2,1,&c));
        NSData *source=[NSData dataWithContentsOfFile:[NSString stringWithUTF8String:argv[1]]];
        ag_metal_pipeline *k=NULL;
        uint32_t add=5;
        assert(source && !ag_metal_specialize(c,source.bytes,source.length,0,&add,1,&k));
        ag_metal_buffer *arena=NULL,*alias=NULL,*temp=NULL;
        id<MTLBuffer> untracked=[dev newBufferWithLength:4096
            options:MTLResourceStorageModeShared|MTLResourceHazardTrackingModeUntracked];
        assert(untracked && ag_metal_import(c,(__bridge void *)untracked,&arena)==AG_METAL_UNSUPPORTED && !arena);
        assert(!ag_metal_alloc(c,WORDS*4,&arena) && !ag_metal_alloc(c,N*4,&temp));
        assert(!ag_metal_import(c,ag_metal_native(arena),&alias) && alias==arena);
        ag_metal_view src={arena,16,N},a={alias,STRIDE+16,N},b={temp,0,N},out={arena,2*STRIDE+16,N};
        uint32_t *v=ag_metal_contents(arena),p[32]={3};
        memset(v,0xa5,WORDS*4);
        for (unsigned i=0;i<N;i++) v[src.offset+i]=i*701+70;
        ag_metal_frame *f=NULL,*other=NULL;
        assert(!ag_metal_begin(c,&f) && !ag_metal_buffer_barrier(f));
        assert(ag_metal_submit(f,NULL,NULL)==AG_METAL_STATE);
        pass(f,k,src,a,2);
        assert(!ag_metal_contents(alias) && ag_metal_begin(c,&other)==AG_METAL_BUSY && !other);
        assert(ag_metal_write(arena,0,p,4)==AG_METAL_BUSY);
        ag_metal_view overlap={alias,src.offset+1,N};
        assert(ag_metal_dispatch(f,k,p,src,src,overlap,N,64)==AG_METAL_ALIAS);
        pass(f,k,src,a,3); /* WAW: overwrite a with a different result */
        pass(f,k,a,b,5);   /* RAW: read the new value of a */
        pass(f,k,src,a,7); /* WAR: must leave the read by the previous pass intact */
        pass(f,k,b,out,11);
        finish(f,5,0);
        assert(v==ag_metal_contents(alias));
        uint32_t *saved=ag_metal_contents(temp);
        for (unsigned i=0;i<N;i++) {
            uint32_t x=i*701+70,prior=(x/3+5)/5+5;
            assert(v[src.offset+i]==x && v[a.offset+i]==x/7+5);
            assert(saved[i]==prior && v[out.offset+i]==prior/11+5);
        }
        for (unsigned i=0;i<WORDS;i++)
            if (i%STRIDE<16 || i%STRIDE>=N+16) assert(v[i]==0xa5a5a5a5);

        assert(!ag_metal_begin(c,&f));
        pass(f,k,src,a,1);
        pass(f,k,(ag_metal_view){arena,src.offset,1},b,2); /* metadata fault */
        pass(f,k,src,out,3);
        finish(f,3,2);

        assert(!ag_metal_begin(c,&f));
        for (unsigned i=0;i<AG_METAL_MAX_DISPATCHES;i++) pass(f,k,src,a,1);
        assert(ag_metal_dispatch(f,k,p,src,src,a,N,64)==AG_METAL_BOUNDS);
        ag_metal_release(f); /* abandoned segmented recording */
        assert(ag_metal_contents(arena));
        ag_metal_stats stats;
        assert(!ag_metal_get_stats(c,&stats));
        assert(stats.submissions==2 && stats.completions==2 && stats.failures==1);
        assert(stats.dispatches==8 && !stats.in_flight && stats.metadata_allocations==1);
        ag_metal_release(alias);ag_metal_release(arena);ag_metal_release(temp);
        ag_metal_release(k);ag_metal_release(c);
        puts("Metal segmented passes: RAW/WAR/WAW, leases, alias, bound and dispatch-2 fault passed");
    }
    return 0;
}
