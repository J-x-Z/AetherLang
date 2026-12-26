#define _POSIX_C_SOURCE 200809L
#include "asys_profile.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CHECK(e) do { if (!(e)) { fprintf(stderr,"profile:%d %s\n",__LINE__,#e); exit(1); } } while (0)
#define OK(e) do { int32_t rc_=(e); if (rc_) { fprintf(stderr,"profile:%d %s -> %d %s\n", \
    __LINE__,#e,rc_,avp_error(rc_)); exit(1); } } while (0)

static uint64_t now(void) {
    struct timespec t;
#ifdef CLOCK_MONOTONIC_RAW
    CHECK(!clock_gettime(CLOCK_MONOTONIC_RAW,&t));
#else
    CHECK(!clock_gettime(CLOCK_MONOTONIC,&t));
#endif
    return (uint64_t)t.tv_sec*1000000000u+(uint64_t)t.tv_nsec;
}
static void file(const char *path,const uint8_t *data,uint64_t n) {
    FILE *f=fopen(path,"wb");
    CHECK(f && n && fwrite(data,1,n,f)==n && !fclose(f));
}

static void capture_edges(void) {
    CHECK(!avp_new(0,AVP_LOCAL,1,1) && !avp_new(1,0,1,2));
    CHECK(!avp_new(1,AVP_LOCAL,0,2) && !avp_new(1,AVP_LOCAL,1,65537));
    AVPCollector *c=avp_new(123,AVP_EXTERNAL,1,3);
    CHECK(c);
    AVPEvent e={1,0,10001,0,AVP_CPU,0,0,0};
    CHECK(avp_record(c,&e)==AVP_INVALID);
    e.kind=AVP_NOTIFY;e.flags=AVP_MERGEABLE;
    for (unsigned i=1;i<=3;i++) { e.time_ns=i; OK(avp_record(c,&e)); }
    e.time_ns=2;
    CHECK(avp_record(c,&e)==AVP_SEQUENCE);
    e.time_ns=4;
    CHECK(avp_record(c,&e)==AVP_DROPPED);
    uint8_t data[1024];
    AVPStats stats;
    uint64_t n=avp_export(c,2,NULL,0);
    CHECK(n==296 && !avp_export(c,2,data,n-1));
    OK(avp_stats(c,&stats));
    CHECK(stats.queued==3 && stats.dropped==1 && !stats.exported && !stats.batches);
    CHECK(avp_export(c,2,data,n)==n);
    for (unsigned i=5;i<=6;i++) {e.time_ns=i;OK(avp_record(c,&e));}
    CHECK(avp_count(c,0,1)==AVP_INVALID);
    OK(avp_count(c,AVP_VM_EXIT,UINT64_MAX));
    CHECK(avp_count(c,AVP_VM_EXIT,1)==AVP_LIMIT);
    uint64_t m=avp_export(c,4,data+n,sizeof data-n);
    CHECK(m==344);
    AVPReport out;
    OK(avp_analyze(data,n+m,500,&out));
    CHECK(out.stats.counts[AVP_VM_EXIT]==UINT64_MAX && out.stats.events==6);
    CHECK(out.stats.dropped==1 && out.stats.exported==5 && !out.coalescible && (out.hints&AVP_PARTIAL));
    CHECK(out.last_ns==6 && out.first_ns==1);
    CHECK(avp_analyze(data,n+m-1,500,&out)==AVP_FORMAT);
    CHECK(avp_analyze(data+n,m,500,&out)==AVP_SEQUENCE);
    CHECK(out.stats.exported==5); // Failed parse leaves the prior report intact.
    data[0]^=1;
    CHECK(avp_analyze(data,n+m,500,&out)==AVP_FORMAT);
    avp_drop(c);

    c=avp_new(1,AVP_LOCAL,4,16);
    CHECK(c);
    for (unsigned i=0;i<20;i++) {
        e.time_ns=i;e.kind=i%2?AVP_NOTIFY:AVP_REQUEST;
        OK(avp_record(c,&e));
    }
    n=avp_export(c,8,data,sizeof data);
    OK(avp_analyze(data,n,1000,&out));
    CHECK(out.stats.filtered==14 && out.sampled[AVP_REQUEST]==3 && out.sampled[AVP_NOTIFY]==3);
    CHECK((out.hints&AVP_PARTIAL) && !out.coalescible && !out.batchable);
    avp_drop(c);
}
static void synthetic_events(const char *path) {
    AVPCollector *c=avp_new(555,AVP_FIXTURE,1,64);
    CHECK(c);
    uint64_t t=0;
#define SAMPLE(kind,key,val,duration,flags) do { \
    AVPEvent e_={t+=100,key,val,duration,kind,3,flags,0}; OK(avp_record(c,&e_)); } while (0)
    for (int i=0;i<3;i++) SAMPLE(AVP_VM_EXIT,42,0,0,0);
    SAMPLE(AVP_VM_EXIT,77,0,0,0);
    for (int i=0;i<3;i++) SAMPLE(AVP_MMIO,4096,7,0,AVP_WRITE);
    SAMPLE(AVP_MMIO,4096,7,0,AVP_BARRIER|AVP_WRITE);
    SAMPLE(AVP_ACCESS,0x12345018,0,0,0);
    SAMPLE(AVP_ACCESS,0x12345ff0,0,0,0);
    SAMPLE(AVP_ACCESS,0xffee1000,0,0,0);
    for (int i=0;i<2;i++) SAMPLE(AVP_INTERRUPT,8,0,0,AVP_MERGEABLE);
    SAMPLE(AVP_TIMER,4,0,0,0);
    SAMPLE(AVP_QUEUE_DEPTH,3,22,0,0);
    SAMPLE(AVP_DEVICE_LATENCY,1,0,450,0);
    SAMPLE(AVP_PRESSURE,2,5120000,0,0);
    SAMPLE(AVP_CPU,0,9000,0,0);
    SAMPLE(AVP_GPU,0,1100,0,0);
    SAMPLE(AVP_WAKE,0,0,0,0);
    SAMPLE(AVP_WAKE,0,2,0,0);
    SAMPLE(AVP_LOCK_WAIT,13,0,50000,AVP_AVOIDABLE);
    SAMPLE(AVP_LOCK_WAIT,13,0,1000,0);
    SAMPLE(AVP_DEADLINE,4,16666667,21000000,0);
    for (int i=0;i<2;i++) SAMPLE(AVP_NOTIFY,11,0,0,AVP_MERGEABLE);
    for (int i=0;i<2;i++) SAMPLE(AVP_REQUEST,2,0,0,AVP_MERGEABLE);
