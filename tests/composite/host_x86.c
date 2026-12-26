/* Exercise the private decision independently of the local CPUID. */
#include "ac_host.c"
#include <assert.h>

int main(void) {
    uint32_t bare = AC_HOST_BMI | AC_HOST_BMI2 | AC_HOST_SSE2 | AC_HOST_SSE41;
    uint32_t ymm = bare | AC_HOST_AVX | AC_HOST_AVX2 | AC_HOST_FMA | AC_HOST_F16C;
    uint32_t all = ymm | AC_HOST_AVX512F | AC_HOST_BF16 | AC_HOST_FP16;
    uint32_t bits = UINT32_MAX;
    for (unsigned flag = 26; flag <= 28; ++flag)
        assert(x86_bits(bits ^ BIT(flag), bits, bits, bits, bits, bits) == bare);
    for (unsigned flag = 1; flag <= 2; ++flag)
        assert(x86_bits(bits, bits, bits, bits, bits, bits ^ BIT(flag)) == bare);
    for (unsigned flag = 5; flag <= 7; ++flag)
        assert(x86_bits(bits, bits, bits, bits, bits, bits ^ BIT(flag)) == ymm);
    assert(x86_bits(bits, bits, bits, bits, bits, 0xe6) == all);
    assert(x86_bits(bits, bits, bits ^ BIT(16), bits, bits, 0xe6) == ymm);
    assert(x86_bits(bits, bits, 0, 0, 0, 6) ==
           (AC_HOST_AVX | AC_HOST_FMA | AC_HOST_F16C | AC_HOST_SSE2 | AC_HOST_SSE41));
    assert(x86_bits(0, 0, 0, 0, 0, bits) == 0);
    return 0;
}
