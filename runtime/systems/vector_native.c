/* Private four-record kernels. sys_vector validates the full span and
   processes the tail. No typed loads from unaligned application storage. */
#include "asys_vector.h"

#if !defined(ASV_PORTABLE) && ((defined(__aarch64__) && defined(__ARM_NEON)) || defined(_M_ARM64)) && !defined(__AARCH64EB__)
# include <arm_neon.h>
# define ASV_NATIVE ASV_NEON
# define ASV_ARM 1
#elif !defined(ASV_PORTABLE) && (defined(__SSE2__) || defined(_M_X64))
# include <emmintrin.h>
# define ASV_NATIVE ASV_SSE2
# define ASV_X86 1
#else
# define ASV_NATIVE 0
#endif

#if defined(__GNUC__) && !defined(_WIN32)
# define LOCAL __attribute__((visibility("hidden")))
#else
# define LOCAL
#endif

LOCAL uint32_t asv_native_path(void) { return ASV_NATIVE; }

#if defined(ASV_ARM)
static inline uint8x16_t tails(const uint8_t *p) {
    uint64x2_t a = vreinterpretq_u64_u8(vld1q_u8(p));
    uint64x2_t b = vreinterpretq_u64_u8(vld1q_u8(p+16));
    return vreinterpretq_u8_u64(vuzp2q_u64(a, b));
}
#elif defined(ASV_X86)
static inline __m128i load(const uint8_t *p) {
    return _mm_loadu_si128((const __m128i *)(const void *)p);
}
static inline void store(uint8_t *p, __m128i x) {
    _mm_storeu_si128((__m128i *)(void *)p, x);
}
#endif

LOCAL void asv_native_apply(uint32_t kind, const uint8_t *s, uint8_t *d,
                            uint64_t n, uint32_t a, uint32_t b) {
#if defined(ASV_ARM)
    if (kind == ASV_BE32) {
        for (; n>=16; n-=16, s+=64, d+=64) {
            vst1q_u8(d, vrev32q_u8(vld1q_u8(s)));
            vst1q_u8(d+16, vrev32q_u8(vld1q_u8(s+16)));
            vst1q_u8(d+32, vrev32q_u8(vld1q_u8(s+32)));
            vst1q_u8(d+48, vrev32q_u8(vld1q_u8(s+48)));
        }
        for (; n; n-=4, s+=16, d+=16)
            vst1q_u8(d, vrev32q_u8(vld1q_u8(s)));
    } else if (kind == ASV_DESCRIPTOR) {
        for (; n; n-=4, s+=64, d+=32) {
            vst1q_u8(d, tails(s));
            vst1q_u8(d+16, tails(s+32));
        }
    } else if (kind == ASV_XY16) {
        int32x4_t bias = {(int32_t)a, (int32_t)b, (int32_t)a, (int32_t)b};
        for (; n; n-=4, s+=16, d+=32) {
            int16x8_t v = vreinterpretq_s16_u8(vld1q_u8(s));
            vst1q_u8(d, vreinterpretq_u8_s32(vaddw_s16(bias, vget_low_s16(v))));
            vst1q_u8(d+16, vreinterpretq_u8_s32(vaddw_high_s16(bias, v)));
        }
    } else if (kind == ASV_RGBA8) {
        const uint8x16_t order = {2,1,0,3,6,5,4,7,10,9,8,11,14,13,12,15};
        for (; n>=16; n-=16, s+=64, d+=64) {
            vst1q_u8(d, vqtbl1q_u8(vld1q_u8(s), order));
            vst1q_u8(d+16, vqtbl1q_u8(vld1q_u8(s+16), order));
            vst1q_u8(d+32, vqtbl1q_u8(vld1q_u8(s+32), order));
            vst1q_u8(d+48, vqtbl1q_u8(vld1q_u8(s+48), order));
        }
        for (; n; n-=4, s+=16, d+=16)
            vst1q_u8(d, vqtbl1q_u8(vld1q_u8(s), order));
    }
#elif defined(ASV_X86)
    if (kind == ASV_BE32) {
        for (; n; n-=4, s+=16, d+=16) {
            __m128i x = load(s);
            x = _mm_or_si128(_mm_slli_epi16(x,8), _mm_srli_epi16(x,8));
            store(d, _mm_or_si128(_mm_slli_epi32(x,16), _mm_srli_epi32(x,16)));
        }
    } else if (kind == ASV_DESCRIPTOR) {
        for (; n; n-=4, s+=64, d+=32) {
            store(d, _mm_unpackhi_epi64(load(s), load(s+16)));
            store(d+16, _mm_unpackhi_epi64(load(s+32), load(s+48)));
        }
    } else if (kind == ASV_XY16) {
        __m128i bias = _mm_set_epi32((int32_t)b, (int32_t)a, (int32_t)b, (int32_t)a);
        for (; n; n-=4, s+=16, d+=32) {
            __m128i x = load(s), signs = _mm_srai_epi16(x, 15);
            store(d, _mm_add_epi32(_mm_unpacklo_epi16(x, signs), bias));
            store(d+16, _mm_add_epi32(_mm_unpackhi_epi16(x, signs), bias));
        }
    } else if (kind == ASV_RGBA8) {
        const __m128i mask = _mm_set1_epi32(0xff00ff);
        for (; n; n-=4, s+=16, d+=16) {
            __m128i x = load(s), rb = _mm_and_si128(x, mask);
            __m128i br = _mm_or_si128(_mm_slli_epi32(rb,16), _mm_srli_epi32(rb,16));
            store(d, _mm_or_si128(_mm_andnot_si128(mask,x), br));
        }
    }
#else
    (void)kind; (void)s; (void)d; (void)n; (void)a; (void)b;
#endif
}
