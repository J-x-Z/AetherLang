#ifndef AETHER_VIEWPORT_FRAME_H
#define AETHER_VIEWPORT_FRAME_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// All pointers are borrowed for one call. On error output remains untouched.
// Viewport coordinates are half-open. A successful result has status 0.
typedef struct { int32_t x, y, width, height; } AetherRect;
typedef struct { double x, y; } AetherPoint;
typedef struct {
    AetherRect logical, display, buffer, widget, dirty;
    AetherPoint pointer;
} AetherFrameInput;
typedef struct {
    AetherRect display_damage, buffer_damage;
    AetherPoint logical_pointer;
    int32_t inside, hit;
} AetherFrameOutput;
int32_t aether_viewport_frame(const AetherFrameInput *, AetherFrameOutput *);

typedef struct { uint64_t count; AetherRect rects[16]; } AetherDamageBatch;
// Input is an array of count readable rectangles in output pixel space.
// Only the first output->count entries are valid. They may overlap.
int32_t aether_viewport_collect(const AetherRect *bounds, const AetherRect *rects, uint64_t count, AetherDamageBatch *output);

#ifdef __cplusplus
}
#endif
#endif
