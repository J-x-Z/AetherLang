/* Portable two-window event loop with a reproducible nanosecond clock.
 * Synthetic service events allow exact policy comparisons across backends.
 * For real Metal completion callbacks, see rotation.c. */
#include "gfx_pool.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#define CHECK(e) do {if (!(e)) {fprintf(stderr,"pace:%d: %s\n",__LINE__,#e);exit(1);}} while (0)
#define MS UINT64_C(1000000)
enum { TICKS=4096, LIMIT=4 };
struct flight {uint64_t id,done;int error;};

int main(int argc,char **argv) {
    if (argc>3) {fprintf(stderr,"usage: pool_pacing [POLICY(0..4) [NEW_TRACE.csv]]\n");return 2;}
    unsigned policy=argc>1?(unsigned)strtoul(argv[1],NULL,10):AG_PACE_LOW_LATENCY;
    CHECK(policy<=AG_PACE_BACKGROUND);
    FILE *trace=argc>2?fopen(argv[2],"wx"):NULL;
    CHECK(argc<=2 || trace);
    if (trace) fprintf(trace,"ticket,window,frame,offer_ns,input_ns,start_ns,done_ns,deadline_ns,error\n");
    void *s=ag_pace_new(2,LIMIT);
    CHECK(s);
    struct flight flights[LIMIT]={0};
    uint64_t offered[2]={0},frame[2]={0},submitted[2]={0},now=0;
    unsigned active=0,inputs=0,skips=0;
    for (unsigned tick=0;tick<TICKS+512;tick++) {
        now=(tick+1)*MS;
        /* Finish independently of render cadence, even during a pause. */
        for (unsigned i=0;i<LIMIT;i++) {
            struct flight *f=&flights[i];
            if (f->id && f->done<=now) {
                CHECK(!ag_pace_finish(s,f->id,f->done,f->error));
                f->id=0;active--;
            }
        }
        for (unsigned w=0;w<2;w++) {
            unsigned flags=(tick>=500 && tick<650)?AG_PACE_PRESSURE:0;
            if (w==1 && tick>=1000 && tick<1200) flags|=AG_PACE_PAUSED;
            if (w==0 && tick>=2000 && tick<2200) flags|=AG_PACE_HOT;
            if (w==0 && tick>=3000 && tick<3200) flags|=AG_PACE_GAME;
            CHECK(!ag_pace_window(s,w,policy,w?8333333:4166667,16666667,flags));
            if (tick<TICKS && tick%(w?4:2)==0) {
                frame[w]++;
                offered[w]=now;
                uint64_t deadline=(frame[w]%29==0)?now+2*MS:0;
                CHECK(!ag_pace_offer(s,w,frame[w],now,deadline,frame[w]%17!=0));
            }
        }
        if (tick<TICKS && tick%7==0) {
            /* Input processing is independent of render backpressure. */
            CHECK(!ag_pace_input(s,(tick/7)%2,now-250000));
            inputs++;
        }
        for (unsigned tries=0;;tries++) {
            uint64_t e[6];
            CHECK(tries<10);
            int action=ag_pace_poll(s,now,e);
            CHECK(action>=0);
            if (action==AG_PACE_INPUT) {CHECK(e[5]==now-250000);continue;}
            if (action==AG_PACE_DROP) {skips++;continue;}
            if (action!=AG_PACE_SUBMIT) {
                CHECK(action==AG_PACE_BLOCKED || action==AG_PACE_IDLE ||
                      (action==AG_PACE_WAIT && e[3]>now));
                break;
            }
            unsigned w=(unsigned)e[0],i=0;
            CHECK(w<2 && frame[w]==e[1] && ag_pace_depth(s,w)>0);
            CHECK(!e[2] || now<e[2]);
            while (i<LIMIT && flights[i].id) i++;
            CHECK(i<LIMIT);
            uint64_t done=now+(5+(e[1]+w)%8)*MS;
            int error=e[4]%127==0;
            flights[i]=(struct flight){e[4],done,error};
            active++;submitted[w]++;
            if (trace) fprintf(trace,"%" PRIu64 ",%u,%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64
                               ",%" PRIu64 ",%" PRIu64 ",%d\n",e[4],w,e[1],offered[w],e[5],now,done,e[2],error);
        }
        CHECK(active==ag_pace_stat(s,AG_PACE_INFLIGHT));
        if (tick>=TICKS && !active) {
            uint64_t e[6];
            int state=ag_pace_poll(s,now,e);
            if (state==AG_PACE_IDLE) break;
            CHECK(state==AG_PACE_WAIT);
        }
    }
    if (trace) CHECK(!fclose(trace));
    CHECK(!active && inputs==ag_pace_stat(s,AG_PACE_INPUTS));
    CHECK(skips==ag_pace_stat(s,AG_PACE_EXPIRED) && submitted[0] && submitted[1]);
    CHECK(ag_pace_stat(s,AG_PACE_COMPLETIONS)==submitted[0]+submitted[1]);
    printf("{\"policy\":%u,\"model_ns\":%" PRIu64 ",\"submissions\":[%" PRIu64 ",%" PRIu64
           "],\"stats\":[",policy,now,submitted[0],submitted[1]);
    for (unsigned i=0;i<=AG_PACE_EXPIRED;i++)
        printf("%s%" PRIu64,i?",":"",ag_pace_stat(s,i));
    puts("]}");
    CHECK(!ag_pace_destroy(s));
    return 0;
}
