/* Trusted artifacts only. Build with -DDX_METAL or -DDX_VULKAN and the
 * graphics SDK. Inputs: generic mix, specialized mix, clamp, trial count.
 * Independent jobs start with the same resource-state snapshot. */
#ifndef __APPLE__
#define _POSIX_C_SOURCE 200809L
#endif
#include "workflow.h"
#include "gfx_commands.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#ifdef DX_METAL
#include "gfx_metal.h"
typedef ag_metal_view View;
typedef ag_metal_context Context;
typedef ag_metal_pipeline Pipeline;
#define API "metal"
#define release ag_metal_release
#define contents ag_metal_contents
#define allocate ag_metal_alloc
#if defined(AG_METAL_HAS_BUFFER_BARRIER) && AG_METAL_HAS_BUFFER_BARRIER
#define DX_SEGMENTED 1
#else
#define DX_SEGMENTED 0
#endif
#elif defined(DX_VULKAN)
#include "gfx_replay.h"
typedef ag_vk_view View;
typedef ag_vk_context Context;
typedef ag_vk_pipeline Pipeline;
#define API "vulkan"
#define release ag_vk_release
#define contents ag_vk_contents
#define allocate ag_vk_alloc
#else
#error Select DX_METAL or DX_VULKAN
#endif
#define REQUIRE(x) do { if (!(x)) {fprintf(stderr,"dx:%d: %s\n",__LINE__,#x);exit(1);} } while (0)
#define OK(x) do { int rc_=(x); if (rc_) {fprintf(stderr,"dx:%d: %s returned %d\n",__LINE__,#x,rc_);exit(1);} } while (0)
_Static_assert(sizeof(AGCmd)==sizeof(ADXPacket),"command layout");

