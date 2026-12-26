// A paced, local CPU queue. All observations come from this process.
// The AVP capture uses a separate instrumented run outside the trial table.
#define _POSIX_C_SOURCE 200809L
#include "asys_profile.h"
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CHECK(e) do { if (!(e)) { fprintf(stderr,"profile:%d %s\n",__LINE__,#e); exit(1); } } while (0)
enum { WIDTH=16, BURSTS=12, JOBS=WIDTH*BURSTS, RUNS=3, N=6, SAMPLES=RUNS*JOBS };
static const uint64_t workload=UINT64_C(4352216321); /* local example revision */
static const AVPRecipe recipes[N]={
    // id batch workers GPU% fusion depth wait      merge cache flags
    {1, 1, 1, 0, 0, 16, AVP_POLL,  0, 0, AVP_VERIFIED},
    {2, 1, 1, 0, 0, 16, AVP_EVENT, 0, 0, AVP_VERIFIED},
    {3, 8, 1, 0, 1, 32, AVP_POLL,  0, 1, AVP_VERIFIED},
    {4, 8, 1, 0, 1, 32, AVP_EVENT, 1, 1, AVP_VERIFIED},
    {5, 4, 2, 0, 0, 32, AVP_EVENT, 0, 1, AVP_VERIFIED},
    {6,16, 2, 0, 1, 64, AVP_EVENT, 1, 0, AVP_VERIFIED}
};
typedef struct {
    pthread_mutex_t lock;
    pthread_cond_t work, changed;
    atomic_uint available;
    AVPRecipe recipe;
    AVPCollector *trace;
    uint32_t coeff[32],result[JOBS];
    unsigned head,tail,done,started,stop,signals;
    uint64_t stamp[JOBS],latency[JOBS],cpu_ns,idle_ns,polls,wakes,empty;
} Queue;
typedef struct {
    AVPTrial trial;
    uint64_t latency[SAMPLES],polls,empty;
} Sample;

static uint64_t clock_ns(clockid_t clock) {
    struct timespec t;
    CHECK(!clock_gettime(clock,&t));
    return (uint64_t)t.tv_sec*1000000000u+(uint64_t)t.tv_nsec;
}
static uint64_t now(void) {
#ifdef CLOCK_MONOTONIC_RAW
    return clock_ns(CLOCK_MONOTONIC_RAW);
#else
    return clock_ns(CLOCK_MONOTONIC);
#endif
}
static void pause_between_bursts(void) {
    const struct timespec d={0,750000};
    CHECK(!nanosleep(&d,NULL));
}
static uint32_t coefficient(uint32_t i) {
    for (unsigned j=0;j<32;j++) i=(i+i/7u)*0x9e3779b9u+23u;
    return i;
}
static uint32_t lane(uint32_t i,uint32_t id,uint32_t c) {
    return ((id+13u)*17u+i)*c+(i*0xf421u);
}
static uint32_t job(Queue *q,uint32_t id) {
    uint32_t tmp[32],sum=0;
    for (unsigned i=0;i<32;i++) {
        uint32_t v=lane(i,id,q->recipe.cache?q->coeff[i]:coefficient(i));
        if (q->recipe.fusion) sum=(sum^v)*37u;
        else tmp[i]=v;
    }
    if (!q->recipe.fusion) for (unsigned i=0;i<32;i++) sum=(sum^tmp[i])*37u;
    return sum;
}
static void record(Queue *q,uint32_t kind,uint64_t value,uint64_t duration,uint32_t flags) {
    if (!q->trace) return;
    AVPEvent e={now(),7,value,duration,kind,1,flags,0};
    CHECK(!avp_record(q->trace,&e));
}

static void *worker(void *arg) {
    Queue *q=arg;
    uint64_t start=clock_ns(CLOCK_THREAD_CPUTIME_ID),polls=0,idle=0;
    CHECK(!pthread_mutex_lock(&q->lock));
    q->started++;
    CHECK(!pthread_cond_broadcast(&q->changed));
    for (;;) {
        while (!q->stop && q->head==q->tail) {
            uint64_t t=now();
            if (q->recipe.wait==AVP_EVENT) {
                CHECK(!pthread_cond_wait(&q->work,&q->lock));
                if (!q->stop) {
                    ++q->wakes;
                    if (q->tail==q->head) ++q->empty;
                    record(q,AVP_WAKE,q->tail-q->head,now()-t,0);
                }
            } else {
                CHECK(!pthread_mutex_unlock(&q->lock));
                while (!atomic_load_explicit(&q->available,memory_order_acquire)) {
                    if ((++polls&4095u)==0) sched_yield();
                }
                CHECK(!pthread_mutex_lock(&q->lock));
            }
            idle+=now()-t;
        }
        if (q->stop) break;
        unsigned begin=q->head, n=q->tail-q->head;
        if (n>q->recipe.batch) n=q->recipe.batch;
        q->head+=n;
        if (q->head==q->tail) atomic_store_explicit(&q->available,0,memory_order_release);
        CHECK(!pthread_cond_signal(&q->changed));
        CHECK(!pthread_mutex_unlock(&q->lock));
        for (unsigned i=begin;i<begin+n;i++) {
            q->result[i]=job(q,i);
            q->latency[i]=now()-q->stamp[i];
        }
        CHECK(!pthread_mutex_lock(&q->lock));
        if (q->trace) for (unsigned i=begin;i<begin+n;i++) {
            record(q,AVP_DEVICE_LATENCY,i,q->latency[i],0);
            record(q,AVP_DEADLINE,1000000,q->latency[i],0);
        }
        q->done+=n;
        if (q->done==JOBS) CHECK(!pthread_cond_signal(&q->changed));
    }
    q->cpu_ns+=clock_ns(CLOCK_THREAD_CPUTIME_ID)-start;
    q->idle_ns+=idle;q->polls+=polls;
    CHECK(!pthread_mutex_unlock(&q->lock));
    return NULL;
}
static void measure(Sample *s,const AVPRecipe *recipe,AVPCollector *trace) {
    Queue q={0};
    CHECK(!pthread_mutex_init(&q.lock,NULL));
    CHECK(!pthread_cond_init(&q.work,NULL));
    CHECK(!pthread_cond_init(&q.changed,NULL));
    atomic_init(&q.available,0);
    q.recipe=*recipe;q.trace=trace;
    for (unsigned i=0;i<32;i++) q.coeff[i]=coefficient(i);
    pthread_t threads[2];
    for (unsigned i=0;i<recipe->threads;i++) CHECK(!pthread_create(threads+i,NULL,worker,&q));
    CHECK(!pthread_mutex_lock(&q.lock));
    while (q.started<recipe->threads) CHECK(!pthread_cond_wait(&q.changed,&q.lock));
    const uint64_t start=now();
    // Deliberately signal once with no work. Count only actual wait returns.
    if (recipe->wait==AVP_EVENT) CHECK(!pthread_cond_signal(&q.work));
    CHECK(!pthread_mutex_unlock(&q.lock));
    for (unsigned b=0;b<BURSTS;b++) {
        pause_between_bursts();
        CHECK(!pthread_mutex_lock(&q.lock));
        while (q.tail-q.head+WIDTH>recipe->depth) CHECK(!pthread_cond_wait(&q.changed,&q.lock));
        const uint64_t sent=now();
        for (unsigned j=0;j<WIDTH;j++) {
            q.stamp[q.tail++]=sent;
            record(&q,AVP_REQUEST,q.tail,0,AVP_MERGEABLE);
        }
        record(&q,AVP_QUEUE_DEPTH,q.tail-q.head,0,0);
        atomic_store_explicit(&q.available,1,memory_order_release);
        if (recipe->wait==AVP_EVENT) {
            unsigned signals=recipe->merge?1:WIDTH;
            for (unsigned j=0;j<signals;j++) {
                if (recipe->merge) CHECK(!pthread_cond_broadcast(&q.work));
                else CHECK(!pthread_cond_signal(&q.work));
                ++q.signals;
                record(&q,AVP_NOTIFY,q.tail,0,AVP_MERGEABLE);
            }
        }
        CHECK(!pthread_mutex_unlock(&q.lock));
    }
    CHECK(!pthread_mutex_lock(&q.lock));
    while (q.done!=JOBS) CHECK(!pthread_cond_wait(&q.changed,&q.lock));
    const uint64_t wall=now()-start;
    q.stop=1;
    atomic_store_explicit(&q.available,1,memory_order_release);
    CHECK(!pthread_cond_broadcast(&q.work));
    CHECK(!pthread_mutex_unlock(&q.lock));
    for (unsigned i=0;i<recipe->threads;i++) CHECK(!pthread_join(threads[i],NULL));
    uint64_t cpu_bp=q.cpu_ns*10000u/(wall*recipe->threads);
    record(&q,AVP_CPU,cpu_bp>10000?10000:cpu_bp,0,0);
    for (unsigned i=0;i<JOBS;i++) {
        uint32_t expected=0;
        for (unsigned j=0;j<32;j++) expected=(expected^lane(j,i,q.coeff[j]))*37u;
        CHECK(q.result[i]==expected);
    }
    AVPTrial *t=&s->trial;
    memcpy(s->latency+t->jobs,q.latency,sizeof q.latency);
    t->recipe=*recipe;t->origin=AVP_LOCAL;t->workload=workload;
    t->jobs+=JOBS;t->runs++;t->elapsed_ns+=wall;
    t->cost[AVP_CPU_NS]+=q.cpu_ns;
    t->cost[AVP_IDLE_NS]+=q.idle_ns;
    t->cost[AVP_WAKEUPS]+=q.wakes;
    t->cost[AVP_SUBMITS]+=q.signals;
    t->known=(1u<<AVP_CPU_NS)|(1u<<AVP_IDLE_NS)|(1u<<AVP_WAKEUPS)|(1u<<AVP_SUBMITS);
    s->polls+=q.polls;s->empty+=q.empty;
    CHECK(!pthread_cond_destroy(&q.changed) && !pthread_cond_destroy(&q.work));
    CHECK(!pthread_mutex_destroy(&q.lock));
}

static int compare(const void *a,const void *b) {
    uint64_t x=*(const uint64_t *)a,y=*(const uint64_t *)b;
    return (x>y)-(x<y);
}
static void flush_trace(AVPCollector *c,const char *path) {
    FILE *file=fopen(path,"wb");
    CHECK(file);
    AVPStats stats;
    do {
        uint8_t buf[4096];
        uint64_t bytes=avp_export(c,64,buf,sizeof buf);
        CHECK(bytes && fwrite(buf,1,bytes,file)==bytes);
        CHECK(!avp_stats(c,&stats));
    } while (stats.queued);
    CHECK(!stats.dropped && !stats.filtered && !fclose(file));
}
int main(int argc,char **argv) {
    if (argc!=3 || avp_abi()!=AVP_ABI) return 2;
    Sample trace={0},samples[N]={0};
    AVPCollector *collector=avp_new(workload,AVP_LOCAL,1,2048);
    CHECK(collector);
    measure(&trace,&recipes[1],collector);
    flush_trace(collector,argv[1]);
    avp_drop(collector);
    for (unsigned pass=0;pass<RUNS;pass++) for (unsigned i=0;i<N;i++) {
        unsigned k=(i+2*pass)%N;
        measure(&samples[k],&recipes[k],NULL);
    }
    // Illustrative model coefficients in abstract points, no power meter.
    AVPRequest req={.workload=workload,.weight={[AVP_CPU_NS]=1,[AVP_WAKEUPS]=2000,[AVP_SUBMITS]=100},
        .goal=AVP_BALANCED,.basis=AVP_MODEL,.origin=AVP_LOCAL,.max_threads=2,.max_depth=64,
        .min_runs=RUNS,.min_jobs=SAMPLES};
    AVPTrial trials[N];
    printf("{\"trace_wakes\":%" PRIu64 ",\"trace_empty\":%" PRIu64 ",\"trials\":[",
           trace.trial.cost[AVP_WAKEUPS],trace.empty);
    for (unsigned i=0;i<N;i++) {
        Sample *s=samples+i;
        qsort(s->latency,SAMPLES,sizeof(uint64_t),compare);
        AVPTrial *t=trials+i;
        *t=s->trial;
        t->p50_ns=s->latency[(SAMPLES*50+99)/100-1];
        t->p95_ns=s->latency[(SAMPLES*95+99)/100-1];
        t->p99_ns=s->latency[(SAMPLES*99+99)/100-1];
        printf("%s{\"id\":%u,\"jobs\":%" PRIu64 ",\"elapsed_ns\":%" PRIu64 ","
               "\"cpu_ns\":%" PRIu64 ",\"idle_ns\":%" PRIu64 ",\"wakeups\":%" PRIu64 ","
               "\"empty\":%" PRIu64 ",\"signals\":%" PRIu64 ",\"polls\":%" PRIu64 ","
               "\"p50_ns\":%" PRIu64 ",\"p95_ns\":%" PRIu64 ",\"p99_ns\":%" PRIu64 "}",
               i?",":"",t->recipe.id,t->jobs,t->elapsed_ns,t->cost[AVP_CPU_NS],t->cost[AVP_IDLE_NS],
               t->cost[AVP_WAKEUPS],s->empty,t->cost[AVP_SUBMITS],s->polls,t->p50_ns,t->p95_ns,t->p99_ns);
    }
    uint8_t data[4096];
    uint64_t bytes=avp_trials_write(&req,trials,N,data,sizeof data);
    FILE *file=fopen(argv[2],"wb");
    CHECK(file && bytes && fwrite(data,1,bytes,file)==bytes && !fclose(file));
    printf("],\"selected\":[");
    for (uint32_t goal=1;goal<=7;goal++) {
        req.goal=goal;
        AVPPlan plan;
        CHECK(!avp_select(&req,trials,N,&plan));
        printf("%s%u",goal==1?"":",",plan.trial.recipe.id);
    }
    puts("]}");
    return 0;
}
