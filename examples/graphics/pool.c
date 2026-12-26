/* Host integration example. Real shared bytes, simulated Guest and ordered
 * GPU timelines. No Cocoa-Way, device, VM, render loop or SDK installation. */
#define _DEFAULT_SOURCE
#define _DARWIN_C_SOURCE
#include "gfx_pool.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#define CHECK(x) do { if (!(x)) {fprintf(stderr,"pool:%d: %s\n",__LINE__,#x);exit(1);} } while (0)
#define MIB (UINT64_C(1)<<20)
#define PAGE 16384u
#define COMMAND (8*MIB)
#define STRIDE (1920u*4u)
#define HEIGHT 1080u

/* 11 observed mapped lengths before the first rejected 8 MiB request.
 * A separate high-water variant rounds 49.1 MiB up to a 16 KiB granule. */
static const uint64_t lengths[]={8306688,147456,1048576,COMMAND,262144,
    16384,16384,8306688,8306688,8306688,8306688,72090};

static uint64_t clock_ns(clockid_t clock) {
    struct timespec t;
    CHECK(!clock_gettime(clock,&t));
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static void pattern(const uint8_t *p,uint64_t n,uint8_t tag) {
    for (uint64_t i=0;i<n;i+=PAGE) CHECK(p[i]==tag);
    CHECK(p[n-1]==tag);
}
static void initialize(void *pool,uint64_t h,uint8_t tag) {
    uint8_t *p=ag_pool_map(pool,h);
    CHECK(p);
    memset(p,tag,ag_pool_size(pool,h));
    pattern(p,ag_pool_size(pool,h),tag);
    CHECK(!ag_pool_unmap(pool,h));
}
static uint64_t second_queue(uint64_t f) { return 10*f+7; }

int main(int argc,char **argv) {
    unsigned mb=50,extra=0,frames=4096;
    if (argc!=1 && argc!=4 && argc!=5) {
        fprintf(stderr,"usage: pool [50|58 0|1 FRAMES [NEW_TRACE.csv]]\n");
        return 2;
    }
    if (argc>=4) {
        mb=(unsigned)strtoul(argv[1],NULL,10);
        extra=(unsigned)strtoul(argv[2],NULL,10);
        frames=(unsigned)strtoul(argv[3],NULL,10);
    }
    CHECK((mb==50 || mb==58) && extra<=1 && frames>=494 && frames<=100000);
    FILE *trace=argc==5?fopen(argv[4],"wx"):NULL;
    CHECK(argc!=5 || trace);
    if (trace) fprintf(trace,"frame,ns,request,wait_events,offset,bytes,deferred,written,tag\n");
    const uint64_t budget=mb*MIB,window=64*MIB,initial=51412992+extra*5*PAGE;
    /* A guard catches accesses anywhere past the physical prefix, even while
     * the high end of the aperture is still mapped into the address space. */
    uint8_t *region=mmap(NULL,window+PAGE,PROT_NONE,MAP_SHARED|MAP_ANON,-1,0);
    CHECK(region!=MAP_FAILED);
    uint8_t *base=region+(PAGE-(uintptr_t)region%PAGE)%PAGE;
    CHECK(!mprotect(base,budget,PROT_READ|PROT_WRITE));
    void *pool=ag_pool_new(base,window,budget,24,1);
    CHECK(pool);
    uint64_t ids[12],end=0;
    for (unsigned i=0;i<11+extra;i++) {
        CHECK(!ag_pool_alloc(pool,lengths[i],PAGE,0,&ids[i]));
        CHECK(ag_pool_offset(pool,ids[i])==end);
        initialize(pool,ids[i],(uint8_t)(i+1));
        end+=(lengths[i]+PAGE-1)/PAGE*PAGE;
    }
    CHECK(end==initial && ag_pool_stat(pool,AG_POOL_USED)==initial);
    uint64_t old=0,old_offset=0,release_at=0;
    uint8_t tag=4,old_tag=0;
    unsigned rotations=0,waiting=0,overlap=0;
    uint64_t written=0,check=0;
    CHECK(!ag_pool_retain(pool,ids[3])); /* asynchronous Guest map */
    uint64_t start=clock_ns(CLOCK_MONOTONIC),cpu=clock_ns(CLOCK_PROCESS_CPUTIME_ID);
    for (unsigned f=1;f<=frames;f++) {
        uint64_t t=clock_ns(CLOCK_MONOTONIC);
        int status=0;
        unsigned waits=0;
        /* The two queues progress independently. No wall-clock sleeps. */
        if (f>2) CHECK(!ag_pool_complete(pool,0,f-2));
        if (f>3) CHECK(!ag_pool_complete(pool,1,second_queue(f-3)));
        if (old) {
            CHECK(ag_pool_offset(pool,old)==old_offset);
            pattern(base+old_offset,COMMAND,old_tag);
            if (f==release_at) {
                CHECK(!ag_pool_release(pool,old));
                CHECK(ag_pool_offset(pool,old)==UINT64_MAX);
                old=0;
            }
        }
        if (f>1 && (f-1)%493==0) {
            CHECK(!old);
            old=ids[3];old_offset=ag_pool_offset(pool,old);old_tag=tag;
            CHECK(!ag_pool_retire(pool,old));
            CHECK(ag_pool_waiting(pool,0)==f-1);
            CHECK(ag_pool_waiting(pool,1)==second_queue(f-1));
            uint64_t plan=UINT64_MAX,next=0;
            status=ag_pool_plan(pool,COMMAND,PAGE,&plan);
            CHECK(status==(mb==50?AG_POOL_AGAIN:0));
            CHECK(ag_pool_alloc(pool,COMMAND,PAGE,f,&next)==status);
            rotations++;
            if (status==AG_POOL_AGAIN) {
                /* The host reacts to three events, never spins or increases
                 * the cap. The earlier queue alone does not release the slot. */
                CHECK(!next && plan==UINT64_MAX);
                CHECK(!ag_pool_complete(pool,0,f-1));waits++;
                CHECK(ag_pool_plan(pool,COMMAND,PAGE,&plan)==AG_POOL_AGAIN);
                CHECK(!ag_pool_release(pool,old));waits++;
                CHECK(ag_pool_plan(pool,COMMAND,PAGE,&plan)==AG_POOL_AGAIN);
                pattern(base+old_offset,COMMAND,old_tag);
                CHECK(!ag_pool_complete(pool,1,second_queue(f-1)));waits++;
                CHECK(ag_pool_offset(pool,old)==UINT64_MAX);
                CHECK(!ag_pool_plan(pool,COMMAND,PAGE,&plan) && plan==old_offset);
                CHECK(!ag_pool_alloc(pool,COMMAND,PAGE,f,&next));
                old=0;waiting++;
            } else {
                CHECK(ag_pool_stat(pool,AG_POOL_USED)==initial+COMMAND);
                CHECK(plan!=old_offset);
                release_at=f+3;overlap++;
            }
            CHECK(ag_pool_offset(pool,next)==plan && ag_pool_frame(pool,next)==f);
            ids[3]=next;tag++;
            initialize(pool,next,tag);
            CHECK(!ag_pool_retain(pool,next));
        }
        /* Four 1080p surfaces. Change 64 scanlines, or a full frame every
         * 128th submission. The simulated device reads real backing bytes. */
        uint64_t image=ids[7+(f-1)%4];
        uint8_t *pixels=ag_pool_map(pool,image);
        CHECK(pixels);
        unsigned rows=f%128==0?HEIGHT:64;
        uint64_t offset=STRIDE*((f*37)%(HEIGHT-rows+1));
        uint64_t bytes=STRIDE*rows;
        memset(pixels+offset,(uint8_t)f,bytes);
        written+=bytes;
        CHECK(!ag_pool_unmap(pool,image));
        uint64_t batch[]={ids[3],image},ticket=0;
        CHECK(!ag_pool_prepare(pool,batch,2,0,f,&ticket));
        if (f==491) {
            /* Only a definitely rejected handoff may be rolled back. */
            CHECK(!ag_pool_rollback(pool,ticket));
            CHECK(!ag_pool_prepare(pool,batch,2,0,f,&ticket));
        }
        CHECK(!ag_pool_commit(pool,ticket));
        CHECK(!ag_pool_submit(pool,ids[3],1,second_queue(f)));
        uint64_t address=ag_pool_offset(pool,ids[3]);
        const uint8_t *sample=base+ag_pool_offset(pool,image)+offset;
        pattern(sample,bytes,(uint8_t)f);
        CHECK(base[address+((f*UINT64_C(16384))%COMMAND)]==tag);
        check=check*31+sample[bytes-1]+tag;
        uint64_t used=ag_pool_stat(pool,AG_POOL_USED);
        CHECK(used<=budget && used==initial+(old?COMMAND:0));
        CHECK(ag_pool_stat(pool,AG_POOL_PEAK_END)<=budget);
        uint64_t ns=clock_ns(CLOCK_MONOTONIC)-t;
        if (trace) fprintf(trace,"%u,%" PRIu64 ",%d,%u,%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%u\n",
                           f,ns,status,waits,address,used,ag_pool_stat(pool,AG_POOL_DEFERRED),bytes,tag);
    }
    uint64_t wall_ns=clock_ns(CLOCK_MONOTONIC)-start;
    uint64_t cpu_ns=clock_ns(CLOCK_PROCESS_CPUTIME_ID)-cpu;
    if (trace) CHECK(!fclose(trace));
    if (old) CHECK(!ag_pool_release(pool,old));
    CHECK(!ag_pool_release(pool,ids[3]));
    for (unsigned i=0;i<11+extra;i++) CHECK(!ag_pool_retire(pool,ids[i]));
    CHECK(ag_pool_destroy(pool)==AG_POOL_BUSY);
    CHECK(!ag_pool_complete(pool,1,second_queue(frames)));
    CHECK(!ag_pool_complete(pool,0,frames));
    CHECK(!ag_pool_stat(pool,AG_POOL_LIVE) && !ag_pool_stat(pool,AG_POOL_USED));
    CHECK(!ag_pool_stat(pool,AG_POOL_REFS) && !ag_pool_stat(pool,AG_POOL_DEFERRED));
    CHECK(ag_pool_stat(pool,AG_POOL_ALLOCATIONS)==ag_pool_stat(pool,AG_POOL_RECLAIMED));
    CHECK(ag_pool_stat(pool,AG_POOL_PEAK)==initial+(mb==58?COMMAND:0));
    printf("{\"budget\":%" PRIu64 ",\"window\":%" PRIu64 ",\"initial\":%" PRIu64
           ",\"peak\":%" PRIu64 ",\"peak_end\":%" PRIu64 ",\"allocations\":%" PRIu64
           ",\"reclaimed\":%" PRIu64 ",\"submissions\":%" PRIu64 ",\"rollbacks\":%" PRIu64
           ",\"frames\":%u,\"rotations\":%u,\"waited\":%u,\"overlapped\":%u,\"image_bytes_written\":%" PRIu64
           ",\"wall_ns\":%" PRIu64 ",\"cpu_ns\":%" PRIu64 ",\"checksum\":%" PRIu64 "}\n",
           budget,window,initial,ag_pool_stat(pool,AG_POOL_PEAK),ag_pool_stat(pool,AG_POOL_PEAK_END),
           ag_pool_stat(pool,AG_POOL_ALLOCATIONS),ag_pool_stat(pool,AG_POOL_RECLAIMED),
           ag_pool_stat(pool,AG_POOL_SUBMISSIONS),ag_pool_stat(pool,AG_POOL_ROLLBACKS),
           frames,rotations,waiting,overlap,written,wall_ns,cpu_ns,check);
    CHECK(!ag_pool_destroy(pool));
    CHECK(!munmap(region,window+PAGE));
    return 0;
}
