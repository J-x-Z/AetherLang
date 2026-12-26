/* Host frame-graph compiler latency. All validation and I/O are outside
 * timed regions. One scalar per logical image checks the selected slots. */
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#else
#define _POSIX_C_SOURCE 200809L
#endif
#include "gfx_graph.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#define REQUIRE(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
#define FRAME (UINT64_C(1920)*1080*4)
enum { MAX_WINDOWS=8, BATCH=1024, WARMUP=16, ROUNDS=256 };
enum { MINIMAL, DCE, FUSED, EXACT, REJECT, CACHED, TAG, REPLAN, CASES };
static const char *modes[CASES] = {
    "minimal", "dce", "fused", "exact_budget", "reject_budget", "cached", "tag", "replan"
};

static uint64_t now(void) {
#ifdef __APPLE__
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    struct timespec t;
    REQUIRE(clock_gettime(CLOCK_MONOTONIC, &t) == 0);
    return (uint64_t)t.tv_sec*1000000000 + (uint64_t)t.tv_nsec;
#endif
}

static AGGraph *scene(unsigned windows, int dead) {
    AGGraph *g = ag_graph_new(3+5*windows, 1+6*windows, 2+13*windows);
    REQUIRE(g);
    /* Upload a shared atlas. The other import is an immutable background. */
    for (int i=1; i<=3; ++i)
        REQUIRE(ag_graph_resource(g, AG_R_IMAGE, i==3 ? 0 : AG_R_IMPORT, FRAME, 256) == i);
    REQUIRE(ag_graph_pass(g, AG_PASS_COPY, 0, 0, 0) == 1);
    REQUIRE(!ag_graph_use(g, 1, 1, AG_READ) && !ag_graph_use(g, 1, 3, AG_WRITE));
    for (unsigned w=0; w<windows; ++w) {
        for (unsigned stage=0; stage<4; ++stage) {
            unsigned dst=4+4*w+stage, p=2+4*w+stage;
            int render=stage==3;
            unsigned queue=(render ? 100 : 1)+w;
            unsigned flags=render ? 0 : (stage==0 ? AG_P_GEOMETRY : AG_P_ELEMENTWISE);
            REQUIRE(ag_graph_resource(g, AG_R_IMAGE, render ? AG_R_EXPORT : 0, FRAME, 256) == (int)dst);
            REQUIRE(ag_graph_pass(g, render ? AG_PASS_RENDER : AG_PASS_COMPUTE, queue, flags, p) == (int)p);
            REQUIRE(!ag_graph_pipeline(g, p, render ? 9 : 7, render ? 3 : 1, queue, w+1, w+1));
            REQUIRE(!ag_graph_use(g, p, stage ? dst-1 : 3, AG_READ));
            if (stage==2) REQUIRE(!ag_graph_use(g, p, 2, AG_READ));
            REQUIRE(!ag_graph_use(g, p, dst, AG_WRITE));
        }
    }
    if (dead) {
        for (unsigned w=0; w<windows; ++w) {
            int r=ag_graph_resource(g, AG_R_IMAGE, 0, FRAME, 256);
            REQUIRE(r>0);
            for (int j=0; j<2; ++j) {
                int p=ag_graph_pass(g, AG_PASS_COMPUTE, w+1, 0, 0);
                REQUIRE(p>0 && !ag_graph_use(g, p, 3, AG_READ) && !ag_graph_use(g, p, r, AG_WRITE));
            }
        }
    }
    return g;
}

typedef struct {
    uint32_t slots[1+3*MAX_WINDOWS], outputs[MAX_WINDOWS], seen;
    unsigned pipeline;
} Replay;

static unsigned slot(AGPlan *p, unsigned id) {
    uint64_t offset=ag_plan_offset(p,id);
    REQUIRE(offset!=AG_NO_OFFSET && offset%FRAME==0 && offset+FRAME<=ag_plan_bytes(p));
    return (unsigned)(offset/FRAME);
}

static int32_t dispatch(void *context, AGPlan *p, uint32_t first, uint32_t count) {
    Replay *r=context;
    uint32_t value=0;
    for (unsigned i=first; i<first+count; ++i) {
        unsigned id=ag_plan_pass(p,i);
        if (id==1) {
            REQUIRE(count==1 && i==0 && ag_plan_queue(p,i)==0);
            r->slots[slot(p,3)]=31;
            continue;
        }
        unsigned w=(id-2)/4, stage=(id-2)%4, dst=id+2;
        REQUIRE(id>=2 && w<MAX_WINDOWS);
        AGGraphCommand cmd;
        REQUIRE(!ag_plan_command(p,i,&cmd) && cmd.surface==w+1 && cmd.swapchain==w+1);
        if (i==first) value=r->slots[slot(p,stage ? dst-1 : 3)];
        if (stage==0) {
            REQUIRE(ag_plan_wait(p,1,id)==AG_SEMAPHORE && ag_plan_wave(p,i)==1);
            value+=w;
        } else if (stage==1) value*=5;
        else if (stage==2) value+=17;
        else {
            REQUIRE(cmd.pipeline==(w ? 9 : r->pipeline) && ag_plan_wait(p,id-1,id)==AG_SEMAPHORE);
            REQUIRE(ag_plan_queue(p,i)==100+w && ag_plan_offset(p,dst)==AG_NO_OFFSET);
            r->outputs[w]=value;
            r->seen++;
            continue;
        }
        REQUIRE(ag_plan_queue(p,i)==1+w);
        if (i+1==first+count) r->slots[slot(p,dst)]=value;
        else REQUIRE(ag_plan_offset(p,dst)==AG_NO_OFFSET);
    }
    return 0;
}

