/* Independent byte bitmap oracle and public ABI edge cases. */
#include "gfx_pool.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define CHECK(e) do {if (!(e)) {fprintf(stderr,"checks:%d: %s\n",__LINE__,#e);exit(1);}} while (0)
#define OK(e) CHECK((e)==0)
#define MAX UINT64_MAX
static _Alignas(256) uint8_t arena[8192];

static void lifetimes(void) {
    CHECK(!ag_pool_new(NULL,256,256,4,1));
    CHECK(!ag_pool_new(arena,MAX,256,4,1));
    CHECK(!ag_pool_new(arena,256,0,4,1));
    CHECK(!ag_pool_new(arena,256,256,0,1));
    CHECK(!ag_pool_new(arena,256,256,4,0));
    void *p=ag_pool_new(arena+1,256,128,1,1);
    uint64_t off=77,h=88;
    CHECK(p && ag_pool_plan(p,1,2,&off)==AG_POOL_INVALID);
    OK(ag_pool_destroy(p));
    p=ag_pool_new(arena,256,512,4,2);
    CHECK(p && ag_pool_plan(p,0,64,&off)==AG_POOL_INVALID);
    CHECK(ag_pool_plan(p,1,0,&off)==AG_POOL_INVALID);
    CHECK(ag_pool_plan(p,20,7,&off)==AG_POOL_INVALID);
    CHECK(ag_pool_plan(p,MAX,1,&off)==AG_POOL_LIMIT);
    CHECK(ag_pool_alloc(p,257,1,1,&h)==AG_POOL_LIMIT && h==88 && off==77);
    uint64_t a[4];
    for (int i=0;i<4;i++) OK(ag_pool_alloc(p,60,64,i+1,&a[i]));
    CHECK(ag_pool_stat(p,AG_POOL_USED)==256 && ag_pool_frame(p,a[2])==3);
    CHECK(ag_pool_destroy(p)==AG_POOL_BUSY);
    OK(ag_pool_retire(p,a[0]));
    OK(ag_pool_retire(p,a[2]));
    CHECK(ag_pool_plan(p,127,64,&off)==AG_POOL_FRAGMENTED);
    CHECK(!ag_pool_stat(p,AG_POOL_STALLS));
    CHECK(ag_pool_alloc(p,127,64,5,&h)==AG_POOL_FRAGMENTED && h==88);
    OK(ag_pool_retire(p,a[1]));
    OK(ag_pool_alloc(p,127,64,5,&h));
    CHECK(h!=a[0] && ag_pool_offset(p,h)==0 && ag_pool_offset(p,a[0])==MAX);
    CHECK(ag_pool_size(p,h)==127 && !ag_pool_size(p,a[0]) && !ag_pool_map(p,a[0]));
    CHECK(ag_pool_retain(p,h^(UINT64_C(1)<<32))==AG_POOL_STALE);
    CHECK(ag_pool_release(p,h)==AG_POOL_INVALID && ag_pool_unmap(p,h)==AG_POOL_INVALID);
    CHECK(ag_pool_stage(p,h,arena,128)==AG_POOL_INVALID);
    CHECK(ag_pool_stage(p,h,NULL,1)==AG_POOL_INVALID);
    uint8_t data[]={1,2,3,4};
    OK(ag_pool_stage(p,h,data,4));
    OK(ag_pool_stage(p,h,arena+1,3));
    CHECK(!memcmp(arena,data+1,3) && ag_pool_stat(p,AG_POOL_COPIES)==2);
    CHECK(ag_pool_stat(p,AG_POOL_COPIED_BYTES)==7);
    CHECK(ag_pool_map(p,h)==arena && !ag_pool_map(p,h));
    CHECK(ag_pool_stage(p,h,arena,1)==AG_POOL_BUSY);
    CHECK(ag_pool_submit(p,h,0,1)==AG_POOL_BUSY);
    OK(ag_pool_retire(p,h));
    CHECK(ag_pool_stat(p,AG_POOL_DEFERRED_BYTES)==128 && ag_pool_stat(p,AG_POOL_MAPS)==1);
    CHECK(ag_pool_retire(p,h)==AG_POOL_STALE && ag_pool_retain(p,h)==AG_POOL_STALE);
    OK(ag_pool_unmap(p,h));
    CHECK(ag_pool_offset(p,h)==MAX && !ag_pool_stat(p,AG_POOL_MAPS));
    OK(ag_pool_alloc(p,128,64,6,&h));
    uint64_t batch[]={h,a[0]},t=0;
    CHECK(ag_pool_prepare(p,batch,2,0,5,&t)==AG_POOL_STALE && !t);
    batch[1]=h;
    CHECK(ag_pool_prepare(p,batch,2,0,5,&t)==AG_POOL_BUSY && !t);
    batch[1]=a[3];
    CHECK(ag_pool_prepare(p,batch,2,4,5,&t)==AG_POOL_INVALID);
    OK(ag_pool_prepare(p,batch,2,0,5,&t));
    CHECK(ag_pool_commit(p,t+1)==AG_POOL_STALE && !ag_pool_map(p,h));
    CHECK(ag_pool_retire(p,h)==AG_POOL_BUSY);
    OK(ag_pool_rollback(p,t));
    CHECK(ag_pool_complete(p,0,5)==AG_POOL_STALE);
    CHECK(ag_pool_rollback(p,t)==AG_POOL_STALE);
    CHECK(ag_pool_map(p,h));
    OK(ag_pool_unmap(p,h));
    OK(ag_pool_prepare(p,batch,2,0,5,&t));
    OK(ag_pool_commit(p,t));
    CHECK(!ag_pool_map(p,h) && ag_pool_commit(p,t)==AG_POOL_STALE);
    OK(ag_pool_prepare(p,batch,2,0,5,&t));
    CHECK(ag_pool_complete(p,0,5)==AG_POOL_BUSY);
    OK(ag_pool_rollback(p,t));
    OK(ag_pool_submit(p,h,0,8));
    OK(ag_pool_submit(p,h,1,17));
    CHECK(ag_pool_submit(p,h,0,6)==AG_POOL_STALE);
    OK(ag_pool_retain(p,h));
    OK(ag_pool_retain(p,h));
    OK(ag_pool_retire(p,h));
    OK(ag_pool_retire(p,a[3]));
    CHECK(ag_pool_waiting(p,0)==5 && ag_pool_waiting(p,1)==17);
    CHECK(ag_pool_complete(p,1,18)==AG_POOL_STALE);
    OK(ag_pool_complete(p,0,5));
    CHECK(ag_pool_waiting(p,0)==8 && ag_pool_offset(p,a[3])==MAX);
    OK(ag_pool_complete(p,0,8));
    OK(ag_pool_complete(p,0,5));
    OK(ag_pool_complete(p,1,17));
    OK(ag_pool_release(p,h));
    CHECK(!ag_pool_waiting(p,0) && ag_pool_stat(p,AG_POOL_DEFERRED)==1);
    OK(ag_pool_release(p,h));
    CHECK(ag_pool_release(p,h)==AG_POOL_STALE && !ag_pool_stat(p,AG_POOL_USED));
    CHECK(ag_pool_stat(p,AG_POOL_SUBMISSIONS)==3 && ag_pool_stat(p,AG_POOL_ROLLBACKS)==2);
    OK(ag_pool_destroy(p));
    p=ag_pool_new(arena,256,100,1,3);
    CHECK(p && ag_pool_plan(p,99,64,&off)==AG_POOL_LIMIT);
    OK(ag_pool_alloc(p,1,1,0,&h));
    CHECK(ag_pool_alloc(p,1,1,0,&off)==AG_POOL_AGAIN);
    OK(ag_pool_retire(p,h));
    OK(ag_pool_destroy(p));
}

