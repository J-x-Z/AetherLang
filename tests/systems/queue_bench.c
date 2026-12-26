/* Resident single-thread driver + device. The C control specializes exactly
 * one readable 8-byte descriptor. The library retains full chain validation,
 * snapshot storage and ticket semantics. Compare batch sizes within each. */
#ifndef __APPLE__
#define _POSIX_C_SOURCE 200809L
#endif
#include "queue_fixture.h"
#include <inttypes.h>
#include <stdlib.h>
#include <time.h>

enum { SLOTS=128, MAX_BATCH=32 };
static uint64_t now(void) {
    struct timespec t;
#ifdef __APPLE__
    OK(clock_gettime(CLOCK_UPTIME_RAW,&t));
#else
    OK(clock_gettime(CLOCK_MONOTONIC,&t));
#endif
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static unsigned phase(unsigned at) {return at & SLOTS ? 0 : 32768;}
static void submit(Fixture *f,unsigned at,unsigned n,int packed) {
    if (!packed) {
        put16(f->driver+4+2*SLOTS,at+n-1);
        __atomic_store_n((uint16_t *)(f->driver+2),at+n,__ATOMIC_RELEASE);
        return;
    }
    unsigned off=at%SLOTS;
    put32(f->driver,(AQ_DESC<<16)|phase(at)|(off+n-1));
    unsigned flag=phase(at) ? AQ_AVAIL : AQ_USED;
    for (unsigned j=n;j>0;--j) {
        uint8_t *d=f->ram+16*(off+j-1);
        put32(d+8,8);
        __atomic_store_n((uint16_t *)(d+14),flag,__ATOMIC_RELEASE);
    }
}
static uint64_t read_value(Fixture *f,const uint8_t *entry) {
    uint64_t addr,v;
    memcpy(&addr,entry,8);
    assert(get32(entry+8)==8 && addr>=f->c.payload && addr-f->c.payload<=f->c.payload_bytes-8);
    memcpy(&v,f->payload+(addr-f->c.payload),8);
    return v;
}
static uint64_t direct(Fixture *f,unsigned at,unsigned n,int packed) {
    uint64_t sum=0;
    unsigned off=at%SLOTS;
    if (packed) {
        unsigned flag=phase(at) ? AQ_AVAIL : AQ_USED;
        for (unsigned j=off;j<off+n;j++) {
            uint8_t *d=f->ram+16*j;
            assert(__atomic_load_n((uint16_t *)(d+14),__ATOMIC_ACQUIRE)==flag);
            sum+=read_value(f,d);
            put32(d+8,0);
            __atomic_store_n((uint16_t *)(d+14),phase(at)?AQ_AVAIL|AQ_USED:0,__ATOMIC_RELEASE);
        }
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
        assert(__atomic_load_n((uint32_t *)f->driver,__ATOMIC_ACQUIRE)==((AQ_DESC<<16)|phase(at)|(off+n-1)));
    } else {
        assert(__atomic_load_n((uint16_t *)(f->driver+2),__ATOMIC_ACQUIRE)==(uint16_t)(at+n));
        for (unsigned j=off;j<off+n;j++) {
            uint16_t id=get16(f->driver+4+2*j);
            assert(id<SLOTS && get16(f->ram+16*id+12)==0);
            sum+=read_value(f,f->ram+16*id);
            put32(f->device+4+j*8,id);put32(f->device+8+j*8,0);
        }
        __atomic_store_n((uint16_t *)(f->device+2),at+n,__ATOMIC_RELEASE);
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
        assert(__atomic_load_n((uint16_t *)(f->driver+4+2*SLOTS),__ATOMIC_ACQUIRE)==(uint16_t)(at+n-1));
    }
    return sum;
}
static uint64_t process(AQQueue *q,unsigned n) {
    AQRequest r[MAX_BATCH];
    AQDone d[MAX_BATCH];
    uint32_t count,irq;
    OK(aq_take(q,OWNER,r,n,&count));
    assert(count==n);
    uint64_t sum=0;
    for (unsigned i=0;i<n;i++) {
        uint64_t v;
        OK(aq_read(q,OWNER,r[i].ticket,0,&v,8));
        sum+=v;
        d[i]=(AQDone){r[i].ticket,0,0};
    }
    OK(aq_complete(q,OWNER,d,n,&irq));
    assert(irq);
    return sum;
}
static uint64_t fixed(AQQueue *q,unsigned n) {
    uint64_t words[MAX_BATCH],sum=0;
    uint32_t count,irq;
    OK(aq_pull_u64(q,OWNER,words,n,&count,&irq));
    assert(irq && count==n);
    for (unsigned i=0;i<n;i++) sum+=words[i];
    return sum;
}
static void sample(unsigned iteration,unsigned variant,unsigned requests) {
    Fixture f;
    int packed=(variant&1)!=0;
    int engine=(variant/2)%3;
    unsigned batch=variant>=6 ? MAX_BATCH : 1;
    start(&f,SLOTS,packed?AQ_PACKED:AQ_SPLIT,AQ_EVENT_IDX,0);
    uint64_t expected=0;
    for (unsigned j=0;j<SLOTS;j++) {
        uint64_t v=UINT64_C(0xabcd9876)+j*7;
        expected+=v;
        memcpy(f.payload+8*j,&v,8);
        wire(f.ram+16*j,f.c.payload+8*j,8,packed?j:0,0);
        if (!packed) put16(f.driver+4+2*j,j);
    }
    uint64_t sum=0;
    uint64_t start_ns=now();
    for (unsigned at=0;at<requests;at+=batch) {
        submit(&f,at,batch,packed);
        sum+=engine==2 ? direct(&f,at,batch,packed) :
             engine==1 ? fixed(f.q,batch) : process(f.q,batch);
    }
    uint64_t elapsed=now()-start_ns;
    assert(sum==expected*(requests/SLOTS));
    if (engine!=2) {
        AQStats stats;
        OK(aq_stats(f.q,OWNER,&stats));
        assert(stats.completed==requests && stats.interrupts==requests/batch && !stats.active);
    }
    for (unsigned j=0;j<SLOTS;j++) {
        if (packed) {
            assert(get16(f.ram+16*j+12)==j && !get32(f.ram+16*j+8));
            assert(get16(f.ram+16*j+14)==(phase(requests-1)?AQ_AVAIL|AQ_USED:0));
        } else assert(get32(f.device+4+8*j)==j && !get32(f.device+8+8*j));
    }
    OK(aq_close(f.q,OWNER));
    if (iteration) printf("%u,%s,%s,%u,%u,%" PRIu64 ",%" PRIu64 "\n",
        iteration-1,engine==2?"c-direct":engine==1?"aether-fixed":"aether",packed?"packed":"split",batch,requests,elapsed,sum);
}
int main(int argc,char **argv) {
    unsigned trials=argc>1 ? (unsigned)atoi(argv[1]) : 31;
    unsigned requests=argc>2 ? (unsigned)atoi(argv[2]) : 131072;
    assert(trials>=1 && trials<=200 && requests>0 && requests<=1048576 && requests%SLOTS==0);
    for (unsigned i=0;i<=trials;i++)
        for (unsigned j=0;j<12;j++) sample(i,(i+j)%12,requests);
    return 0;
}
