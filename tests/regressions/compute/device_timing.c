// Test-only timing around the real event wait. Only the separate recovery
// harness can inject a failed submission. Successful work always uses the driver.
#if defined(__APPLE__)
#define _DARWIN_C_SOURCE
#elif defined(__linux__)
// loader.c uses realpath. Feature macros must precede even <time.h> on glibc.
#ifndef _XOPEN_SOURCE
#define _XOPEN_SOURCE 700
#endif
#else
#define _POSIX_C_SOURCE 200809L
#endif
#include <time.h>
#ifdef _WIN32
#include <windows.h>
#include <psapi.h>
#else
#include <sys/resource.h>
#endif
#ifdef VQB_FAULT_TEST
#define aether_device_dispatch real_dispatch
#endif
#define aether_gpu_event_wait provider_wait
#define aether_gpu_open provider_open
#define aether_device_compile provider_compile
#ifdef AETHER_INSTALLED_LOADER
#include <runtime/compute/loader.c>
#else
#include "../../../runtime/compute/loader.c"
#endif
#undef aether_gpu_event_wait
#undef aether_gpu_open
#undef aether_device_compile
#ifdef VQB_FAULT_TEST
#undef aether_device_dispatch
#include <stdio.h>
#ifdef __APPLE__
#include <mach/mach.h>
#elif defined(__linux__)
#include <unistd.h>
#endif
#ifndef VQB_METAL_MEMORY
uint64_t vqb_device_bytes(void) { return UINT64_MAX; }
#endif
uint64_t vqb_current_rss(void) {
#if defined(__APPLE__)
    mach_task_basic_info_data_t info = {0};
    mach_msg_type_number_t n = MACH_TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO, (task_info_t)&info, &n) == KERN_SUCCESS)
        return (uint64_t)info.resident_size;
#elif defined(_WIN32)
    PROCESS_MEMORY_COUNTERS pm;
    if (GetProcessMemoryInfo(GetCurrentProcess(), &pm, sizeof(pm)))
        return (uint64_t)pm.WorkingSetSize;
#elif defined(__linux__)
    long block = sysconf(_SC_PAGESIZE);
    FILE *f = fopen("/proc/self/statm", "r");
    unsigned long pages;
    if (f) {
        int ok = fscanf(f, "%*s%lu", &pages);
        fclose(f);
        if (ok == 1 && block > 0) return (uint64_t)pages * (uint64_t)block;
    }
#endif
    return 0;
}
void vqb_idle(void) {
    fflush(stdout);
#ifdef _WIN32
    Sleep(25);
#else
    struct timespec pause = {0, 25000000};
    nanosleep(&pause, NULL);
#endif
}
static uint32_t countdown;
static int32_t injected;
void vqb_fail_after(uint32_t nth, int32_t code) {
    countdown = nth;
    injected = code;
}
void *aether_device_dispatch(void *ctx, void *program, void *const *buffers, uint32_t bindings,
                             uint32_t groups, uint32_t rounds, int32_t *code, int64_t *native) {
    if (countdown && !--countdown) {
        *native = -811;
        *code = injected;
        return NULL;
    }
    return real_dispatch(ctx, program, buffers, bindings, groups, rounds, code, native);
}
#endif

static uint64_t waiting;
uint64_t vqb_time(void) {
#ifdef _WIN32
    LARGE_INTEGER t, f;
    if (!QueryPerformanceFrequency(&f) || !QueryPerformanceCounter(&t)) abort();
    return ((uint64_t)t.QuadPart / f.QuadPart) * 1000000000 +
           ((uint64_t)t.QuadPart % f.QuadPart) * 1000000000 / f.QuadPart;
#else
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) != 0) abort();
    return (uint64_t)t.tv_sec*1000000000 + t.tv_nsec;
#endif
}
uint64_t vqb_waited(void) { return waiting; }

// This harness runs a single session on one thread. Measure the existing calls
// in place so the cold path still validates the image before loading a driver.
static uint64_t opened, compiled;
uint64_t vqb_open_ns(void) { return opened; }
uint64_t vqb_compile_ns(void) { return compiled; }

void *aether_gpu_open(int32_t backend, const char *path, int32_t *code, int64_t *native) {
    uint64_t start = vqb_time();
    void *ctx = provider_open(backend, path, code, native);
    opened += vqb_time() - start;
    return ctx;
}

void *aether_device_compile(void *ctx, const void *data, uint64_t bytes, uint32_t bindings,
                            int32_t *code, int64_t *native) {
    uint64_t start = vqb_time();
    void *program = provider_compile(ctx, data, bytes, bindings, code, native);
    compiled += vqb_time() - start;
    return program;
}

int32_t aether_gpu_event_wait(void *ctx, void *event, int64_t *native) {
    uint64_t start=vqb_time();
    int32_t code=provider_wait(ctx,event,native);
    waiting+=vqb_time()-start;
    return code;
}

uint64_t vqb_peak_rss(void) {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS pm;
    if (!GetProcessMemoryInfo(GetCurrentProcess(), &pm, sizeof(pm))) abort();
    return (uint64_t)pm.PeakWorkingSetSize;
#else
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage)) abort();
#ifdef __APPLE__
    return (uint64_t)usage.ru_maxrss;
#else
    return (uint64_t)usage.ru_maxrss * 1024;
#endif
#endif
}
