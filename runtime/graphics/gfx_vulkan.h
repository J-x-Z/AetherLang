#ifndef AETHER_GFX_VULKAN_H
#define AETHER_GFX_VULKAN_H
/* Aether graphics Vulkan compute ABI 1. Serialize all calls that share a
   context or native queue. This interface does not own imported objects. */
#include <stdint.h>
#include <vulkan/vulkan.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AG_VK_ABI 1u
#define AG_VK_PARAMS 32u
#define AG_VK_MAX_DISPATCHES 256u
#define AG_VK_MAX_BOUND_PIPELINES 65536u /* distinct per recording, same ceiling as the command IR */
#define AG_VK_MAX_CONSTANTS 32u

typedef struct ag_vk_context ag_vk_context;
typedef struct ag_vk_buffer ag_vk_buffer;
typedef struct ag_vk_pipeline ag_vk_pipeline;
typedef struct ag_vk_frame ag_vk_frame;

enum {
    AG_VK_OK = 0, AG_VK_PENDING = 1, AG_VK_BUSY = 2,
    AG_VK_ARGUMENT = -1, AG_VK_DEVICE = -2, AG_VK_MEMORY = -3,
    AG_VK_COMPILE = -4, AG_VK_BOUNDS = -5, AG_VK_ALIAS = -6,
    AG_VK_STATE = -7, AG_VK_GPU = -8, AG_VK_FAULT = -9,
    AG_VK_UNSUPPORTED = -10, AG_VK_ALIGNMENT = -11
};

typedef struct {
    VkInstance instance;
    VkPhysicalDevice physical;
    VkDevice device;
    VkQueue queue;
    uint32_t family;
} ag_vk_host;

typedef struct {
    ag_vk_buffer *buffer;
    uint32_t offset, count; /* u32 elements. offset*4 must meet alignment_bytes. */
} ag_vk_view;

typedef struct {
    uint64_t alignment_bytes, max_range_bytes;
    uint32_t max_groups_x, max_groups_y, timestamp_bits, max_frames, max_dispatches;
    uint32_t vendor, device, driver, api, borrowed;
    char name[VK_MAX_PHYSICAL_DEVICE_NAME_SIZE];
} ag_vk_caps;

typedef struct {
    uint64_t gpu_ns, elapsed_ns, parameter_bytes, metadata_bytes;
    uint32_t dispatches, pipeline_binds, elided_pipeline_binds, descriptor_binds;
    uint32_t barriers, automatic_barriers, groups_x, groups_y; /* last dispatch grid */
    uint32_t fault_dispatch, fault; /* first failing dispatch is one-based */
    int32_t status, native_error;
} ag_vk_timing;

typedef struct {
    uint64_t allocations, imports, live_bytes, peak_bytes, control_bytes;
    uint64_t reads, read_bytes, writes, write_bytes, pipeline_builds;
    uint64_t submissions, completions, dispatches, pipeline_binds, elided_pipeline_binds;
    uint64_t descriptor_binds, barriers, automatic_barriers, parameter_bytes, metadata_bytes;
    uint64_t failures, backpressure, gpu_ns;
    uint32_t in_flight, peak_frames;
} ag_vk_stats;

uint32_t ag_vk_abi(void);
const char *ag_vk_strerror(int32_t status);
int32_t ag_vk_last_result(ag_vk_context *c); /* last native VkResult failure */
/* NULL creates an owned compute queue. Otherwise borrow all five host fields.
   Keep the host and all borrowed buffers alive through the last fence. */
int32_t ag_vk_open(const ag_vk_host *host, uint32_t max_frames,
                   uint32_t max_dispatches, ag_vk_context **out);
int32_t ag_vk_get_host(ag_vk_context *c, ag_vk_host *out);
int32_t ag_vk_get_caps(ag_vk_context *c, ag_vk_caps *out);
int32_t ag_vk_get_stats(ag_vk_context *c, ag_vk_stats *out);
/* Release once per owned output. Releasing a pending frame waits for its fence. */
void ag_vk_release(void *handle);

int32_t ag_vk_alloc(ag_vk_context *c, uint64_t bytes, ag_vk_buffer **out);
/* Imported buffers must have STORAGE_BUFFER usage, be bound on the supplied
   device and queue family, and have no hidden aliases. A non-null host pointer
   means a persistent HOST_COHERENT mapping at the beginning of the buffer. */
int32_t ag_vk_import(ag_vk_context *c, VkBuffer buffer, uint64_t bytes,
                     void *coherent_mapping, ag_vk_buffer **out);
VkBuffer ag_vk_native(ag_vk_buffer *b);
void *ag_vk_contents(ag_vk_buffer *b);
uint64_t ag_vk_length(ag_vk_buffer *b);
int32_t ag_vk_read(ag_vk_buffer *b, uint64_t offset, void *dst, uint64_t bytes);
int32_t ag_vk_write(ag_vk_buffer *b, uint64_t offset, const void *src, uint64_t bytes);

/* Trusted devicec SPIR-V, main entry, five storage descriptors, 64 lanes.
   Constants are u32 values for consecutive constant IDs starting at zero. */
int32_t ag_vk_prepare(ag_vk_context *c, const void *spv, uint64_t bytes, ag_vk_pipeline **out);
int32_t ag_vk_specialize(ag_vk_context *c, const void *spv, uint64_t bytes,
                         const uint32_t *values, uint32_t count, ag_vk_pipeline **out);
int32_t ag_vk_begin(ag_vk_context *c, ag_vk_frame **out);
/* Every distinct bound pipeline stays alive through completion or discard.
   max_dispatches only limits dispatches. A failed bind preserves the previous binding. */
int32_t ag_vk_bind(ag_vk_frame *f, ag_vk_pipeline *k);
int32_t ag_vk_bind_force(ag_vk_frame *f, ag_vk_pipeline *k);
int32_t ag_vk_barrier(ag_vk_frame *f);
/* NULL k reuses the bound pipeline. Each dispatch takes the next descriptor
   set, with independent copied parameters and fault metadata. */
int32_t ag_vk_dispatch(ag_vk_frame *f, ag_vk_pipeline *k, const uint32_t params[AG_VK_PARAMS],
                       ag_vk_view src, ag_vk_view base, ag_vk_view out, uint32_t pixels);
int32_t ag_vk_submit(ag_vk_frame *f);
int32_t ag_vk_poll(ag_vk_frame *f, ag_vk_timing *out);
int32_t ag_vk_wait(ag_vk_frame *f, ag_vk_timing *out);

#ifdef __cplusplus
}
#endif
#endif
