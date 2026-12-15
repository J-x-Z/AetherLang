// Test-only timing around the real event wait. No simulated or substituted work.
#if defined(__APPLE__)
#define _DARWIN_C_SOURCE
#else
#define _POSIX_C_SOURCE 200809L
#endif
#include <time.h>
#include <sys/resource.h>
#define aether_gpu_event_wait provider_wait
#include "../../../runtime/compute/loader.c"
#undef aether_gpu_event_wait

static uint64_t waiting;
uint64_t vqb_time(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) != 0) abort();
    return (uint64_t)t.tv_sec*1000000000 + t.tv_nsec;
}
uint64_t vqb_waited(void) { return waiting; }

int32_t aether_gpu_event_wait(void *ctx, void *event, int64_t *native) {
    uint64_t start=vqb_time();
    int32_t code=provider_wait(ctx,event,native);
    waiting+=vqb_time()-start;
    return code;
}

uint64_t vqb_peak_rss(void) {
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage)) abort();
#ifdef __APPLE__
    return (uint64_t)usage.ru_maxrss;
#else
    return (uint64_t)usage.ru_maxrss * 1024;
#endif
}
