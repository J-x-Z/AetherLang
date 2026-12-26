#ifndef AETHER_SYS_ENDPOINT_H
#define AETHER_SYS_ENDPOINT_H
#include "asys_device.h"
#include "asys_region.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef struct AGCmdPlan AGCmdPlan;
typedef struct { uint32_t pipeline, block, source, base, target, pixels; } AVRoute;
/* The host owns the backing and supplies object/generation from its table.
 * sync is AS_ACQUIRED after a noncoherent mapping has been synchronized.
 * On success release the ASView then call asdev_finish. On failure the
 * original queue head is available for retry and both outputs are unchanged. */
int32_t asdev_read_view(AVDevice *, ASRegion *, uint64_t object, uint64_t generation,
                         uint32_t alignment, uint32_t sync, AVMessage *, ASView *);
/* Optional Graphics SDK adapter. Accept exactly the authorized sequence of
 * 1..64 dispatches (bind, dispatch, barrier between jobs, final submit).
 * The host must validate the resource table and keep it stable. Copies the
 * bounded command stream and releases its view before returning. Own the
 * resulting plan with ag_cmd_drop. Complete the device ticket after the GPU
 * fence. Any error leaves the head pending and the plan null. */
int32_t asdev_gpu_take(AVDevice *, ASRegion *, uint64_t object, uint64_t generation,
                       uint32_t sync, const AVRoute *, uint32_t count, uint32_t queue,
                       AVMessage *, AGCmdPlan **);
#ifdef __cplusplus
}
#endif
#endif
