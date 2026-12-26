/* Resident device and driver. A cacheline-aligned ring and deliberately
 * unaligned 8-byte events. Validate contents and completion on every round. */
#ifndef __APPLE__
#define _POSIX_C_SOURCE 200809L
#endif
#include "queue_fixture.h"
#include <time.h>
#include <inttypes.h>
#include <stdlib.h>

static uint64_t now(void) {
    struct timespec ts;
#ifdef __APPLE__
    OK(clock_gettime(CLOCK_UPTIME_RAW,&ts));
#else
    OK(clock_gettime(CLOCK_MONOTONIC,&ts));
#endif
    return (uint64_t)ts.tv_sec*1000000000+ts.tv_nsec;
}
static void trial(unsigned round,unsigned variant,unsigned count) {
    const int packed=variant&1, fast=variant&2;
    const unsigned sizes[]={1,8,32},n=sizes[variant>>2];
    Fixture f;
    start(&f,32,packed?AQ_PACKED:AQ_SPLIT,AQ_EVENT_IDX,0);
    for (unsigned j=0;j<32;j++) {
        wire(f.ram+16*j,f.c.payload+8*j+1,8,packed?100+j:AQ_WRITE,0);
        if (!packed) put16(f.driver+4+2*j,j);
    }
    uint8_t data[8*32+1]={0};
    memset(data,0xa5,sizeof data);
    uint64_t start_ns=now();
    for (unsigned seq=0;seq<count;seq+=n) {
        unsigned off=seq%32, last=off+n-1, phase=seq&32?AQ_USED:AQ_AVAIL;
        for (unsigned i=0;i<n;i++) put32(data+5+8*i,seq+i);
        if (packed) {
            put32(f.driver,(AQ_DESC<<16)|(seq&32?0:32768)|last);
            for (unsigned j=off;j<=last;j++) put16(f.ram+16*j+14,phase|AQ_WRITE);
        } else {
            put16(f.driver+4+64,seq+n-1);
            put16(f.driver+2,seq+n);
        }
        uint32_t irq=0,written=0;
        if (fast) {
            OK(aq_write_u64(f.q,OWNER,data+1,n,&written,&irq));
        } else {
            AQRequest req[32];
            AQDone done[32];
            OK(aq_take(f.q,OWNER,req,n,&written));
            for (unsigned i=0;i<written;i++) {
                assert(!req[i].readable && req[i].writable==8);
                OK(aq_write(f.q,OWNER,req[i].ticket,0,data+1+i*8,8));
                done[i]=(AQDone){req[i].ticket,8,0};
            }
            OK(aq_complete(f.q,OWNER,done,written,&irq));
        }
        assert(written==n && irq==1 && !memcmp(f.payload+1+8*off,data+1,8*n));
        if (!packed) assert(get16(f.device+2)==(uint16_t)(seq+n));
        for (unsigned j=off;j<=last;j++) {
            if (packed) {
                assert(get16(f.ram+16*j+12)==100+j && get32(f.ram+16*j+8)==8);
                assert(get16(f.ram+16*j+14)==((seq&32?0:AQ_AVAIL|AQ_USED)|AQ_WRITE));
            } else assert(get32(f.device+4+j*8)==j && get32(f.device+8+j*8)==8);
        }
    }
    uint64_t elapsed=now()-start_ns;
    AQStats s;
    OK(aq_stats(f.q,OWNER,&s));
    assert(s.taken==count && s.completed==count && s.interrupts==count/n && !s.active);
    OK(aq_close(f.q,OWNER));
    if (round) printf("%u,%s,%s,%u,%u,%" PRIu64 "\n",round-1,fast?"write":"generic",
                      packed?"packed":"split",n,count,elapsed);
}
int main(int argc,char **argv) {
    assert(argc==3);
    unsigned trials=atoi(argv[1]),count=atoi(argv[2]);
    assert(count>=32 && count%32==0);
    for (unsigned r=0;r<=trials;r++)
        for (unsigned i=0;i<12;i++) trial(r,(i+5*r)%12,count);
}
