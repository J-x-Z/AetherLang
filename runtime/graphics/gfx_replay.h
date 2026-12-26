#ifndef AETHER_GFX_REPLAY_H
#define AETHER_GFX_REPLAY_H
#include "gfx_commands.h"
#include "gfx_vulkan.h"

#ifdef __cplusplus
extern "C" {
#endif

/* IDs in the portable command stream index these borrowed arrays from 0.
   Templates and captures contain no Vulkan handles or image data. */
typedef struct {
    ag_vk_pipeline *const *pipelines;
    const ag_vk_view *views;
    const uint32_t (*blocks)[AG_VK_PARAMS];
    uint32_t pipeline_count, view_count, block_count, queue_id;
} ag_vk_bindings;

enum {
    AG_REPLAY_RECORD = 1, /* no submit attempted, safe to hand back to the host */
    AG_REPLAY_SUBMIT = 2, /* queue submission failed, do not replay automatically */
    AG_REPLAY_WAIT = 3,   /* submitted work failed, discard its outputs */
    AG_REPLAY_DONE = 4
};
typedef struct {
    uint64_t cpu_ns, gpu_ns, elapsed_ns;
    uint32_t commands, attempts, submissions, completions, gpu_samples;
    uint32_t pipeline_binds, descriptor_binds, dispatches, barriers, automatic_barriers;
    uint32_t phase, command, fault_dispatch, fault;
    int32_t status, command_status, native_error;
} ag_vk_replay_result;

/* Synchronous single-queue compute replay. All batches must fit concurrently
   in the available frame slots. Records every batch before the first submit.
   Supports only BIND, BARRIER, DISPATCH and SUBMIT. BINDs are sent literally
   so ag_cmd_compile controls redundancy elimination. NULL,0 uses captured args.
   Returns AG_VK_* status. command indexes the expanded plan or UINT32_MAX. */
int32_t ag_vk_replay(ag_vk_context *c, AGCmdPlan *plan, const ag_vk_bindings *bindings,
                     const uint32_t *args, uint32_t n, ag_vk_replay_result *out);

#ifdef __cplusplus
}
#endif
#endif
