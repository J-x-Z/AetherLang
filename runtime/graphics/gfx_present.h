#ifndef AETHER_GFX_PRESENT_H
#define AETHER_GFX_PRESENT_H
/* Optional Metal render pass for an existing host command buffer. */
#include "gfx_render.h"
#ifdef __cplusplus
extern "C" {
#endif

#define AG_PRESENT_ABI 1u
#define AG_PRESENT_MAX_SLOTS 64u
typedef struct AGPresent AGPresent;
typedef struct AGPresentTicket AGPresentTicket;
enum { AG_PRESENT_PENDING=1, AG_PRESENT_IDLE=2 };
enum { AG_PRESENT_RGBA8=1, AG_PRESENT_BGRA8=2 };
/* Required host assertion. Metal has no public active-encoder query. */
enum { AG_PRESENT_BETWEEN_ENCODERS=1 };
typedef struct {
    void *buffer; /* native shared MTLBuffer, independent of the compute adapter */
    uint32_t offset, count; /* u32 elements */
} AGPresentView;
typedef struct {
    uint64_t registry_id, max_buffer_bytes, metadata_bytes;
    uint32_t formats, unified, capacity, in_flight;
} AGPresentCaps;
typedef struct {
    int32_t status; /* AG_PRESENT_PENDING, 0, AG_FAULT or AG_NATIVE */
    uint32_t fault, pixels, format, iosurface, specialized, replica;
    int64_t native_error;
} AGPresentResult;

uint32_t ag_present_abi(void);
/* device is a borrowed MTLDevice. Use trusted devicec metal-render MSL.
   Slots hold one 32-byte fault record per outstanding draw. */
int32_t ag_present_new(void *device, const void *msl, uint64_t bytes,
                       uint32_t slots, AGPresent **out);
int32_t ag_present_caps(AGPresent *p, AGPresentCaps *out);
/* Optional synchronous specialization. Holds one variant per attachment format.
   A changed key falls back to the generic pipeline. */
int32_t ag_present_warm(AGPresent *p, const AGImage *plan, const AGImageDesc *d,
                        void *texture);
/* Compile diagnostic from this thread's last new/warm call, or an empty string. */
const char *ag_present_error(void);
/* Single encoding owner. Supply a live, uncommitted MTLCommandBuffer between
   encoders and a tracked 2D RGBA8Unorm/BGRA8Unorm render target. The host
   initializes the undamaged region, excludes hidden aliases and commits.
   d is required even for a static plan. The attachment handles BGRA stores.
   AG_PRESENT_IDLE or an error returns no ticket. AG_FULL is backpressure. */
int32_t ag_present_encode(AGPresent *p, void *command, void *texture,
                          const AGImage *plan, const AGImageDesc *d,
                          AGPresentView source, AGPresentView base,
                          uint32_t flags, AGPresentTicket **out);
/* Nonblocking. Poll after the adapter's completion handler has run, or after
   the host's waitUntilCompleted. An uncommitted command stays pending. */
int32_t ag_present_poll(AGPresentTicket *ticket, AGPresentResult *out);
/* 1 if the compiler proved a pure map and the host proved its exact extent
   and source stride for this draw. 0 for the ordinary guarded shader. */
int32_t ag_present_pointwise(AGPresentTicket *ticket);
/* Release each owned AGPresent or AGPresentTicket once. Never waits or commits. */
void ag_present_release(void *handle);

#ifdef __cplusplus
}
#endif
#endif
