/* Timing only. Kernels and their inputs live in the Aether caller. */
#if defined(__APPLE__)
#define _DARWIN_C_SOURCE
#elif !defined(_WIN32)
#define _POSIX_C_SOURCE 200809L
#endif
#include <stdint.h>
#include <stdlib.h>
#ifdef _WIN32
#include <windows.h>
uint64_t cons_clock(void) {
    LARGE_INTEGER now, freq;
    if (!QueryPerformanceCounter(&now) || !QueryPerformanceFrequency(&freq)) abort();
    return now.QuadPart/freq.QuadPart*UINT64_C(1000000000)
         + now.QuadPart%freq.QuadPart*UINT64_C(1000000000)/freq.QuadPart;
}
uint64_t cons_cpu(void) {
    FILETIME start,end,kernel,user;
    ULARGE_INTEGER u,k;
    if (!GetProcessTimes(GetCurrentProcess(), &start,&end,&kernel,&user)) abort();
    u.LowPart=user.dwLowDateTime; u.HighPart=user.dwHighDateTime;
    k.LowPart=kernel.dwLowDateTime; k.HighPart=kernel.dwHighDateTime;
    return (k.QuadPart+u.QuadPart)*100;
}
#else
#include <time.h>
static uint64_t stamp(clockid_t id) {
    struct timespec t;
    if (clock_gettime(id,&t)) abort();
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
#ifdef __APPLE__
uint64_t cons_clock(void) {return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);}
#else
uint64_t cons_clock(void) {return stamp(CLOCK_MONOTONIC);}
#endif
uint64_t cons_cpu(void) {return stamp(CLOCK_PROCESS_CPUTIME_ID);}
#endif