static uint32_t seed=0x149404;
static uint32_t next(void) {seed=seed*1664525u+1013904223u;return seed>>8;}
enum { SPAN=7901, SLOTS=37, STEPS=8192 };
static uint8_t occupied[SPAN];
static uint64_t gap(unsigned from,unsigned bytes,unsigned align) {
    for (unsigned i=from;i+bytes<=SPAN;i++)
        if (i%align==0 && !memchr(occupied+i,1,bytes)) return i;
    return MAX;
}
static void oracle(void) {
    struct item {uint64_t h;unsigned off,n,charge;uint8_t tag;} a[SLOTS];
    unsigned live=0,cursor=0,used=0,peak=0,wraps=0,fragmented=0,stalls=0,allocs=0;
    void *p=ag_pool_new(arena,sizeof arena,SPAN,SLOTS,42);
    CHECK(p);
    for (unsigned i=1;i<=STEPS || live;i++) {
        if (live && (i>STEPS || next()%100<44)) {
            unsigned j=next()%live;
            struct item v=a[j];
            CHECK(ag_pool_offset(p,v.h)==v.off && ag_pool_size(p,v.h)==v.n);
            uint8_t *data=ag_pool_map(p,v.h);
            CHECK(data==arena+v.off);
            for (unsigned k=0;k<v.n;k++) CHECK(data[k]==v.tag);
            OK(ag_pool_unmap(p,v.h));
            OK(ag_pool_retire(p,v.h));
            CHECK(ag_pool_offset(p,v.h)==MAX);
            memset(occupied+v.off,0,v.charge);
            used-=v.charge;a[j]=a[--live];
        } else {
            unsigned n=next()%451+1,align=1u<<(next()%9),charge=(n+align-1)/align*align;
            uint64_t expect=gap(cursor,charge,align),off=MAX,h=0;
            if (expect==MAX) expect=gap(0,charge,align);
            int rc=(live==SLOTS || used+charge>SPAN)?AG_POOL_AGAIN:
                (expect==MAX?AG_POOL_FRAGMENTED:0);
            CHECK(ag_pool_plan(p,n,align,&off)==rc);
            CHECK(ag_pool_alloc(p,n,align,i,&h)==rc);
            if (rc) {
                CHECK(!h && off==MAX);
                stalls++;fragmented+=(rc==AG_POOL_FRAGMENTED);
            } else {
                CHECK(off==expect && ag_pool_offset(p,h)==expect && ag_pool_frame(p,h)==i);
                uint8_t *ptr=ag_pool_map(p,h);
                CHECK(ptr==arena+off);
                memset(ptr,(uint8_t)i,n);
                OK(ag_pool_unmap(p,h));
                a[live++]=(struct item){h,(unsigned)off,n,charge,(uint8_t)i};
                memset(occupied+off,1,charge);
                wraps+=off<cursor;cursor=(unsigned)off+charge;used+=charge;allocs++;
                if (used>peak) peak=used;
            }
        }
        CHECK(ag_pool_stat(p,AG_POOL_USED)==used && ag_pool_stat(p,AG_POOL_LIVE)==live);
        CHECK(ag_pool_stat(p,AG_POOL_PEAK)==peak && ag_pool_stat(p,AG_POOL_WRAPS)==wraps);
        CHECK(ag_pool_stat(p,AG_POOL_STALLS)==stalls && ag_pool_stat(p,AG_POOL_ALLOCATIONS)==allocs);
    }
    CHECK(fragmented && wraps && ag_pool_stat(p,AG_POOL_RECLAIMED)==allocs);
    OK(ag_pool_destroy(p));
    printf("{\"steps\":%d,\"allocations\":%u,\"fragmented\":%u,\"wraps\":%u}\n",
           STEPS,allocs,fragmented,wraps);
}

