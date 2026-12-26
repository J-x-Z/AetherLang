/* A resident split input ring. Only submission, service and IRQ decision
 * are timed. Check the entire output ring and all payloads after each loop. */
#ifndef __APPLE__
#define _POSIX_C_SOURCE 200809L
#endif
#include "queue_fixture.h"
#include <inttypes.h>
#include <stdlib.h>
#include <time.h>

enum { VARIANTS=48, MAX_BATCH=64 };
static uint64_t now(void) {
    struct timespec ts;
#ifdef __APPLE__
    OK(clock_gettime(CLOCK_UPTIME_RAW,&ts));
#else
    OK(clock_gettime(CLOCK_MONOTONIC,&ts));
#endif
    return (uint64_t)ts.tv_sec*1000000000+ts.tv_nsec;
}

/* The C control knows the fixed layout and valid, distinct IDs of this
 * fixture. It does not support arbitrary input, owner checks or recovery. */
__attribute__((noinline))
static void direct(Fixture *f,const uint8_t *data,unsigned at,unsigned n) {
    unsigned ring=f->c.size;
    assert(__atomic_load_n((uint16_t *)(f->driver+2),__ATOMIC_ACQUIRE)==(uint16_t)(at+n));
    for (unsigned i=0;i<n;i++) {
        unsigned slot=(at+i)&(ring-1);
        uint16_t id=get16(f->driver+4+slot*2);
        assert(id<ring);
        uint8_t *d=f->ram+16*id;
        uint64_t gpa;
        memcpy(&gpa,d,8);
        assert(get32(d+8)==8 && get16(d+12)==AQ_WRITE && gpa>=f->c.payload &&
               gpa-f->c.payload<=f->c.payload_bytes-8);
        memcpy(f->payload+(gpa-f->c.payload),data+i*8,8);
        put32(f->device+4+slot*8,id);
        put32(f->device+8+slot*8,8);
    }
    __atomic_store_n((uint16_t *)(f->device+2),at+n,__ATOMIC_RELEASE);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    assert(__atomic_load_n((uint16_t *)(f->driver+4+ring*2),__ATOMIC_ACQUIRE)==(uint16_t)(at+n-1));
}

static void sample(unsigned round,unsigned variant,unsigned batches) {
    unsigned mode=variant%3, shuffled=(variant/3)%2;
    const unsigned sizes[]={1,8,32,64};
    unsigned n=sizes[(variant/6)%4], ring=variant<24?64:128;
    Fixture f;
    start(&f,ring,AQ_SPLIT,AQ_EVENT_IDX,0);
    uint8_t data[1+MAX_BATCH*8];
    memset(data,0x35,sizeof data);
    for (unsigned i=0;i<n;i++) put32(data+5+i*8,i+round);
    for (unsigned i=0;i<ring;i++) {
        unsigned id=shuffled?(i*17+5)&(ring-1):i;
        wire(f.ram+16*id,f.c.payload+1+8*id,8,AQ_WRITE,0);
        put16(f.driver+4+2*i,id);
    }
    uint64_t begin=now();
    for (unsigned b=0;b<batches;b++) {
        unsigned at=b*n;
        put32(data+1,b);
        put16(f.driver+4+2*ring,at+n-1);
        __atomic_store_n((uint16_t *)(f.driver+2),at+n,__ATOMIC_RELEASE);
        if (mode==2) {
            direct(&f,data+1,at,n);
        } else {
            uint32_t count,irq;
            if (mode==0) {
                AQRequest req[MAX_BATCH];
                AQDone done[MAX_BATCH];
                OK(aq_take(f.q,OWNER,req,n,&count));
                for (unsigned j=0;j<count;j++) {
                    OK(aq_write(f.q,OWNER,req[j].ticket,0,data+1+j*8,8));
                    done[j]=(AQDone){req[j].ticket,8,0};
                }
                OK(aq_complete(f.q,OWNER,done,count,&irq));
            } else OK(aq_write_u64(f.q,OWNER,data+1,n,&count,&irq));
            assert(count==n && irq==1);
        }
    }
    uint64_t elapsed=now()-begin;
    assert(get16(f.device+2)==(uint16_t)(batches*n));
    for (unsigned i=0;i<ring;i++) {
        unsigned id=shuffled?(i*17+5)&(ring-1):i;
        assert(get32(f.device+4+i*8)==id && get32(f.device+8+i*8)==8);
        put32(data+1,batches-ring/n+i/n);
        assert(!memcmp(f.payload+1+id*8,data+1+(i%n)*8,8));
    }
    if (mode!=2) {
        AQStats stats;
        OK(aq_stats(f.q,OWNER,&stats));
        assert(stats.interrupts==batches && stats.completed==batches*n && stats.taken==batches*n);
    }
    OK(aq_close(f.q,OWNER));
    if (round) printf("%u,%s,%s,%u,%u,%u,%" PRIu64 "\n",round-1,
        mode==0?"generic":mode==1?"write":"c-fixed",shuffled?"shuffled":"linear",ring,n,batches,elapsed);
}
int main(int argc,char **argv) {
    assert(argc==3);
    unsigned rounds=atoi(argv[1]),batches=atoi(argv[2]);
    assert(rounds && rounds<=1000 && batches>=128 && batches<=1000000 && batches%128==0);
    for (unsigned r=0;r<=rounds;r++) for (unsigned i=0;i<VARIANTS;i++)
        sample(r,(i+5*r)%VARIANTS,batches);
}
