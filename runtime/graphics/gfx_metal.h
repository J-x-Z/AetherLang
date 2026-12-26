#ifndef AETHER_GFX_METAL_H
#define AETHER_GFX_METAL_H
/* Aether graphics Metal ABI v1. No Objective-C types in the host interface. */
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AG_METAL_ABI 1u
#define AG_METAL_PARAMS 32u
#define AG_METAL_MAX_DISPATCHES 256u
#define AG_METAL_MAX_CONSTANTS 32u
#define AG_METAL_HAS_BUFFER_BARRIER 1u

typedef struct ag_metal_context ag_metal_context;
typedef struct ag_metal_pipeline ag_metal_pipeline;
typedef struct ag_metal_buffer ag_metal_buffer;
typedef struct ag_metal_frame ag_metal_frame;

enum {
    AG_METAL_OK = 0, AG_METAL_PENDING = 1, AG_METAL_BUSY = 2,
    AG_METAL_ARGUMENT = -1, AG_METAL_DEVICE = -2, AG_METAL_MEMORY = -3,
    AG_METAL_COMPILE = -4, AG_METAL_BOUNDS = -5, AG_METAL_ALIAS = -6,
    AG_METAL_STATE = -7, AG_METAL_GPU = -8, AG_METAL_FAULT = -9,
    AG_METAL_UNSUPPORTED = -10
};
enum { AG_METAL_ASYNC = 1u, AG_METAL_GROUP64 = 2u };

typedef struct {
    ag_metal_buffer *buffer;
    uint32_t offset, count; /* always u32 elements, not bytes */
} ag_metal_view;

typedef struct {
    uint64_t registry_id, max_buffer_bytes, recommended_bytes, allocated_bytes;
    uint64_t headroom_bytes; /* recommended working set minus current allocation, clamped */
    uint32_t unified, max_group, max_group_memory, max_frames, cache_capacity;
    char name[128], fingerprint[65]; /* SHA-256 of the device/OS/compiler policy */
} ag_metal_caps;

typedef struct {
    uint64_t compile_ns, static_group_bytes;
    uint32_t execution_width, max_group, required_group, constants;
    char key[65]; /* SHA-256 including source, target, semantic flags and constants */
} ag_metal_pipeline_info;

typedef struct {
    uint64_t gpu_ns, queue_ns, elapsed_ns; /* submit to completion, zero if unavailable */
    uint64_t parameter_bytes, metadata_bytes; /* setBytes copies and shared metadata writes */
    uint32_t dispatches, fault_dispatch, fault; /* first failing dispatch is one-based */
    int32_t status;
    int64_t native_error;
} ag_metal_timing;

typedef struct {
    uint64_t cache_hits, cache_misses, cache_evictions, compile_ns, compile_errors;
    uint64_t allocations, imports, live_bytes, peak_bytes, metadata_allocations;
    uint64_t writes, write_bytes, reads, read_bytes;
    uint64_t submissions, completions, dispatches, parameter_bytes, metadata_bytes;
    uint64_t failures, backpressure, gpu_ns, queue_ns;
    uint32_t in_flight, peak_frames, cache_entries, compiling;
} ag_metal_stats;

/* Callback receives a borrowed snapshot on a Metal completion thread.
   It may query its own retained frame, including wait and frame_error.
   Never wait for another unfinished frame here. Other threads see a
   completed result only after the callback has finished using user. */
typedef void (*ag_metal_callback)(void *user, const ag_metal_timing *timing);

uint32_t ag_metal_abi(void);
const char *ag_metal_strerror(int32_t status);
/* Existing device/queue pointers are borrowed on entry and retained internally.
   Either or both can be NULL. cache_capacity=1..256, max_frames=1..64. */
int32_t ag_metal_open(void *device, void *queue, uint32_t cache_capacity,
                      uint32_t max_frames, ag_metal_context **out);