static void pace(void) {
    CHECK(!ag_pace_new(0,1) && !ag_pace_new(1,65));
    void *s=ag_pace_new(2,3);
    uint64_t e[6],t,u,v;
    CHECK(s && ag_pace_offer(s,0,1,0,0,1)==-1);
    CHECK(ag_pace_window(s,0,5,4,16,0)==-1 && ag_pace_window(s,1,0,0,1,0)==-1);
    OK(ag_pace_window(s,0,AG_PACE_BALANCED,4,16,0));
    OK(ag_pace_window(s,1,AG_PACE_THROUGHPUT,1,4,AG_PACE_PAUSED));
    CHECK(ag_pace_depth(s,0)==2 && !ag_pace_depth(s,1));
    OK(ag_pace_offer(s,1,1,0,0,1));
    OK(ag_pace_offer(s,0,1,0,0,0));
    CHECK(ag_pace_poll(s,0,e)==AG_PACE_IDLE && ag_pace_stat(s,AG_PACE_SKIPPED)==1);
    OK(ag_pace_offer(s,0,2,0,0,1));
    OK(ag_pace_offer(s,0,3,0,0,0));
    CHECK(ag_pace_offer(s,0,2,0,0,1)==-2 && ag_pace_offer(s,0,4,4,4,1)==-1);
    CHECK(ag_pace_poll(s,0,e)==AG_PACE_SUBMIT && e[1]==3 && e[0]==0);
    CHECK(ag_pace_stat(s,AG_PACE_REPLACED)==1 && ag_pace_destroy(s)==-3);
    OK(ag_pace_finish(s,e[4],8,0));
    CHECK(ag_pace_poll(s,7,e)==-1 && ag_pace_poll(s,MAX,e)==-1);
    OK(ag_pace_offer(s,0,4,8,0,1));
    CHECK(ag_pace_poll(s,8,e)==AG_PACE_WAIT && e[3]==10);
    OK(ag_pace_input(s,0,8));
    OK(ag_pace_input(s,0,7));
    OK(ag_pace_input(s,1,8));
    CHECK(ag_pace_poll(s,8,e)==AG_PACE_INPUT && e[0]==0 && e[5]==7);
    CHECK(ag_pace_poll(s,8,e)==AG_PACE_SUBMIT && e[5]==7);
    t=e[4];
    CHECK(ag_pace_poll(s,8,e)==AG_PACE_INPUT && e[0]==1);
    OK(ag_pace_window(s,1,AG_PACE_THROUGHPUT,1,4,0));
    CHECK(ag_pace_poll(s,8,e)==AG_PACE_SUBMIT && e[0]==1 && e[5]==8);
    u=e[4];
    OK(ag_pace_offer(s,1,2,9,0,1));
    CHECK(ag_pace_poll(s,9,e)==AG_PACE_SUBMIT);
    v=e[4];
    OK(ag_pace_offer(s,1,3,10,0,1));
    CHECK(ag_pace_poll(s,10,e)==AG_PACE_BLOCKED && e[3]==MAX);
    CHECK(ag_pace_finish(s,v,8,0)==-1 && ag_pace_stat(s,AG_PACE_INFLIGHT)==3);
    OK(ag_pace_finish(s,v,14,0));
    OK(ag_pace_finish(s,u,13,0));
    OK(ag_pace_finish(s,t,11,-1));
    CHECK(ag_pace_finish(s,t,20,0)==-2 && ag_pace_presented(s,1)==2);
    CHECK(ag_pace_stat(s,AG_PACE_SUPERSEDED)==1 && ag_pace_depth(s,0)==1);
    CHECK(ag_pace_presented(s,0)==3 && ag_pace_stat(s,AG_PACE_ERRORS)==1);
    CHECK(ag_pace_poll(s,14,e)==AG_PACE_SUBMIT && e[1]==3);
    OK(ag_pace_finish(s,e[4],15,0));
    OK(ag_pace_offer(s,0,5,15,18,1));
    CHECK(ag_pace_poll(s,15,e)==AG_PACE_SUBMIT && e[2]==18);
    OK(ag_pace_finish(s,e[4],19,0));
    CHECK(ag_pace_stat(s,AG_PACE_LATE)==1);
    for (unsigned i=0;i<3;i++) {
        CHECK(ag_pace_depth(s,0)==1);
        OK(ag_pace_offer(s,0,6+i,30+i*20,0,1));
        CHECK(ag_pace_poll(s,30+i*20,e)==AG_PACE_SUBMIT);
        OK(ag_pace_finish(s,e[4],31+i*20,0));
    }
    CHECK(ag_pace_depth(s,0)==2);
    OK(ag_pace_window(s,1,AG_PACE_THROUGHPUT,1,4,AG_PACE_PRESSURE));
    CHECK(ag_pace_depth(s,1)==1);
    OK(ag_pace_window(s,1,AG_PACE_THROUGHPUT,1,4,AG_PACE_GAME));
    CHECK(ag_pace_depth(s,1)==1);
    OK(ag_pace_window(s,1,AG_PACE_THROUGHPUT,1,4,0));
    CHECK(ag_pace_depth(s,1)==3);
    OK(ag_pace_destroy(s));

    s=ag_pace_new(2,2);
    OK(ag_pace_window(s,0,AG_PACE_LOW_LATENCY,4,4,0));
    OK(ag_pace_window(s,1,AG_PACE_LOW_LATENCY,4,4,0));
    OK(ag_pace_offer(s,0,1,0,7,1));
    OK(ag_pace_offer(s,1,1,0,3,1));
    CHECK(ag_pace_poll(s,1,e)==AG_PACE_SUBMIT && e[0]==1);
    OK(ag_pace_finish(s,e[4],2,0));
    OK(ag_pace_offer(s,1,2,2,4,1));
    CHECK(ag_pace_poll(s,2,e)==AG_PACE_DROP && e[1]==2);
    OK(ag_pace_offer(s,1,3,2,4,1));
    CHECK(ag_pace_poll(s,2,e)==AG_PACE_SUBMIT && e[0]==0);
    OK(ag_pace_finish(s,e[4],3,0));
    CHECK(ag_pace_poll(s,4,e)==AG_PACE_DROP && e[0]==1);
    CHECK(ag_pace_offer(s,0,2,3,4,1)==-2);
    OK(ag_pace_input(s,0,9));
    CHECK(ag_pace_poll(s,4,e)==AG_PACE_WAIT && e[3]==9);
    CHECK(ag_pace_poll(s,9,e)==AG_PACE_INPUT);
    CHECK(ag_pace_poll(s,9,e)==AG_PACE_IDLE);
    OK(ag_pace_destroy(s));
    for (unsigned mode=0;mode<5;mode++) {
        const uint64_t period[]={4,4,4,33333333,100000000};
        s=ag_pace_new(1,3);
        OK(ag_pace_window(s,0,mode,4,16,0));
        OK(ag_pace_offer(s,0,1,0,0,1));
        CHECK(ag_pace_poll(s,0,e)==AG_PACE_SUBMIT);
        OK(ag_pace_finish(s,e[4],1,0));
        OK(ag_pace_offer(s,0,2,1,0,1));
        CHECK(ag_pace_poll(s,1,e)==AG_PACE_WAIT && e[3]==period[mode]);
        OK(ag_pace_window(s,0,mode,4,16,AG_PACE_HOT|AG_PACE_GAME));
        CHECK(ag_pace_poll(s,1,e)==AG_PACE_WAIT && e[3]==(mode==4?100000000:33333333));
        OK(ag_pace_destroy(s));
    }
}
static void stage_and_time_bounds(void) {
    void *p=ag_pool_new(arena,64,64,3,99);
    uint64_t a,b,t,e[6];
    CHECK(p);
    OK(ag_pool_alloc(p,12,16,1,&a));
    OK(ag_pool_alloc(p,16,16,1,&b));
    uint8_t *source=arena+ag_pool_offset(p,a),*target=arena+ag_pool_offset(p,b);
    *source=42;*target=17;
    CHECK(ag_pool_stage(p,b,source+11,2)==AG_POOL_INVALID);
    CHECK(ag_pool_stage(p,b,source+12,1)==AG_POOL_INVALID);
    OK(ag_pool_prepare(p,&a,1,1,7,&t));
    CHECK(ag_pool_stage(p,b,source,1)==AG_POOL_BUSY);
    OK(ag_pool_commit(p,t));
    OK(ag_pool_submit(p,a,2,5));
    OK(ag_pool_complete(p,1,7));
    CHECK(ag_pool_stage(p,b,source,1)==AG_POOL_BUSY);
    CHECK(*target==17 && !ag_pool_stat(p,AG_POOL_COPIES));
    OK(ag_pool_complete(p,2,5));
    OK(ag_pool_stage(p,b,source,1));
    CHECK(*target==42 && ag_pool_stat(p,AG_POOL_COPIES)==1);
    OK(ag_pool_retire(p,a));
    CHECK(ag_pool_stage(p,b,source,1)==AG_POOL_INVALID);
    OK(ag_pool_retire(p,b));
    OK(ag_pool_destroy(p));

    void *s=ag_pace_new(1,1);
    OK(ag_pace_window(s,0,AG_PACE_LOW_LATENCY,10,10,0));
    CHECK(ag_pace_offer(s,0,1,0,MAX,1)==-1);
    OK(ag_pace_offer(s,0,1,MAX-11,0,1));
    CHECK(ag_pace_poll(s,MAX-11,e)==AG_PACE_SUBMIT);
    OK(ag_pace_finish(s,e[4],MAX-11,0));
    OK(ag_pace_offer(s,0,2,MAX-10,0,1));
    CHECK(ag_pace_poll(s,MAX-10,e)==AG_PACE_WAIT && e[3]==MAX-1);
    CHECK(ag_pace_poll(s,MAX-1,e)==AG_PACE_SUBMIT);
    OK(ag_pace_finish(s,e[4],MAX-1,0));
    OK(ag_pace_offer(s,0,3,MAX-1,0,1));
    CHECK(ag_pace_poll(s,MAX-1,e)==AG_PACE_DROP && !e[4]);
    CHECK(ag_pace_poll(s,MAX-1,e)==AG_PACE_IDLE);
    OK(ag_pace_destroy(s));
}
int main(void) {lifetimes();pace();stage_and_time_bounds();oracle();return 0;}
