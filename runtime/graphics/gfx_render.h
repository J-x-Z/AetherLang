#ifndef AETHER_GFX_RENDER_H
#define AETHER_GFX_RENDER_H
#include "gfx_image.h"
#ifdef __cplusplus
extern "C" {
#endif

typedef struct AGRenderer AGRenderer;
enum { AG_CPU=1, AG_METAL=2, AG_VULKAN=3 };
/* Bit (1u << backend) indicates linked code. Opening an actual device can
   still fail. Use ag_image_cpu for CPU plans. Renderers encode GPU frames. */
uint32_t ag_graphics_backends(void);
enum { AG_GENERIC=0, AG_SPECIALIZE=1, AG_ADAPTIVE=2 };
enum { AG_NATIVE=-14, AG_UNAVAILABLE=-15 };
/* Buffer handles must come from the selected provider and context.
   The offsets and element counts are in u32 units. */
typedef struct { void *buffer; uint32_t offset, count; } AGView;
/* Check the subrange consumed by this plan. The final addressable element
   has index UINT32_MAX, so the half-open upper bound needs 33 bits. */
static inline int32_t ag_view_range(uint64_t bytes, uint32_t offset,
                                    uint32_t count, uint64_t required) {
    if (required > count) return AG_BOUNDS;
    uint64_t end = (uint64_t)offset + required;
    return end > (uint64_t)UINT32_MAX + 1 || end > bytes/4 ? AG_BOUNDS : 0;
}
typedef struct {
    uint64_t plans, idle, dispatches, lookups, hits, promoted, specialized,
        background, pending, generic, evicted, compile_failures, guard_rejections,
        input_pixels, output_pixels, scratch_peak, logical_io_bytes, parameter_bytes;
    uint64_t tiled, threadgroup_loads;
    int32_t native_status;
    uint32_t group;
} AGRenderStats;

/* One serial encoding owner. Borrow the context through renderer destruction.
   Pass the trusted gfx_image shader emitted by devicec for this SDK. Source
   bytes are copied once. group=0 selects a legal device width. hot=1..4096
   controls adaptive specialization on Metal. Vulkan is explicit or prewarmed. */
int32_t ag_renderer_new(uint32_t backend, void *context, const void *shader, uint64_t bytes,
                        uint32_t mode, uint32_t group, uint32_t hot, AGRenderer **out);
void ag_renderer_drop(AGRenderer *);
int32_t ag_renderer_stats(const AGRenderer *, AGRenderStats *out);
/* Opt in with the matching gfx_tile shader, or pass NULL,0 to disable.
   Installation is transactional. Unsupported jobs keep their ordinary plan. */
int32_t ag_renderer_tile(AGRenderer *, const void *shader, uint64_t bytes);
/* Optional, synchronous AOT variant preparation outside the hot loop. */
int32_t ag_renderer_warm(AGRenderer *, const AGImage *, const AGImageDesc *dynamic);
/* Encode an entire chain into a borrowed, unsubmitted provider frame.
   Views are input, premultiplied background, output, scratch, in that order.
   On error discard the unsubmitted frame. Never replay externally visible work.
   The host chooses when to submit and poll, even for multiple surfaces. */
int32_t ag_renderer_encode(AGRenderer *, void *frame, const AGImage *,
                           const AGImageDesc *dynamic, const AGView views[4]);
#ifdef __cplusplus
}
#endif
#endif
