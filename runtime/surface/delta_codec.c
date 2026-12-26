/* Explicitly opt in at compile time. The default archive needs only libc. */
#include "adelta.h"
#ifdef ADELTA_WITH_LZ4
#include <lz4.h>
#endif
#ifdef ADELTA_WITH_ZSTD
#include <zstd.h>
#endif

uint32_t adelta_codec_caps(void) {
    uint32_t caps = 0;
#ifdef ADELTA_WITH_LZ4
    caps |= ADELTA_LZ4;
#endif
#ifdef ADELTA_WITH_ZSTD
    caps |= ADELTA_ZSTD;
#endif
    return caps;
}

/* Inputs are validated by gfx_delta, including the 64 MiB packed size limit. */
uint32_t adelta_codec_pack(uint32_t codec, const uint8_t *src, uint32_t n, uint8_t *dst) {
    (void)codec; (void)src; (void)dst;
    if (n < 2 || n > 67108864u) return 0;
#ifdef ADELTA_WITH_LZ4
    if (codec == ADELTA_CODEC_LZ4)
        return (uint32_t)LZ4_compress_default((const char *)src, (char *)dst, (int)n, (int)n-1);
#endif
#ifdef ADELTA_WITH_ZSTD
    if (codec == ADELTA_CODEC_ZSTD) {
        size_t z = ZSTD_compress(dst, n-1, src, n, 1);
        return ZSTD_isError(z) ? 0 : (uint32_t)z;
    }
#endif
    return 0;
}

int32_t adelta_codec_unpack(uint32_t codec, const uint8_t *src, uint32_t n,
                            uint8_t *dst, uint32_t expected) {
    (void)codec; (void)src; (void)dst;
    if (!n || n >= expected || expected > 67108864u) return 0;
#ifdef ADELTA_WITH_LZ4
    if (codec == ADELTA_CODEC_LZ4)
        return LZ4_decompress_safe((const char *)src, (char *)dst, (int)n, (int)expected) == (int)expected;
#endif
#ifdef ADELTA_WITH_ZSTD
    if (codec == ADELTA_CODEC_ZSTD)
        return ZSTD_getFrameContentSize(src, n) == expected &&
               ZSTD_findFrameCompressedSize(src, n) == n &&
               ZSTD_decompress(dst, expected, src, n) == expected;
#endif
    return 0;
}