#undef SAMPLE
    uint8_t buffer[4096];
    uint64_t n=0;
    AVPStats stats;
    do {
        uint64_t size=avp_export(c,5,buffer+n,sizeof buffer-n);
        CHECK(size);
        n+=size;
        OK(avp_stats(c,&stats));
    } while (stats.queued);
    avp_drop(c);
    AVPReport r;
    OK(avp_analyze(buffer,n,500,&r));
    CHECK(r.stats.batches==6 && r.stats.events==28 && r.stats.origin==AVP_FIXTURE);
    CHECK(r.exit_path.key==42 && r.exit_path.hits==3 && r.device_register.hits==4);
    CHECK(r.memory_page.key==0x12345 && r.memory_page.hits==2 && !r.untracked);
    CHECK(r.repeats==2 && r.coalescible==2 && r.batchable==1);
    CHECK(r.max_depth==22 && r.max_pressure==5120000 && r.device_ns==450);
    CHECK(r.empty_wakes==1 && r.wait_ns==51000 && r.avoidable_ns==50000 && r.missed==1);
    CHECK(r.cpu_bp==9000 && r.gpu_bp==1100 && r.hints==254);
    OK(avp_analyze(buffer,n,99,&r));
    CHECK(!r.repeats && !r.coalescible && !r.batchable);
    file(path,buffer,n);
}

