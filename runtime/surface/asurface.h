#ifndef AETHER_SURFACE_ABI_H
#define AETHER_SURFACE_ABI_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* ABI 1. One serialized owner per runtime. All records are copied. No native
   handles, mapping, callbacks, platform calls or waits inside the runtime. */
#define ASURF_ABI 1u
#define ASURF_RECTS 8u
#define ASURF_CALLBACKS 8u
#define ASURF_EXTENSION 64u
typedef struct ASurfaceRuntime ASurfaceRuntime;
typedef struct { uint64_t id, generation; } ASurfaceRef;
enum { ASURF_OK=0, ASURF_INVALID=-1, ASURF_RANGE=-2, ASURF_STALE=-5,
       ASURF_BUSY=-6, ASURF_LIMIT=-8, ASURF_SYNC=-9, ASURF_STATE=-11,
       ASURF_EMPTY=-12, ASURF_FULL=-13 };
enum { ASURF_WAYLAND=1, ASURF_TOPLEVEL, ASURF_POPUP, ASURF_SUBSURFACE,
       ASURF_WINDOWS, ASURF_MACOS, ASURF_REMOTE, ASURF_DISPLAY, ASURF_OFFSCREEN };
enum { ASURF_DESYNC=1 }; /* creation flag, subsurfaces only */
enum { ASURF_PENDING=0, ASURF_COMMITTED=1, ASURF_PRESENTED=2,
       ASURF_RELEASED=3, ASURF_CACHED=4, ASURF_DISCARDED=5 };
enum { ASURF_LOGICAL=0, ASURF_PHYSICAL=1 };
enum { ASURF_NORMAL=0, ASURF_90, ASURF_180, ASURF_270,
       ASURF_FLIPPED, ASURF_FLIPPED_90, ASURF_FLIPPED_180, ASURF_FLIPPED_270 };
enum { ASURF_ALPHA_UNSPECIFIED=0, ASURF_ALPHA_OPAQUE, ASURF_ALPHA_PREMULTIPLIED, ASURF_ALPHA_STRAIGHT };
/* Frame flags. Only ATTACHED owns a new resource read. A state-only commit
   retains the logical buffer identity but never rereads released storage. */
enum { ASURF_ATTACHED=1, ASURF_DETACHED=2, ASURF_CHANGED=4, ASURF_MERGED=8,
       ASURF_ORPHAN=16, ASURF_DROPPED=32, ASURF_DAMAGE_FALLBACK=64 };

typedef struct { int32_t x,y; uint32_t width,height; } ASurfaceRect;
typedef struct { uint32_t count, full; ASurfaceRect rects[ASURF_RECTS]; } ASurfaceRegion;
typedef struct {
    ASurfaceRect geometry; /* parent-local logical geometry, independent of content */
    uint32_t logical_width, logical_height, physical_width, physical_height;
    uint32_t buffer_scale, fractional_scale, transform, color_space; /* fraction in 120ths */
    uint32_t pixel_format, alpha_mode, extension_kind, extension_version;
    uint32_t extension_bytes;
    uint8_t extension[ASURF_EXTENSION]; /* opaque, no process pointers */
    ASurfaceRegion opaque, input; /* logical coordinates */
} ASurfaceState;
typedef struct {
    uint64_t ticket, transaction, superseded;
    uint32_t phase, members;
} ASurfaceReceipt;
typedef struct {
    ASurfaceRef surface, parent, buffer;
    uint64_t ticket, transaction, acquire, presented_ns;
    uint32_t role, phase, flags, callback_count, ready, complete;
    ASurfaceState state;
    ASurfaceRegion damage; /* clipped physical pixels */
} ASurfaceFrame;
typedef struct {
    ASurfaceRef surface;
    uint64_t ids[ASURF_CALLBACKS];
    uint32_t count, reserved;
} ASurfaceCallbacks;
typedef struct {
    ASurfaceRef buffer;
    uint32_t remaining, emit; /* emit==1 exactly on the last attached use */
} ASurfaceRelease;
typedef struct {
    uint64_t reserved_bytes, commits, transactions, presented, discarded, released;
    uint64_t buffer_releases, callbacks, cancelled, merged, unchanged, full_damage, acquire_waits;
    uint32_t surfaces, frames, buffers, peak_frames;
} ASurfaceStats;

