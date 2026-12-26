/* Alternating old and new admission on identical immutable wire images.
 * Timing includes a copy to the destination, but no I/O or presentation. */
#define _POSIX_C_SOURCE 200809L
#include "acommit.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { BATCH=512, ROUNDS=501 };
typedef struct { uint8_t bytes[ASC_MAX_BYTES]; uint32_t size; } Payload;
static Payload payloads[4];
static ASCCommit target;

static uint64_t now(void) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_MONOTONIC,&t));
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static int cmp(const void *a,const void *b) {
    double x=*(const double*)a,y=*(const double*)b;
    return (x>y)-(x<y);
}
static double measure(int prepared) {
    ASCCommit decoded;
    uint64_t start=now();
    for (unsigned i=0;i<BATCH;i++) {
        ASCChannel ch={123,0};
        for (unsigned j=0;j<4;j++) {
            const Payload *p=&payloads[j];
            if (prepared) {
                ASCReceipt r;
                assert(!asc_prepare(&ch,p->bytes,p->size,&target,&r));
                assert(target.surface_id==7 && target.generation==9);
                assert(!asc_finish(&ch,&r));
            } else {
                assert(!asc_decode(p->bytes,p->size,&decoded));
                assert(!asc_check(&ch,&decoded));
                assert(decoded.surface_id==7 && decoded.generation==9);
                memcpy(&target,&decoded,p->size);
                assert(!asc_accept(&ch,&decoded));
            }
            __asm__ volatile("" : : "r"(&target) : "memory");
        }
        assert(ch.last==11);
    }
    return (double)(now()-start)/(4*BATCH);
}
int main(void) {
    const uint64_t ids[]={1,9,10,11};
    for (unsigned j=0;j<4;++j) {
        ASCCommit v={.session=123,.serial=ids[j],.surface_id=7,.generation=9};
        if (j!=3) {
            v.buffer_id=19;v.buffer_generation=2;v.logical_width=641;v.logical_height=479;
            v.pixel_width=802;v.pixel_height=599;v.scale_120=150;
        }
        if (!j) v.flags=ASC_FULL;
        if (j==1) {v.damage_count=1;v.damage[0]=(ASCDamage){801,598,1,1};}
        if (j==2) {
            v.transform=5;v.damage_count=64;
            for (int i=0;i<64;i++) v.damage[i]=(ASCDamage){i*12,0,12,599};
        }
        if (j==3) v.flags=ASC_DETACH;
        assert(!asc_encode(&v,payloads[j].bytes,ASC_MAX_BYTES,&payloads[j].size));
    }
    double data[2][ROUNDS];
    for (int i=-8;i<ROUNDS;i++) {
        int first=(i&1)^((i&2)>>1);
        double x=measure(first),y=measure(1-first);
        if (i>=0) {data[first][i]=x;data[1-first][i]=y;}
    }
    for (int j=0;j<2;j++) {
        qsort(data[j],ROUNDS,sizeof(double),cmp);
        printf("{\"mode\":\"%s\",\"samples\":%d,\"commits_per_sample\":%d,"
               "\"ns_per_commit_p50\":%.3f,\"p95\":%.3f,\"p99\":%.3f}\n",
               j?"prepare_finish":"decode_check_accept",ROUNDS,4*BATCH,data[j][250],data[j][475],data[j][495]);
    }
    return 0;
}
