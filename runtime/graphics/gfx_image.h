#ifndef AETHER_GFX_IMAGE_H
#define AETHER_GFX_IMAGE_H
#include "gfx_graph.h"
#ifdef __cplusplus
extern "C" {
#endif

#define AG_GRAPHICS_ABI 1u
typedef struct AGImage AGImage;
enum {
    AG_READ_BGRA=1, AG_DECODE_YUV=2, AG_ENCODE_YUV=4, AG_GAMMA2=8,
    AG_TONE_RGB10=16, AG_PREMULTIPLY=32, AG_OVER=64, AG_BOX3=128,
    AG_AFFINE=256, AG_SCALE=512, AG_STORE_BGRA=1024, AG_OPACITY=2048,
    AG_OPAQUE_INPUT=4096 /* XRGB or XBGR, ignore the high byte before opacity */
};
enum { AG_SEPARATE=0, AG_FUSED=1, AG_AUTO=2 };
enum { AG_VARIANT=-10, AG_ALIAS=-11, AG_FAULT=-12, AG_FORMAT=-13 };
typedef struct {
    uint32_t ops, sw, sh, src_stride, dw, dh, dst_stride, base_stride;
    uint32_t x, y, width, height, opacity;
    int32_t xx, xy, tx, yx, yy, ty;
} AGImageDesc;
typedef struct {
    uint32_t p[32];
    uint32_t source_words, target_words, base_words, lanes;
    uint64_t source_offset, target_offset; /* bytes within scratch, or AG_NO_OFFSET */
} AGImageStep;
typedef struct { uint32_t *data; uint64_t bytes; } AGPixels;

uint32_t ag_graphics_abi(void);
const char *ag_graphics_error(int32_t status);
/* Identity or nearest centered scale, tightly packed. Strides are in pixels.
   Source and destination are top-left oriented. Rectangles are half-open.
   An empty rectangle is an idle frame. Affine maps use signed Q16.16.
   All visible pixels, including every scratch result, round to 8-bit channels. */
int32_t ag_image_init(AGImageDesc *out, uint32_t sw, uint32_t sh, uint32_t dw, uint32_t dh);
/* Returns an owned plan. A zero scratch budget means unlimited. */
int32_t ag_image_compile(const AGImageDesc *desc, uint32_t policy, uint64_t budget, AGImage **out);
void ag_image_drop(AGImage *image);
uint32_t ag_image_passes(const AGImage *image);
uint32_t ag_image_steps(const AGImage *image);
uint64_t ag_image_bytes(const AGImage *image);
uint64_t ag_image_unfused_bytes(const AGImage *image);
uint32_t ag_image_ops(const AGImage *image);
uint64_t ag_image_dump(const AGImage *image, char *text, uint64_t capacity);
/* The optional descriptor updates the clip, transform and opacity. A topology
   or size change returns AG_VARIANT. Recompile instead of using a stale plan. */
int32_t ag_image_step(const AGImage *image, const AGImageDesc *dynamic,
                      uint32_t index, AGImageStep *out);
/* Four views: input, premultiplied RGBA background, output, scratch. Null/0
   is accepted for unused views. Writable ranges must be disjoint. */
int32_t ag_image_cpu(const AGImage *image, const AGImageDesc *dynamic, const AGPixels views[4]);
/* Same checks and rounding, with CPU row specialization disabled. */
int32_t ag_image_cpu_reference(const AGImage *image, const AGImageDesc *dynamic, const AGPixels views[4]);
/* Caller must only supply valid buffers with the declared byte lengths. */
int32_t aether_map_v1(uint32_t **buffers, uint32_t *lengths, uint32_t count, uint32_t start, uint32_t lanes);

#ifdef __cplusplus
}
#endif
#endif
