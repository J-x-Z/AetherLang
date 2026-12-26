// Reuse the existing loader and real provider wait instrumentation.
// On macOS CLOCK_MONOTONIC can round sub-microsecond probes to zero.
#include "../regressions/compute/device_timing.c"

uint64_t hetero_time(void) {
#if defined(__APPLE__)
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    return vqb_time();
#endif
}
