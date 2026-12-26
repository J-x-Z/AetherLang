#ifndef AETHER_SYS_REGION_H
#define AETHER_SYS_REGION_H
#include "asys_ir.h"
#include "gfx_pool.h"
#ifdef __cplusplus
extern "C" {
#endif

/* The resolver never creates a mapping. The host supplies already established
   address bases for each domain, corresponding to byte 0 of the entire pool. */
enum { AS_HOST=0, AS_GUEST=1, AS_DEVICE=2, AS_GPU=3 };
#define AS_RIGHTS(domain,rw) ((uint32_t)(rw) << (2u*(domain)))
enum { AS_COHERENT=1, AS_ACQUIRED=1, AS_COMPLETED=2, AS_FLUSHED=4 };
typedef struct ASRegion ASRegion;
typedef struct {
    uint64_t object, generation, bytes, guest, device, gpu;
    uint32_t rights, flags;
} ASMapping;
typedef struct {
    uint64_t object, generation, lease, serial, offset, bytes, address;
    uint8_t *host;
    uint32_t domain, rights;
} ASView;
typedef struct {
    uint64_t owner_changes, acquisitions, bytes_viewed, rejections, serial;
    uint32_t owner, borrowed;
} ASRegionStats;
uint32_t asys_region_abi(void);
/* Borrow an active AGPool lease exclusively. Use a new nonzero generation
   every time an object is reopened, including after a device reset.
   The host serializes all operations and keeps the pool and backing alive.
   The pool is pinned until close, including if retirement was requested. */
int32_t asys_region_open(void *pool, uint64_t lease, const ASMapping *,
                         uint32_t owner, ASRegion **out);
int32_t asys_region_close(ASRegion *);
int32_t asys_region_stats(const ASRegion *, ASRegionStats *);
/* Only AS_HOST receives a process pointer. offset is relative to the lease
   on input and the pool on output. The requested range must be non-empty. */
int32_t asys_acquire(ASRegion *, uint32_t domain, uint32_t rights,
                     uint64_t offset, uint64_t bytes, uint32_t alignment,
                     uint32_t sync, ASView *out);
/* Complete asynchronous use first. Set COMPLETED only after observing the
   external fence. Non-coherent access also needs ACQUIRED on acquire and
   FLUSHED on release after writes. These flags attest host operations. */
int32_t asys_release(ASRegion *, const ASView *, uint32_t next_owner, uint32_t sync);

typedef struct {
    uint64_t window, base_budget, overlap_budget, dedicated_size;
    uint32_t alignment, max_overlap;
} ASWindow;
typedef struct {
    uint64_t mapped, reserved, request;
    uint32_t eligible, overlapping;
} ASRequest;
enum { AS_ADMIT=0, AS_OVERLAP=1, AS_PRESSURE=2, AS_WINDOW_FULL=3 };
typedef struct {
    uint64_t projected, extra, rounded;
    uint32_t action, reserved;
} ASDecision;
/* Size-only admission. Include pending reservations. No assumption about
   when the old generation will be released or contiguous free spans. */
int32_t asys_admit(const ASWindow *, const ASRequest *, ASDecision *);
#ifdef __cplusplus
}
#endif
#endif
