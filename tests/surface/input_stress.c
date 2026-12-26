/* CPU-only, deterministic event producer(s) and one real generated dispatcher. */
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#else
#define _POSIX_C_SOURCE 200809L
#endif
#include "input.generated.h"
#include "raw.generated.h"
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#define REQUIRE(x) do { if (!(x)) { \
    fprintf(stderr,"line %d: %s\n",__LINE__,#x); exit(1); } } while (0)
enum { PRODUCERS=4, BURST=16, RING=256, SAMPLE_EVERY=128 };
typedef struct Sample {
    uint64_t before, delivered;
    uint32_t device, index;
} Sample;
typedef struct Consumer {
    Sample *samples;
    uint64_t seen[PRODUCERS], calls, packets, total, n_samples;
    uint32_t n, devices;
} Consumer;
typedef struct Producer {
    AINQueue *q;
    uint32_t n, device;
    atomic_uint *full;
} Producer;

static uint64_t now_ns(void) {
#ifdef __APPLE__
    /* Standard CLOCK_MONOTONIC on Darwin can quantize a short handoff to zero. */
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    struct timespec ts;
    REQUIRE(!clock_gettime(CLOCK_MONOTONIC,&ts));
    return (uint64_t)ts.tv_sec*1000000000u+(uint64_t)ts.tv_nsec;
#endif
}

static AINEvent source(uint32_t i,uint32_t dev,uint64_t before) {
    AINEvent e={.time_ns=before,.surface=10+dev,.generation=UINT64_C(0x200000003),
                .device=dev,.stream=i/BURST,.flags=AIN_MERGEABLE};
    unsigned pos=i%BURST;
    if (pos<8) {
        e.kind=AIN_RELATIVE;
        e.x=(int64_t)i+1;e.y=-e.x;e.z=7;e.w=-9;
    } else if (pos<10) {
        e.kind=AIN_KEY;e.code=42;e.phase=pos==8?AIN_DOWN:AIN_UP;
    } else if (pos<15) {
        e.kind=AIN_MOTION;e.x=i;e.y=dev;
    } else {
        e.kind=AIN_FRAME;e.phase=AIN_DONE;
    }
    return e;
}

static void send_burst(Producer *p,uint32_t i) {
    AINEvent events[BURST];
    uint64_t before=now_ns();
    for (uint32_t j=0;j<BURST;++j) events[j]=source(i+j,p->device,before);
    uint32_t sent=0;
    while (sent<BURST) {
        uint32_t take;
        int rc=ain_push(p->q,events+sent,BURST-sent,&take);
        REQUIRE((rc==AIN_OK && take==BURST-sent) || (rc==AIN_FULL && take<BURST-sent) ||
                (rc==AIN_BUSY && !take));
        sent+=take;
        if (rc==AIN_FULL) atomic_store_explicit(p->full,1,memory_order_release);
        if (!take) sched_yield();
    }
}

static void *produce(void *ptr) {
    Producer *p=ptr;
    for (uint32_t i=0;i<p->n;i+=BURST) send_burst(p,i);
    return NULL;
}

/* Every packet must account for the next source range on its originating device.
   Timestamps are sampled before building a burst, so retries count towards latency. */
static void receive(void *ctx,const AINPacket *p,uint32_t n) {
    Consumer *c=ctx;
    REQUIRE(n>0);
    const uint32_t route=p->route;
    ++c->calls;
    c->packets+=n;
    for (uint32_t j=0;j<n;++j,++p) {
        const AINEvent *e=&p->event;
        REQUIRE(e->device<c->devices && p->sources && p->sources<=8);
        uint32_t dev=(uint32_t)e->device;
        uint32_t i=(uint32_t)c->seen[dev];
        unsigned pos=i%BURST;
        /* Rotate within each 128-event interval, also sampling merged packets. */
        unsigned block=i/SAMPLE_EVERY;
        unsigned sample=block*SAMPLE_EVERY+(block*17+dev*13)%SAMPLE_EVERY;
        if (sample>=i && sample<i+p->sources) {
            REQUIRE(c->n_samples < (uint64_t)c->n*c->devices/SAMPLE_EVERY);
            c->samples[c->n_samples++]=(Sample){p->first_ns,now_ns(),dev,sample};
        }
        REQUIRE(i<c->n && e->stream==i/BURST && e->surface==10+dev &&
                e->generation==UINT64_C(0x200000003) && p->first_ns==e->time_ns);
        REQUIRE(p->route==route);
        if (pos<8) {
            int64_t m=p->sources;
            int64_t sum=m*(i+1)+m*(m-1)/2;
            REQUIRE(pos+m<=8 && e->kind==AIN_RELATIVE && e->x==sum &&
                    e->y==-sum && e->z==7*m && e->w==-9*m);
        } else if (pos<10) {
            REQUIRE(p->sources==1 && e->kind==AIN_KEY && e->code==42 &&
                    e->phase==(pos==8?AIN_DOWN:AIN_UP));
        } else if (pos<15) {
            REQUIRE(pos+p->sources<=15 && e->kind==AIN_MOTION &&
                    e->x==i+p->sources-1 && e->y==dev);
        } else {
            REQUIRE(p->sources==1 && e->kind==AIN_FRAME && e->phase==AIN_DONE);
        }
        c->seen[dev]+=p->sources;
        c->total+=p->sources;
    }
}

static void dispatch(AINQueue *q,Consumer *c,int raw) {
    static const ain_demo_handlers reduced={receive,receive,receive,receive,receive,receive,receive};
    static const ain_raw_handlers original={receive,receive,receive,receive,receive,receive,receive};
    AINPacket scratch[61];
    AINBatch b;
    uint64_t before=c->total,calls=c->calls,packets=c->packets;
    int rc=raw ? ain_raw_dispatch(q,113,scratch,61,&original,c,&b)
               : ain_demo_dispatch(q,113,scratch,61,&reduced,c,&b);
    REQUIRE(rc==AIN_OK || rc==AIN_FULL || rc==AIN_EMPTY || rc==AIN_BUSY);
    REQUIRE(c->total-before==b.consumed && c->calls-calls==b.groups &&
            c->packets-packets==b.packets && b.packets+b.merged==b.consumed);
    if (!b.consumed) sched_yield();
}

int main(int argc,char **argv) {
    REQUIRE(argc==5);
    unsigned mode=(unsigned)strtoul(argv[1],NULL,10);
    uint32_t n=(uint32_t)strtoul(argv[2],NULL,10);
    int raw=!strcmp(argv[3],"raw");
    REQUIRE(n>=4096 && n<=16777216 && n%SAMPLE_EVERY==0);
    uint32_t devices=mode==AIN_MPSC ? PRODUCERS : 1;
    uint64_t total=(uint64_t)n*devices;
    AINQueue *q=ain_new(RING,mode);
    Consumer c={.samples=calloc(total/SAMPLE_EVERY,sizeof(Sample)),.n=n,.devices=devices};
    REQUIRE(q && c.samples);
    Producer producer[PRODUCERS];
    pthread_t workers[PRODUCERS];
    atomic_uint full=0;
    for (unsigned d=0;d<devices;++d) producer[d]=(Producer){q,n,d,&full};
    uint64_t start=now_ns();
    if (mode==AIN_SERIAL) {
        for (uint32_t i=0;i<n;i+=BURST) {
            send_burst(producer,i);
            if ((i+BURST)%128==0) while (c.total<i+BURST) dispatch(q,&c,raw);
        }
    } else {
        for (unsigned d=0;d<devices;++d) REQUIRE(!pthread_create(workers+d,NULL,produce,producer+d));
        /* Make pressure reproducible even on a lightly loaded machine. */
        while (!atomic_load_explicit(&full,memory_order_acquire)) sched_yield();
        while (c.total<total) dispatch(q,&c,raw);
        for (unsigned d=0;d<devices;++d) REQUIRE(!pthread_join(workers[d],NULL));
    }
    uint64_t elapsed=now_ns()-start;
    AINStats stats;
    REQUIRE(!ain_stats(q,&stats) && !ain_drop(q));
    REQUIRE(c.total==total && stats.submitted==total && stats.consumed==total &&
            stats.packets==c.packets && stats.merged==total-c.packets);
    REQUIRE(raw ? c.packets==total : c.packets<total);
    REQUIRE(mode==AIN_SERIAL || stats.pressure>0);
    REQUIRE(c.n_samples==total/SAMPLE_EVERY);
    for (uint32_t d=0;d<devices;++d) REQUIRE(c.seen[d]==n);
    struct rusage usage;
    REQUIRE(getrusage(RUSAGE_SELF,&usage)==0);
    uint64_t peak=(uint64_t)usage.ru_maxrss;
#ifndef __APPLE__
    peak*=1024;
#endif
    FILE *f=fopen(argv[4],"wx");
    REQUIRE(f);
    fprintf(f,"device,index,before_ns,delivered_ns\n");
    for (uint64_t i=0;i<c.n_samples;++i) {
        Sample s=c.samples[i];
        REQUIRE(s.delivered>=s.before);
        fprintf(f,"%u,%u,%" PRIu64 ",%" PRIu64 "\n",s.device,s.index,s.before,s.delivered);
    }
    REQUIRE(!ferror(f) && !fclose(f));
    free(c.samples);
    printf("{\"elapsed_ns\":%" PRIu64 ",\"events\":%" PRIu64 ",\"devices\":%u,"
           "\"packets\":%" PRIu64 ",\"callbacks\":%" PRIu64 ",\"pressure\":%" PRIu64 ","
           "\"contention\":%" PRIu64 ",\"ring_bytes\":%" PRIu64 ",\"peak_rss_bytes\":%" PRIu64 "}\n",
           elapsed,total,devices,c.packets,c.calls,stats.pressure,stats.contention,stats.reserved_bytes,peak);
}