int32_t ag_metal_get_caps(ag_metal_context *c, ag_metal_caps *out);
int32_t ag_metal_get_stats(ag_metal_context *c, ag_metal_stats *out);
/* Exactly one release for each owned output. Never waits for the GPU. */
void ag_metal_release(void *handle);

/* Trusted UTF-8 MSL with devicec's aether_main entry. ASYNC returns OK after
   enqueueing. Poll/wait for the build result. Failed synchronous builds return
   the error code and an owned pipeline for diagnostics when available. */
int32_t ag_metal_prepare(ag_metal_context *c, const void *msl, uint64_t bytes,
                         uint32_t flags, ag_metal_pipeline **out);
int32_t ag_metal_specialize(ag_metal_context *c, const void *msl, uint64_t bytes,
                            uint32_t flags, const uint32_t *values, uint32_t count,
                            ag_metal_pipeline **out);
int32_t ag_metal_pipeline_poll(ag_metal_pipeline *k, ag_metal_pipeline_info *out);
int32_t ag_metal_pipeline_wait(ag_metal_pipeline *k, ag_metal_pipeline_info *out);
const char *ag_metal_pipeline_error(ag_metal_pipeline *k);

/* Shared tracked MTLBuffer only. No payload copy on import, export, or map.
   Native object and mapped pointer are borrowed. CPU access must finish before
   encoding. Do not use either while GPU work references the buffer. */
int32_t ag_metal_alloc(ag_metal_context *c, uint64_t bytes, ag_metal_buffer **out);
int32_t ag_metal_import(ag_metal_context *c, void *mtl_buffer, ag_metal_buffer **out);
void *ag_metal_native(ag_metal_buffer *b);
void *ag_metal_contents(ag_metal_buffer *b);
uint64_t ag_metal_length(ag_metal_buffer *b);
int32_t ag_metal_read(ag_metal_buffer *b, uint64_t offset, void *dst, uint64_t bytes);
int32_t ag_metal_write(ag_metal_buffer *b, uint64_t offset, const void *src, uint64_t bytes);

/* One recording thread per frame. A begin reserves an in-flight slot. Each dispatch
   copies 32 u32 parameters, then binds three views and a separate fault record.
   Full groups are issued. The kernel must guard the tail. Submit once. */
int32_t ag_metal_begin(ag_metal_context *c, ag_metal_frame **out);
int32_t ag_metal_dispatch(ag_metal_frame *f, ag_metal_pipeline *k,
                          const uint32_t params[AG_METAL_PARAMS],
                          ag_metal_view src, ag_metal_view base, ag_metal_view out,
                          uint32_t pixels, uint32_t group);
/* Separate compute passes on the same command buffer. Metal tracks read/write
   dependencies on the bound buffers. No CPU wait, submission or lease release.
   Empty/repeated barriers coalesce. Failure to create a subsequent encoder
   aborts recording: release the frame without submitting any prefix.
   Host-visible completion still requires submit and a successful completion. */
int32_t ag_metal_buffer_barrier(ag_metal_frame *f);
int32_t ag_metal_submit(ag_metal_frame *f, ag_metal_callback callback, void *user);
int32_t ag_metal_poll(ag_metal_frame *f, ag_metal_timing *out);
int32_t ag_metal_wait(ag_metal_frame *f, ag_metal_timing *out);
const char *ag_metal_frame_error(ag_metal_frame *f);

/* Optional metal_surface.m, link IOSurface. Locked byte-range staging between
   a single-plane IOSurfaceRef and a shared buffer. All offsets are bytes. */
int32_t ag_metal_from_surface(ag_metal_buffer *b, uint64_t offset,
                              void *surface, uint64_t surface_offset, uint64_t bytes);
int32_t ag_metal_to_surface(ag_metal_buffer *b, uint64_t offset,
                            void *surface, uint64_t surface_offset, uint64_t bytes);

#ifdef __cplusplus
}
#endif
#endif
