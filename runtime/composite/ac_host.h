#ifndef AETHER_COMPOSITE_HOST_H
#define AETHER_COMPOSITE_HOST_H
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    AC_HOST_ASIMD = 1u << 0, AC_HOST_SSE2 = 1u << 1,
    AC_HOST_AVX2 = 1u << 2, AC_HOST_AVX512F = 1u << 3,
    AC_HOST_FMA = 1u << 4, AC_HOST_FP16 = 1u << 5,
    AC_HOST_SVE = 1u << 6, AC_HOST_SVE2 = 1u << 7,
    AC_HOST_DOTPROD = 1u << 8, AC_HOST_BF16 = 1u << 9,
    AC_HOST_LSE = 1u << 10, AC_HOST_BMI = 1u << 11,
    AC_HOST_BMI2 = 1u << 12, AC_HOST_F16C = 1u << 13,
    AC_HOST_AVX = 1u << 14, AC_HOST_SSE41 = 1u << 15,
    AC_HOST_INFO_CAP = 2048
};

typedef void (*ACKernel)(const void *x, const void *y, void *out, uint64_t n);

/* A clear bit means unavailable or unconfirmed for this process. */
uint32_t ac_host_features(void);
/* On success, returns JSON bytes excluding the trailing NUL. A negative result
 * leaves buf unchanged. AC_HOST_INFO_CAP covers the whole record and NUL. */
int32_t ac_host_info(char *buf, uint32_t cap);

/* The caller validates the kernel, features, extents, aliasing and lifetime.
 * The same arguments are forwarded on every synchronous call, including n=0. */
void ac_host_invoke(ACKernel fn, const void *x, const void *y, void *out, uint64_t n);
/* Whole batch in monotonic ns. A null kernel, zero reps or clock failure
 * returns UINT64_MAX. A very short successful batch can take zero ticks. */
uint64_t ac_host_time(ACKernel fn, const void *x, const void *y, void *out,
                      uint64_t n, uint32_t reps);

#ifdef __cplusplus
}
#endif
#endif
