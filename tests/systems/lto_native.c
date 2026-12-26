// Native C oracle + timing. This file is compiled WITHOUT LTO. Each measured
// call retains the ABI boundary, so the driver cannot hoist or elide work.
#define _POSIX_C_SOURCE 200809L
#include <QueueKit.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr,"native check failed at %d\n",__LINE__); exit(1); } } while (0)
enum { N = 8191 };
static uint64_t nanos(void) {
    struct timespec t;
    CHECK(!clock_gettime(CLOCK_MONOTONIC, &t));
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
static uint32_t bits(float v) {
    uint32_t u;
    memcpy(&u, &v, 4);
    return u;
}
static void report(const char *name, unsigned trial, unsigned n, unsigned iterations,
                   uint64_t begin, uint64_t end, uint32_t check) {
    CHECK(end > begin);
    printf("%s,%u,%u,%u,%llu,%u\n",name,trial,n,iterations,(unsigned long long)(end-begin),check);
}
static void verify(void) {
    uint32_t q[N+1], changed = 0;
    float x[N+1], y[N+1], z[N+1], orig[N+1];
    float k = 0x1.000002p0f;
    CHECK(aq_version() == 1);
    for (unsigned i = 0; i <= N; ++i) {
        q[i] = 0x9e3779b9u * i;
        x[i] = i % 2 ? k : (float)((int)i-4000) * 0x1.a126p-13f;
        orig[i] = y[i] = z[i] = i % 2 ? -0x1.000004p0f : (float)i * -0x1.bep-8f;
        CHECK(aq_step(q[i], 5) == __builtin_bswap32(q[i]));
        CHECK(aq_step(q[i], 23) == (q[i]^23u));
    }
    aq_fused(x, y, k, N);
    aq_separate(x, z, k, N);
    for (unsigned i = 0; i < N; ++i) {
        volatile float product = x[i]*k;
        CHECK(bits(y[i]) == bits(fmaf(x[i], k, orig[i])));
        CHECK(bits(z[i]) == bits(product + orig[i]));
        changed += bits(y[i]) != bits(z[i]);
    }
    CHECK(changed > 0 && bits(y[N]) == bits(orig[N]) && bits(z[N]) == bits(orig[N]));
    printf("rounding,0,%d,1,0,%u\n", N, changed);
    aq_convert(q, y, N);
    for (unsigned i=0; i<N; ++i) CHECK(bits(y[i]) == bits((float)q[i]));
    CHECK(bits(y[N]) == bits(orig[N]));
    for (unsigned n=0; n<75; ++n) {
        uint32_t out[76];
        memcpy(out,q,sizeof(out));
        aq_transform(out,n,31);
        for (unsigned i=0; i<76; ++i)
            CHECK(out[i] == (i<n ? __builtin_bswap32(q[i]^31) + i*33 : q[i]));
    }
    uint32_t counter = UINT32_MAX - 1;
    CHECK(aq_reserve(&counter, 3) == UINT32_MAX - 1 && counter == 1);
    CHECK(aq_fill(y, 170, sizeof(y)) == y);
    CHECK(aq_copy(y, q, sizeof(q)-3) == y);
    CHECK(!memcmp(y, q, sizeof(q)-3));
    for (size_t i=sizeof(q)-3; i<sizeof(q); ++i) CHECK(((unsigned char *)y)[i] == 170);
}
static void arithmetic(unsigned trials, unsigned times) {
    float x[N], y[N];
    for (unsigned i=0; i<N; ++i) x[i] = (float)(i+1)*0x1.13p-13f;
    for (unsigned test=0; test<=trials; ++test) {
        for (unsigned j=0; j<2; ++j) {
            int fma = (j+test)&1;
            void (*fn)(const float *,float *,float,uint32_t) = fma ? aq_fused : aq_separate;
            memset(y, 0, sizeof(y));
            uint64_t t0 = nanos();
            for (unsigned r=0; r<times; ++r) fn(x, y, 0x1.000002p0f, N);
            uint64_t t1 = nanos();
            uint32_t hash=0;
            for (unsigned i=0; i<N; ++i) hash = hash*31 + bits(y[i]);
            if (test) report(fma ? "fused" : "separate", test, N, times, t0, t1, hash);
        }
    }
}
static void prefetch(unsigned n, unsigned trials, unsigned repeats) {
    uint32_t *q = malloc((size_t)n*sizeof(*q));
    CHECK(q != NULL);
    uint32_t expected=0;
    for (unsigned i=0; i<n; ++i) {
        q[i] = i*2654435761u;
        if ((i&15)==0) expected+=q[i];
    }
    const unsigned distances[] = {0,32,128,512};
    for (unsigned test=0; test<=trials; ++test) {
        for (unsigned j=0; j<4; ++j) {
            unsigned dist = distances[(j+test)&3];
            uint32_t sum=0;
            uint64_t t0=nanos();
            for (unsigned r=0; r<repeats; ++r) sum+=aq_sample(q, n, dist);
            uint64_t t1=nanos();
            CHECK(sum==expected*repeats);
            char label[32];
            snprintf(label,sizeof(label),"prefetch_%u",dist);
            if (test) report(label,test,n,repeats,t0,t1,sum);
        }
    }
    free(q);
}
int main(int argc, char **argv) {
    unsigned trials = argc > 1 ? (unsigned)atoi(argv[1]) : 7;
    CHECK(trials && trials<=100);
    verify();
    arithmetic(trials, 512);
    prefetch(16385, trials, 128);
    prefetch(2*1024*1024+1, trials, 2);
    return 0;
}
