#ifndef AETHER_COMPUTE_PROVIDER_H
#define AETHER_COMPUTE_PROVIDER_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum { AETHER_GPU_ABI_V1 = 1, AETHER_GPU_METAL = 2, AETHER_GPU_VULKAN = 3, AETHER_GPU_CUDA = 4 };
enum { AETHER_GPU_ARGUMENT = 1, AETHER_GPU_OVERFLOW = 4, AETHER_GPU_BOUNDS = 5,
       AETHER_GPU_BUDGET = 6, AETHER_GPU_ALLOCATION = 7, AETHER_GPU_DEVICE = 10,
       AETHER_GPU_EXECUTION = 11 };
enum { AETHER_GPU_PENDING = 1, AETHER_GPU_COMPLETE = 2, AETHER_GPU_FAILED = 3 };

typedef struct {
    uint64_t m, n, k, ao, ar, ac, bo, br, bc, co, cr, cc;
} AetherGemm;

typedef struct {
    uint64_t device_id, heap_bytes, max_buffer_bytes, available_bytes;
    uint32_t vendor_id, fp64, unified_memory, queue_family;
    char name[256];
} AetherGpuCaps;

// All handles are owned by the Aether queue, buffer and event layers. A provider
// must reject charges larger than remaining *before* allocating. Mapped data is
// coherent on return from wait or terminal status. available_bytes may be zero
// when the SDK does not report an available budget. Providers report 1
// for a known exhausted heap (too small for even one word). Sizes are bytes.
typedef struct {
    uint32_t version, struct_bytes;
    int32_t backend;
    void *(*open)(int32_t *code, int64_t *native);
    void (*close)(void *ctx);
    void (*caps)(void *ctx, AetherGpuCaps *caps);
    void *(*buffer_new)(void *ctx, uint64_t bytes, uint64_t remaining,
                        uint64_t *charge, int32_t *code, int64_t *native);
    void *(*buffer_contents)(void *ctx, void *buffer);
    void (*buffer_free)(void *ctx, void *buffer);
    // CUDA v1 is program-only. Its optional GEMM slot may be NULL.
    void *(*submit_gemm)(void *ctx, void *a, void *b, void *c, const AetherGemm *params,
                         uint64_t remaining, uint64_t *charge, int32_t *code, int64_t *native);
    int32_t (*event_status)(void *ctx, void *event, int64_t *native);
    // Wait blocks until COMPLETE or FAILED; only status may report PENDING.
    int32_t (*event_wait)(void *ctx, void *event, int64_t *native);
    void (*event_free)(void *ctx, void *event);
} AetherGpuProviderV1;

// The only required symbol. The device-program extension below is optional.
#if defined(_WIN32) && defined(AETHER_GPU_BUILD_PROVIDER)
__declspec(dllexport)
#endif
const AetherGpuProviderV1 *aether_gpu_provider_v1(void);

// Caller owns the returned UTF-8 path. Release it with free().
char *aether_executable_path(void);
char *aether_device_asset(const char *name);
char *aether_tool_sibling(const char *name);
char *aether_device_provider_asset(int32_t backend);

// Plain C ABI used by stdlib/compute. Explicit path selects the installed
// provider. The loader verifies its ABI and backend before calling any hook.
void *aether_gpu_open(int32_t backend, const char *path, int32_t *code, int64_t *native);
void aether_gpu_close(void *ctx);
void aether_gpu_caps(void *ctx, AetherGpuCaps *caps);
uint64_t aether_gpu_device_id(void *ctx);
void *aether_gpu_buffer_new(void *ctx, uint64_t bytes, uint64_t remaining, uint64_t *charge, int32_t *code, int64_t *native);
void *aether_gpu_buffer_contents(void *ctx, void *buffer);
void aether_gpu_buffer_free(void *ctx, void *buffer);
void *aether_gpu_submit_gemm(void *ctx, void *a, void *b, void *c, const AetherGemm *params,
                             uint64_t remaining, uint64_t *charge, int32_t *code, int64_t *native);
int32_t aether_gpu_event_status(void *ctx, void *event, int64_t *native);
int32_t aether_gpu_event_wait(void *ctx, void *event, int64_t *native);
void aether_gpu_event_free(void *ctx, void *event);

// Optional, independent instrumentation symbol. ABI v1 providers without
// it still work. A null event enables profiling on this queue and returns
// a driver identity. Otherwise return elapsed GPU nanoseconds of a completed
// event. A zero duration or host-to-device interval means unavailable.
#if defined(_WIN32) && defined(AETHER_GPU_BUILD_PROVIDER)
__declspec(dllexport)
#endif
uint64_t aether_gpu_metrics_v1(void *device, void *event, uint64_t *queue_ns);
uint64_t aether_gpu_profile(void *ctx);
uint64_t aether_gpu_elapsed(void *ctx, uint64_t *queue_ns);

// Optional program ABI. A program is a trusted compiler artifact. All buffers
// including the last 32-byte bounds/fault record are retained by the submitting
// session until the ordinary provider event becomes terminal.
typedef struct {
    uint32_t version, struct_bytes;
    void *(*compile)(void *ctx, const void *source, uint64_t bytes, uint32_t bindings,
                     int32_t *code, int64_t *native);
    void (*release)(void *ctx, void *program);
    void *(*dispatch)(void *ctx, void *program, void *const *buffers, uint32_t bindings,
                      uint32_t groups, uint32_t rounds, int32_t *code, int64_t *native);
    // Optional tail, gated by struct_bytes. A successful copy returns an ordinary
    // event owning the scratch allocation. Its mapping is readable after wait,
    // until event_free. NULL with code zero requests the original mapped read
    // without any queue submission. All offsets, sizes and charges are bytes.
    void *(*stage_read)(void *ctx, void *buffer, uint64_t offset, uint64_t bytes,
                        uint64_t remaining, void **mapped, uint64_t *charge,
                        int32_t *code, int64_t *native);
} AetherDeviceV1;
#if defined(_WIN32) && defined(AETHER_GPU_BUILD_PROVIDER)
__declspec(dllexport)
#endif
const AetherDeviceV1 *aether_device_v1(void);
void *aether_device_compile(void *ctx, const void *data, uint64_t bytes, uint32_t bindings,
                            int32_t *code, int64_t *native);
void aether_device_release(void *ctx, void *program);
void *aether_device_dispatch(void *ctx, void *program, void *const *buffers, uint32_t bindings,
                             uint32_t groups, uint32_t rounds, int32_t *code, int64_t *native);
void *aether_device_stage_read(void *ctx, void *program, void *buffer, uint64_t offset,
                               uint64_t bytes, uint64_t remaining, void **mapped,
                               uint64_t *charge, int32_t *code, int64_t *native);

#ifdef __cplusplus
}
#endif
#endif