static uint64_t verify(AGPlan *p, unsigned windows, unsigned pipeline) {
    REQUIRE(ag_plan_count(p)==1+4*windows);
    REQUIRE(ag_plan_unaliased(p)==FRAME*(1+3*windows));
    REQUIRE(ag_plan_bytes(p)<=ag_plan_unaliased(p));
    Replay r={.pipeline=pipeline};
    REQUIRE(!ag_plan_execute(p,dispatch,&r) && r.seen==windows);
    uint64_t checksum=0;
    for (unsigned w=0; w<windows; ++w) {
        REQUIRE(r.outputs[w]==(31+w)*5+17);
        checksum=checksum*31+r.outputs[w];
    }
    return checksum;
}

static void measure(unsigned windows) {
    AGGraph *resident[CASES]={0};
    AGPlan *reference[CASES]={0};
    for (int m=CACHED; m<CASES; ++m) {
        resident[m]=scene(windows,1);
        reference[m]=ag_graph_compile(resident[m],AG_FUSE,0);
        REQUIRE(reference[m]);
    }
    uint64_t budget=ag_plan_bytes(reference[CACHED]);
    unsigned groups=ag_plan_groups(reference[CACHED]);
    uint64_t checksum=verify(reference[CACHED],windows,9);
    REQUIRE(budget>1 && (windows!=1 || groups==3));
    for (unsigned round=0; round<WARMUP+ROUNDS; ++round) {
        for (int pos=0; pos<CASES; ++pos) {
            int m=(round+pos)%CASES;
            unsigned batch=m==CACHED ? BATCH : (m==TAG ? 16 : 1);
            uint64_t limit=m<EXACT ? 0 : (m==REJECT ? budget-1 : budget);
            AGGraph *g=resident[m] ? resident[m] : scene(windows,m!=MINIMAL);
            AGPlan *plans[BATCH];
            unsigned options=m<FUSED ? 0 : AG_FUSE;
            unsigned pipeline=m==REPLAN && !(round%2) ? 10 : 9;
            uint64_t hits=ag_graph_hits(g);
            uint64_t start=now();
            for (unsigned j=0; j<batch; ++j) {
                if (m==TAG) REQUIRE(!ag_graph_tag(g,1,1+round*batch+j));
                if (m==REPLAN) REQUIRE(!ag_graph_pipeline(g,5,pipeline,3,100,1,1));
                plans[j]=ag_graph_compile(g,options,limit);
            }
            uint64_t elapsed=now()-start;
            REQUIRE(elapsed>0);
            hits=ag_graph_hits(g)-hits;
            REQUIRE(hits==((m==CACHED || m==TAG) ? batch : 0));
            int status=ag_graph_error(g);
            unsigned live=0, retained=0;
            uint64_t bytes=0, unaliased=0, result=0;
            if (m==REJECT) {
                REQUIRE(!plans[0] && status==AG_BUDGET);
            } else {
                REQUIRE(!status);
                for (unsigned j=0; j<batch; ++j) {
                    REQUIRE(plans[j]);
                    if (m==CACHED) REQUIRE(plans[j]==reference[CACHED]);
                    if (m==TAG) REQUIRE(ag_plan_tag(plans[j],0)==1+round*batch+j);
                }
                AGPlan *p=plans[batch-1];
                live=ag_plan_count(p);
                retained=ag_plan_groups(p);
                bytes=ag_plan_bytes(p);
                unaliased=ag_plan_unaliased(p);
                result=verify(p,windows,pipeline);
                REQUIRE(result==checksum && retained==(options ? groups : live));
                if (options) REQUIRE(bytes==budget);
            }
            if (round>=WARMUP)
                printf("%u,%u,%u,%s,%u,%" PRIu64 ",%" PRIu64 ",%d,%u,%u,%u,%" PRIu64
                       ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
                       windows,round-WARMUP,pos,modes[m],batch,elapsed,hits,status,
                       1+(m==MINIMAL ? 4 : 6)*windows,live,retained,bytes,unaliased,limit,result);
            for (unsigned j=0; j<batch; ++j) ag_plan_drop(plans[j]);
            if (!resident[m]) ag_graph_drop(g);
        }
    }
    for (int m=CACHED; m<CASES; ++m) {
        REQUIRE(ag_plan_tag(reference[m],0)==0 && verify(reference[m],windows,9)==checksum);
        ag_plan_drop(reference[m]);
        ag_graph_drop(resident[m]);
    }
}

int main(void) {
    puts("windows,round,position,mode,batch,elapsed_ns,hits,status,declared,live,groups,bytes,unaliased_bytes,budget,checksum");
    measure(1);
    measure(4);
    measure(8);
    return 0;
}