uint32_t asurf_abi(void);
ASurfaceRuntime *asurf_new(uint32_t surfaces, uint32_t frames, uint32_t buffers);
int32_t asurf_drop(ASurfaceRuntime *); /* busy until all surfaces and tickets are gone */
int32_t asurf_stats(ASurfaceRuntime *, ASurfaceStats *);
int32_t asurf_create(ASurfaceRuntime *, uint64_t id, uint32_t role, const ASurfaceRef *parent,
                     uint32_t flags, ASurfaceRef *out);
int32_t asurf_role(ASurfaceRuntime *, const ASurfaceRef *, uint32_t role,
                   const ASurfaceRef *parent, uint32_t flags); /* assign an uncommitted Wayland role */
int32_t asurf_destroy(ASurfaceRuntime *, const ASurfaceRef *); /* child first, tickets survive */
int32_t asurf_sync(ASurfaceRuntime *, const ASurfaceRef *, uint32_t synchronized,
                   ASurfaceReceipt *latched); /* zero ticket if nothing published */
int32_t asurf_get_state(ASurfaceRuntime *, const ASurfaceRef *, uint32_t which, ASurfaceState *);
/* Stage a complete replacement. Start from get_state(PENDING) for defaults.
   Dimensions are required with content. color_space and pixel_format are host codes. */
int32_t asurf_state(ASurfaceRuntime *, const ASurfaceRef *, const ASurfaceState *);
int32_t asurf_attach(ASurfaceRuntime *, const ASurfaceRef *, const ASurfaceRef *buffer, uint64_t acquire);
int32_t asurf_detach(ASurfaceRuntime *, const ASurfaceRef *);
int32_t asurf_damage(ASurfaceRuntime *, const ASurfaceRef *, const ASurfaceRect *, uint32_t space);
int32_t asurf_request_frame(ASurfaceRuntime *, const ASurfaceRef *, uint64_t callback_id);
int32_t asurf_cancel(ASurfaceRuntime *, const ASurfaceRef *); /* pending changes only */
int32_t asurf_commit(ASurfaceRuntime *, const ASurfaceRef *, ASurfaceReceipt *);
/* A synchronized commit is CACHED, transaction zero, until its ancestor
   commits. Retire superseded cached tickets via release then retire. */
int32_t asurf_frame(ASurfaceRuntime *, uint64_t ticket, ASurfaceFrame *);
int32_t asurf_batch(ASurfaceRuntime *, uint64_t transaction, uint64_t *tickets,
                    uint32_t capacity, uint32_t *count); /* only while COMMITTED */
int32_t asurf_acquire(ASurfaceRuntime *, uint64_t ticket, uint64_t token);
int32_t asurf_present(ASurfaceRuntime *, uint64_t transaction, uint64_t time_ns);
int32_t asurf_discard(ASurfaceRuntime *, uint64_t transaction);
/* Explicitly drain once, independently of resource completion. Destruction
   cancels pending callbacks. No event may be sent to a reused surface ID. */
int32_t asurf_callbacks(ASurfaceRuntime *, uint64_t ticket, ASurfaceCallbacks *);
int32_t asurf_complete(ASurfaceRuntime *, uint64_t ticket); /* no backend reads remain */
int32_t asurf_release(ASurfaceRuntime *, uint64_t ticket, ASurfaceRelease *);
int32_t asurf_retire(ASurfaceRuntime *, uint64_t ticket); /* released, no outstanding callback */
int32_t asurf_refs(ASurfaceRuntime *, const ASurfaceRef *buffer, uint32_t *count);

#ifdef __cplusplus
}
#endif
#endif
