#ifndef AETHER_GFX_EQUIV_H
#define AETHER_GFX_EQUIV_H
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AG_EQ_ABI 1u
#define AG_EQ_NO_INDEX UINT64_MAX

enum {
    AG_EQ_MATCH=0, AG_EQ_DIFFERENT=1, AG_EQ_INSUFFICIENT=2,
    AG_EQ_ARGUMENT=-1, AG_EQ_RANGE=-2, AG_EQ_SEMANTICS=-3, AG_EQ_POLICY=-4
};
enum { AG_EQ_EXACT=0, AG_EQ_NUMERIC=1, AG_EQ_VISUAL=2, AG_EQ_APPROXIMATE=3 };
enum {
    AG_EQ_RGBA8=1, AG_EQ_BGRA8=2, AG_EQ_YUVA8=3, AG_EQ_RGB10A2=4,
    AG_EQ_R32F=5, AG_EQ_RGBA32F=6
};
enum { AG_EQ_LINEAR=1, AG_EQ_SRGB=2, AG_EQ_BT709=3, AG_EQ_DATA=4 };
enum { AG_EQ_STRAIGHT=1, AG_EQ_PREMULTIPLIED=2, AG_EQ_OPAQUE=3, AG_EQ_NO_ALPHA=4 };
enum { AG_EQ_CLAMP=1, AG_EQ_ZERO=2, AG_EQ_REPEAT=3, AG_EQ_MIRROR=4 };
enum {
    AG_EQ_TAG_SIZE=1, AG_EQ_TAG_FORMAT=2, AG_EQ_TAG_COLOR=4,
    AG_EQ_TAG_ALPHA=8, AG_EQ_TAG_BOUNDARY=16
};

typedef struct {
    const void *data;
    uint64_t bytes;
    uint32_t width, height, stride; /* stride in pixels, positive top-down layout */
    uint32_t format, color, alpha, boundary;
} AGEqView;
typedef struct {
    uint32_t mode, max_ulp;
    double absolute, relative;
    uint64_t max_bad_pixels;
} AGEqPolicy;
typedef struct {
    uint64_t pixels, different, outside, uncertain;
    uint64_t first_pixel, first_uncertain; /* logical pixel indices */
    uint64_t worst_abs, worst_rel, worst_ulp; /* flat channel indices */
    double max_abs, max_rel;
    uint32_t max_ulp, max_visual;
    uint32_t first_channel, left_bits, right_bits, tags;
    int32_t status;
    uint32_t mode;
} AGEqResult;

uint32_t ag_equiv_abi(void);
/* All views and pointers are borrowed. NULL policy selects exact comparison.
   A match applies only to the supplied pixels, tags and policy. In numeric
   mode finite FP32 channels may pass either the scalar abs/rel test or an
   explicitly enabled ULP bound. Visual mode uses absolute as a displayed
   RGB code threshold and requires exact alpha. Only approximate mode may
   allow finite outliers. See docs/GFX_EQUIV.md for units and special values. */
int32_t ag_equiv_compare(const AGEqView *left, const AGEqView *right,
                         const AGEqPolicy *policy, AGEqResult *out);

#ifdef __cplusplus
}
#endif
#endif
