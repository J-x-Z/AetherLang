#define _POSIX_C_SOURCE 200809L
#define _DARWIN_C_SOURCE 1
#include "vector_ref.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static uint64_t now(void) {
    struct timespec t;
#ifdef CLOCK_MONOTONIC_RAW
    assert(clock_gettime(CLOCK_MONOTONIC_RAW,&t)==0);
#else
    assert(clock_gettime(CLOCK_MONOTONIC,&t)==0);
#endif
    return (uint64_t)t.tv_sec*1000000000u+(uint64_t)t.tv_nsec;
}

static uint64_t checksum(const uint8_t *p, size_t bytes) {
    uint64_t x=0;
    for (size_t i=0;i<bytes;i++) x=x*31u+p[i];
    return x;
}

static void measure(uint32_t k, size_t n, unsigned offset) {
    const size_t left=n*input_unit[k], right=n*output_unit[k];
    uint8_t *in=malloc(left+offset), *out=malloc(right+offset), *expect=malloc(right);
    assert(in && out && expect);
    ASVSpan s={in+offset,left,21,11,0,AS_READ|ASV_CPU_READY,1};
    ASVSpan d={out+offset,right,22,13,0,AS_WRITE|ASV_CPU_READY,1};
    ASVJob j=job_for(k,n);
    ASVReport r;
    const char *names[]={"generic","auto","c_direct"};
    const size_t repeats=(1048576+n-1)/n;
    fill_input(s.data,left);
    reference(s.data,expect,&j);
    uint64_t check=checksum(expect,right);
    /* Use a volatile function pointer so the compiler cannot specialize the
       direct C operation on benchmark constants, or discard repeated stores. */
    void (*volatile run_c)(const uint8_t *,uint8_t *,const ASVJob *)=reference;
    for (int trial=-1;trial<9;trial++) {
        for (int slot=0;slot<3;slot++) {
            int mode=(trial+3+slot+k)%3;
            j.path=mode==0 ? ASV_GENERIC : ASV_AUTO;
            memset(d.data,0x5a,right);
            uint64_t t=now();
            if (mode==2) {
                for (size_t i=0;i<repeats;i++) run_c(s.data,d.data,&j);
            } else {
                for (size_t i=0;i<repeats;i++) assert(asys_vector_run(&s,&d,&j,&r)==0);
            }
            uint64_t delta=now()-t;
            assert(!memcmp(d.data,expect,right) && checksum(d.data,right)==check);
            if (trial>=0) printf("%u,%zu,%u,%d,%s,%u,%zu,%" PRIu64 ",%" PRIu64 "\n",
                k,n,offset,trial,names[mode],mode==2?0:r.path,repeats,delta,check);
        }
    }
    free(expect); free(out); free(in);
}

int main(void) {
    for (uint32_t k=1;k<=ASV_HEADER;k++) {
        measure(k,3,0);
        measure(k,31,1);
        measure(k,1024,0);
        measure(k,16383,1);
    }
}