typedef struct {
    Context *ctx;
    Pipeline *kernels[PIPES];
    View views[VIEWS];
    uint32_t blocks[BLOCKS][32];
#ifdef DX_METAL
    unsigned drain;
#endif
} Host;
typedef struct {
    uint64_t gpu,wall;
    uint32_t submissions,dispatches,gpu_samples;
} Timing;
static uint64_t now(void) {
    struct timespec t;
#ifdef __APPLE__
    OK(clock_gettime(CLOCK_UPTIME_RAW,&t));
#else
    OK(clock_gettime(CLOCK_MONOTONIC,&t));
#endif
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static void prepare(Host *h,unsigned id,const char *file) {
    FILE *f=fopen(file,"rb");
    REQUIRE(f);OK(fseek(f,0,SEEK_END));
    long n=ftell(f);
    REQUIRE(n>0 && n<1024*1024);
    rewind(f);
    void *data=malloc(n);
    REQUIRE(data && fread(data,1,n,f)==(size_t)n);
    OK(fclose(f));
    const uint32_t gain=constants[0][1],count=id==SPECIALIZED;
#ifdef DX_METAL
    OK(ag_metal_specialize(h->ctx,data,n,AG_METAL_GROUP64,&gain,count,h->kernels+id));
    ag_metal_pipeline *hit=NULL;
    OK(ag_metal_specialize(h->ctx,data,n,AG_METAL_GROUP64,&gain,count,&hit));
    REQUIRE(hit==h->kernels[id]);release(hit);
#else
    OK(ag_vk_specialize(h->ctx,data,n,&gain,count,h->kernels+id));
#endif
    free(data);
}
static AGCmdPlan *lower(AGCmdCache *cache,unsigned specialize,unsigned optimize) {
    ADXResource state[VIEWS];
    ADXPacket packets[CAPACITY];
    ADXOp ops[OPS];
    AGCmd records[CAPACITY];
    memcpy(state,initial,sizeof(state));
    memcpy(ops,commands,sizeof(ops));
    if (!specialize) {
        for (unsigned i=0;i<OPS;i++) if (ops[i].op==ADX_PSO) {
            ops[i].c=ADX_NONE;ops[i].d=ops[i].e=0;
        }
    }
    ADXReport report;
    OK(adx_lower(state,VIEWS,constants,BLOCKS,PIPES,ops,OPS,packets,CAPACITY,&report));
    REQUIRE(report.variants==specialize*2 && report.dispatches==4);
    memcpy(records,packets,sizeof(AGCmd)*report.packets);
    AGCmdPlan *plan=NULL,*hit=NULL;
    OK(ag_cmd_cached(cache,records,report.packets,optimize,&plan));
    OK(ag_cmd_cached(cache,records,report.packets,optimize,&hit));
    REQUIRE(hit==plan && ag_cmd_submits(plan)==(optimize?1u:3u));
    ag_cmd_drop(hit);
    return plan;
}
#ifdef DX_METAL
/* A barrier separates tracked compute passes without making results visible
 * to the host. Only the remaining SUBMIT operations commit command buffers.
 * Keep the old synchronous path for earlier SDKs and paired measurements. */
static void encode(Host *h,AGCmdPlan *plan,Timing *t) {
    AGCmd cmds[CAPACITY];
    OK(ag_cmd_expand(plan,NULL,0,cmds,CAPACITY));
    Pipeline *bound=NULL;
    ag_metal_frame *frame=NULL;
    for (unsigned i=0;i<ag_cmd_count(plan);i++) {
        AGCmd c=cmds[i];
        if (c.op==AG_CMD_BIND) {
            REQUIRE(c.a<PIPES);
            bound=h->kernels[c.a];
        } else if (c.op==AG_CMD_DISPATCH) {
            REQUIRE(bound && c.a<BLOCKS && c.b<VIEWS && c.c<VIEWS && c.d<VIEWS);
            if (!frame) OK(ag_metal_begin(h->ctx,&frame));
            OK(ag_metal_dispatch(frame,bound,h->blocks[c.a],h->views[c.b],h->views[c.c],h->views[c.d],c.e,64));
        } else if (c.op==AG_CMD_BARRIER || c.op==AG_CMD_SUBMIT) {
#if DX_SEGMENTED
            if (c.op==AG_CMD_BARRIER && !h->drain) {
                if (frame) OK(ag_metal_buffer_barrier(frame));
                continue;
            }
#endif
            if (frame) {
                ag_metal_timing result;
                OK(ag_metal_submit(frame,NULL,NULL));
                int status=ag_metal_wait(frame,&result);
                if (status) {
                    fprintf(stderr,"dx: Metal completion %d: %s\n",status,ag_metal_frame_error(frame));
                    release(frame);
                    exit(1); /* discard all results, never retry a submitted plan */
                }
                REQUIRE(!result.fault && result.metadata_bytes==result.dispatches*32u &&
                        result.parameter_bytes==result.dispatches*AG_METAL_PARAMS*sizeof(uint32_t));
                t->submissions++; t->dispatches+=result.dispatches;
                t->gpu+=result.gpu_ns;t->gpu_samples+=result.gpu_ns!=0;
                release(frame);frame=NULL;
            }
            if (c.op==AG_CMD_SUBMIT) bound=NULL;
        } else REQUIRE(0);
    }
    REQUIRE(!frame);
}
#else
static void encode(Host *h,AGCmdPlan *plan,Timing *t) {
    const ag_vk_bindings bindings={h->kernels,h->views,h->blocks,PIPES,VIEWS,BLOCKS,0};
    ag_vk_replay_result r;
    OK(ag_vk_replay(h->ctx,plan,&bindings,NULL,0,&r));
    REQUIRE(r.phase==AG_REPLAY_DONE && r.completions==r.submissions);
    t->submissions=r.submissions;t->dispatches=r.dispatches;
    t->gpu=r.gpu_ns;t->gpu_samples=r.gpu_samples;
}
#endif
static void execute(Host *h,AGCmdPlan *plan,unsigned variant,unsigned round) {
    uint32_t *v[VIEWS];
    /* Change data and unguarded constants on every round. Guarded values,
     * resource mappings and the count must remain fixed for this template. */
    h->blocks[0][2]=constants[0][2]+round*17;
    h->blocks[1][2]=constants[1][2]^round;
    for (unsigned j=0;j<VIEWS;j++) {
        v[j]=contents(h->views[j].buffer); REQUIRE(v[j]);
        memset(v[j],0xa5,WORDS*4);
    }
    for (unsigned i=0;i<COUNT;i++) {
        v[INPUT][i]=i*0xa83d4c95u+round;
        v[BG][i]=i*0x9e3779b9u^round;
    }
    Timing t={0};
    const char *label=API;
#ifdef DX_METAL
    ag_metal_stats before,after;
    OK(ag_metal_get_stats(h->ctx,&before));
    if (DX_SEGMENTED && h->drain) label="metal-drain";
#endif
    uint64_t begin=now();
    encode(h,plan,&t);
    t.wall=now()-begin;
    REQUIRE(t.dispatches==4);
#ifdef DX_METAL
    OK(ag_metal_get_stats(h->ctx,&after));
    REQUIRE(!after.in_flight && after.failures==before.failures);
    REQUIRE(after.submissions-before.submissions==t.submissions &&
            after.completions-before.completions==t.submissions &&
            after.dispatches-before.dispatches==t.dispatches);
    REQUIRE(t.submissions==(h->drain?4u:ag_cmd_submits(plan)));
#endif
    uint64_t checksum=0;
    for (unsigned i=0;i<COUNT;i++) {
        uint32_t a=i*0xa83d4c95u+round, b=i*0x9e3779b9u^round;
        uint32_t x=mix_pixel(a,b,h->blocks[0],i);
        uint32_t y=mix_pixel(x,b,h->blocks[1],i);
        uint32_t z=clamp_pixel(y,h->blocks[2][1]);
        REQUIRE(v[INPUT][i]==a && v[BG][i]==b);
        REQUIRE(v[TEMP][i]==x && v[RESULT][i]==y && v[FINAL][i]==z);
        checksum=checksum*65599+v[FINAL][i];
    }
    for (unsigned i=COUNT;i<WORDS;i++)
        for (unsigned j=0;j<VIEWS;j++) REQUIRE(v[j][i]==0xa5a5a5a5);
    if (round) printf("%s,%u,%u,%u,%u,%u,%u,%u,%" PRIu64 ",%" PRIu64 ",%016" PRIx64 "\n",
        label,round-1,variant/2,variant%2,ag_cmd_count(plan),ag_cmd_submits(plan),t.submissions,t.dispatches,
        t.wall,t.gpu_samples==t.submissions?t.gpu:0,checksum);
}
int main(int argc,char **argv) {
    REQUIRE(argc==5);
    int trials=atoi(argv[4]);REQUIRE(trials>0 && trials<=1000);
    Host h={0};
    memcpy(h.blocks,constants,sizeof(constants));
#ifdef DX_METAL
    OK(ag_metal_open(NULL,NULL,8,4,&h.ctx));
    h.drain=!DX_SEGMENTED;
    fprintf(stderr,"metal-encoding|%s\n",DX_SEGMENTED?"segmented":"drain");
    ag_metal_caps caps;
    OK(ag_metal_get_caps(h.ctx,&caps));
#else
    OK(ag_vk_open(NULL,4,16,&h.ctx));
    ag_vk_caps caps;
    OK(ag_vk_get_caps(h.ctx,&caps));
#endif
    uint64_t build=now();
    for (unsigned i=0;i<PIPES;i++) prepare(&h,i,argv[1+i]);
    build=now()-build;
    for (unsigned j=0;j<VIEWS;j++) {
        OK(allocate(h.ctx,WORDS*4,&h.views[j].buffer));
        h.views[j].count=WORDS;
    }
    AGCmdCache *cache=ag_cmd_cache_new(8);
    REQUIRE(cache);
    AGCmdPlan *plan[4];
    for (unsigned i=0;i<4;i++) plan[i]=lower(cache,i/2,i%2);
    REQUIRE(ag_cmd_cache_hits(cache)==4);
    for (int round=0;round<=trials;round++) {
        for (unsigned i=0;i<4;i++) {
            unsigned variant=(round+i)%4;
#if defined(DX_METAL) && DX_SEGMENTED && defined(DX_COMPARE_DRAIN)
            /* Alternate which encoding runs first for the same inputs. */
            for (unsigned j=0;j<2;j++) {
                h.drain=(round+variant+j)&1u;
                execute(&h,plan[variant],variant,round);
            }
#else
            execute(&h,plan[variant],variant,round);
#endif
        }
    }
    unsigned hits=0;
#ifdef DX_METAL
    ag_metal_stats stats;
    OK(ag_metal_get_stats(h.ctx,&stats));
    REQUIRE(stats.cache_hits==PIPES && stats.cache_misses==PIPES);
    hits=stats.cache_hits;
#else
    ag_vk_stats stats;
    OK(ag_vk_get_stats(h.ctx,&stats));
    REQUIRE(stats.pipeline_builds==PIPES);
#endif
    fprintf(stderr,"%s|%s|%" PRIu64 "|%u|%u|%" PRIu64 "\n",API,caps.name,build,PIPES,hits,ag_cmd_cache_hits(cache));
    for (unsigned i=0;i<4;i++) ag_cmd_drop(plan[i]);
    ag_cmd_cache_drop(cache);
    for (unsigned j=0;j<VIEWS;j++) release(h.views[j].buffer);
    for (unsigned i=0;i<PIPES;i++) release(h.kernels[i]);
    release(h.ctx);
    return 0;
}