static void policy_edges(const char *path) {
    AVPTrial t[4]={0},restored[4];
    for (uint32_t i=0;i<4;i++) {
        t[i].recipe=(AVPRecipe){i+1,2,1,0,1,4,AVP_EVENT,1,1,AVP_VERIFIED};
        t[i].origin=AVP_FIXTURE;t[i].workload=777;t[i].runs=3;t[i].jobs=100;
        t[i].elapsed_ns=10000+i*1000;
        t[i].p50_ns=100;t[i].p95_ns=150;t[i].p99_ns=500-i*75;
        t[i].known=1023;
        t[i].energy_nj=(i+1)*1000;
        for (unsigned j=0;j<10;j++) t[i].cost[j]=100*(4-i);
    }
    t[0].recipe.flags|=AVP_DISPLAY;
    t[2].recipe.gpu_percent=75;t[2].energy_nj=0;
    t[3].recipe.flags=0; // Quarantined even if fast.
    t[3].elapsed_ns=7;
    AVPRequest p={.workload=777,.origin=AVP_FIXTURE,.goal=AVP_PERFORMANCE,.basis=AVP_MODEL,
                    .allow_gpu=1,.max_threads=2,.max_depth=8,.min_runs=3,.min_jobs=100};
    for (unsigned j=0;j<10;j++) p.weight[j]=1;
    AVPPlan plan;
    OK(avp_select(&p,t,4,&plan));
    CHECK(plan.eligible==3 && plan.trial.recipe.id==1);
    p.goal=AVP_HEADLESS;
    OK(avp_select(&p,t,4,&plan));
    CHECK(plan.eligible==2 && plan.trial.recipe.id!=1);
    p.goal=AVP_ENERGY_SAVING;
    OK(avp_select(&p,t,4,&plan));
    CHECK(plan.trial.recipe.id==3 && plan.trial.recipe.gpu_percent==75 && plan.model_points==20 && !plan.measured_nj);
    p.basis=AVP_METER;
    OK(avp_select(&p,t,4,&plan));
    CHECK(plan.eligible==2 && plan.trial.recipe.id==1 && !plan.model_points && plan.measured_nj==10);
    p.basis=AVP_MODEL;
    uint8_t data[1024];
    uint64_t n=avp_trials_write(&p,t,4,NULL,0);
    CHECK(n==912 && !avp_trials_write(&p,t,4,data,n-1));
    CHECK(avp_trials_write(&p,t,4,data,n)==n);
    file(path,data,n);
    uint32_t count=77;
    AVPRequest request;
    CHECK(avp_trials_read(data,n,&request,restored,3,&count)==AVP_LIMIT && count==77);
    OK(avp_trials_read(data,n,&request,restored,4,&count));
    CHECK(count==4 && !memcmp(&p,&request,sizeof p) && !memcmp(t,restored,sizeof t));
    data[12]=1;
    CHECK(avp_trials_read(data,n,&request,restored,4,&count)==AVP_FORMAT);
    data[12]=0;data[144]=0;
    CHECK(avp_trials_read(data,n,&request,restored,4,&count)==AVP_FORMAT);
    p.max_p99_ns=360;
    OK(avp_select(&p,t,4,&plan));
    CHECK(plan.eligible==1 && plan.trial.recipe.id==3);
    p.allow_gpu=0;
    CHECK(avp_select(&p,t,4,&plan)==AVP_NO_MATCH && plan.trial.recipe.id==3);
    p.max_p99_ns=0;p.origin=AVP_EXTERNAL;
    CHECK(avp_select(&p,t,4,&plan)==AVP_NO_MATCH);
    p.origin=AVP_FIXTURE;p.workload=123;
    CHECK(avp_select(&p,t,4,&plan)==AVP_NO_MATCH);
    p.workload=777;p.weight[0]=UINT64_MAX;
    CHECK(avp_select(&p,t,4,&plan)==AVP_LIMIT);
    p.weight[0]=1;
    t[0].known&=~1u;t[0].cost[0]=0;
    OK(avp_select(&p,t,4,&plan));
    CHECK(plan.eligible==1 && plan.trial.recipe.id==2);
    t[1].recipe.id=1;
    CHECK(avp_select(&p,t,4,&plan)==AVP_INVALID);
}

enum { INCREMENTS=1000000, RECORDS=65536 };
static uint64_t record_time(uint32_t period) {
    AVPCollector *c=avp_new(19,AVP_FIXTURE,period,RECORDS);
    CHECK(c);
    AVPEvent e={.kind=AVP_VM_EXIT,.source=1,.key=71};
    uint64_t duration=0;
    for (unsigned round=0;round<2;round++) {
        uint64_t start=now();
        for (unsigned i=0;i<RECORDS;i++) {++e.time_ns;OK(avp_record(c,&e));}
        duration=now()-start;
        AVPStats stats;
        OK(avp_stats(c,&stats));
        CHECK(!stats.dropped && stats.queued==RECORDS/period);
        uint64_t len=avp_export(c,RECORDS,NULL,0);
        uint8_t *data=malloc(len);
        CHECK(data && avp_export(c,RECORDS,data,len)==len);
        free(data);
    }
    avp_drop(c);
    return duration;
}
int main(int argc,char **argv) {
    CHECK(argc==3 && avp_abi()==1);
    CHECK(sizeof(AVPStats)==192 && sizeof(AVPEvent)==48 && sizeof(AVPTrial)==192 && sizeof(AVPRequest)==128);
    capture_edges();
    synthetic_events(argv[1]);
    policy_edges(argv[2]);
    AVPCollector *c=avp_new(17,AVP_FIXTURE,1,1);
    CHECK(c);
    volatile uint64_t raw=0;
    uint64_t start=now();
    for (unsigned i=0;i<INCREMENTS;i++) raw++;
    uint64_t plain=now()-start;
    CHECK(raw==INCREMENTS);
    start=now();
    for (unsigned i=0;i<INCREMENTS;i++) OK(avp_count(c,AVP_VM_EXIT,1));
    uint64_t counter=now()-start;
    AVPStats stats;
    OK(avp_stats(c,&stats));
    CHECK(stats.counts[AVP_VM_EXIT]==INCREMENTS && !stats.events && !stats.queued);
    avp_drop(c);
    uint64_t sampled=record_time(16),full=record_time(1);
    printf("{\"counter_calls\":%d,\"raw_volatile_ns\":%" PRIu64 ",\"counter_ns\":%" PRIu64 ","
           "\"record_calls\":%d,\"period16_ns\":%" PRIu64 ",\"full_ns\":%" PRIu64 "}\n",
           INCREMENTS,plain,counter,RECORDS,sampled,full);
    return 0;
}
