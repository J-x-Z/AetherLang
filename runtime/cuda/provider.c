// Optional Linux driver provider for trusted ADK1 PTX programs. No CUDA-Q,
// libcuda or vendor headers are needed by the main executable.
#include "../compute/provider.h"
#include <cuda.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(sizeof(CUdeviceptr) == sizeof(void *) && sizeof(void *) == 8, "64-bit managed memory");

typedef struct {
    CUdevice device;
    CUcontext context;
    CUstream stream;
    AetherGpuCaps caps;
    uint64_t driver;
    int profile;
} Cuda;
typedef struct { Cuda *owner; CUdeviceptr address; uint64_t bytes; } Buffer;
typedef struct { Cuda *owner; CUmodule module; CUfunction fn; uint32_t bindings; } Program;
typedef struct { Cuda *owner; CUevent start, done; } Event;

static void *fail(int32_t *code, int64_t *native, int reason, CUresult rc) {
    *code = reason;
    *native = rc;
    return NULL;
}

static void pop(void) {
    CUcontext previous;
    cuCtxPopCurrent(&previous);
}

static uint64_t fingerprint(uint64_t h, const void *data, size_t len) {
    const uint8_t *p = data;
    for (size_t i = 0; i < len; i++) h = (h ^ p[i]) * UINT64_C(1099511628211);
    return h ? h : 1;
}

static void *open_device(int32_t *code, int64_t *native) {
    Cuda *c = calloc(1, sizeof(*c));
    if (!c) return fail(code, native, AETHER_GPU_ALLOCATION, 0);
    CUresult rc;
    int version, major, minor, concurrent;
    CUuuid uuid;
    size_t total;
    // Honor CUDA_VISIBLE_DEVICES. Require concurrent mappings so accessing a
    // different session's buffers is safe while this stream is in flight.
    if ((rc = cuInit(0)) ||
        (rc = cuDeviceGet(&c->device, 0)) ||
        (rc = cuDriverGetVersion(&version)) ||
        (rc = cuDeviceGetUuid_v2(&uuid, c->device)) ||
        (rc = cuDeviceGetName(c->caps.name, sizeof(c->caps.name), c->device)) ||
        (rc = cuDeviceTotalMem(&total, c->device)) ||
        (rc = cuDeviceGetAttribute(&major, CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR, c->device)) ||
        (rc = cuDeviceGetAttribute(&minor, CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR, c->device)) ||
        (rc = cuDeviceGetAttribute(&concurrent, CU_DEVICE_ATTRIBUTE_CONCURRENT_MANAGED_ACCESS, c->device))) goto bad;
    if (!concurrent || major * 10 + minor < 75) { rc = CUDA_ERROR_NOT_SUPPORTED; goto bad; }
    if ((rc = cuDevicePrimaryCtxRetain(&c->context, c->device))) goto bad;
    if ((rc = cuCtxPushCurrent(c->context)) == CUDA_SUCCESS) {
        rc = cuStreamCreate(&c->stream, CU_STREAM_NON_BLOCKING);
        pop();
    }
    if (rc) {
        cuDevicePrimaryCtxRelease(c->device);
        goto bad;
    }
    c->caps.device_id = fingerprint(UINT64_C(14695981039346656037), &uuid, sizeof(uuid));
    c->caps.heap_bytes = c->caps.max_buffer_bytes = total;
    c->caps.vendor_id = 0x10de;
    // Managed mapping on a discrete GPU does not imply a unified physical heap.
    c->driver = (uint64_t)version;
    FILE *f = fopen("/proc/driver/nvidia/version", "r");
    if (f) {
        char line[512];
        if (fgets(line, sizeof(line), f)) c->driver = fingerprint(c->driver, line, strlen(line));
        fclose(f);
    }
    *code = *native = 0;
    return c;
bad:
    free(c);
    return fail(code, native, AETHER_GPU_DEVICE, rc);
}

static void close_device(void *raw) {
    Cuda *c = raw;
    if (cuCtxPushCurrent(c->context) == CUDA_SUCCESS) {
        cuStreamSynchronize(c->stream);
        cuStreamDestroy(c->stream);
        pop();
    }
    cuDevicePrimaryCtxRelease(c->device);
    free(c);
}

static void caps(void *raw, AetherGpuCaps *out) {
    Cuda *c = raw;
    *out = c->caps;
    size_t available, total;
    if (cuCtxPushCurrent(c->context) == CUDA_SUCCESS) {
        if (cuMemGetInfo(&available, &total) == CUDA_SUCCESS)
            out->available_bytes = available ? available : 1;
        pop();
    } else out->available_bytes = 1;
}

static void *buffer_new(void *raw, uint64_t bytes, uint64_t remaining, uint64_t *charge,
                        int32_t *code, int64_t *native) {
    Cuda *c = raw;
    *charge = 0;
    if (!bytes || bytes > UINT64_MAX - 4095) return fail(code, native, AETHER_GPU_ARGUMENT, 0);
    uint64_t rounded = (bytes + 4095) & ~UINT64_C(4095);
    if (rounded > remaining || rounded > c->caps.max_buffer_bytes)
        return fail(code, native, AETHER_GPU_BUDGET, 0);
    Buffer *b = calloc(1, sizeof(*b));
    if (!b) return fail(code, native, AETHER_GPU_ALLOCATION, 0);
    CUresult rc = cuCtxPushCurrent(c->context);
    if (!rc) {
        rc = cuMemAllocManaged(&b->address, rounded, CU_MEM_ATTACH_GLOBAL);
        pop();
    }
    if (rc) {
        free(b);
        return fail(code, native, rc == CUDA_ERROR_OUT_OF_MEMORY ? AETHER_GPU_ALLOCATION : AETHER_GPU_DEVICE, rc);
    }
    b->owner = c;
    b->bytes = bytes;
    *charge = rounded;
    *code = *native = 0;
    return b;
}

static void *contents(void *raw, void *handle) {
    Buffer *b = handle;
    return b->owner == raw ? (void *)(uintptr_t)b->address : NULL;
}

static void buffer_free(void *raw, void *handle) {
    Buffer *b = handle;
    if (b->owner != raw) return;
    if (cuCtxPushCurrent(b->owner->context) == CUDA_SUCCESS) {
        cuMemFree(b->address);
        pop();
    }
    free(b);
}

static void *compile(void *raw, const void *data, uint64_t bytes, uint32_t bindings,
                     int32_t *code, int64_t *native) {
    Cuda *c = raw;
    if (!data || !bytes || bytes > 16777216 || memchr(data, 0, bytes) || bindings < 2 || bindings > 8)
        return fail(code, native, AETHER_GPU_ARGUMENT, 0);
    Program *p = calloc(1, sizeof(*p));
    char *text = malloc(bytes + 1);
    if (!p || !text) {
        free(p); free(text);
        return fail(code, native, AETHER_GPU_ALLOCATION, 0);
    }
    memcpy(text, data, bytes);
    text[bytes] = 0;
    CUresult rc = cuCtxPushCurrent(c->context);
    if (!rc) {
        rc = cuModuleLoadData(&p->module, text);
        if (!rc) {
            rc = cuModuleGetFunction(&p->fn, p->module, "aether_main");
            if (rc) cuModuleUnload(p->module);
        }
        pop();
    }
    free(text);
    if (rc) {
        free(p);
        return fail(code, native, AETHER_GPU_DEVICE, rc);
    }
    p->owner = c;
    p->bindings = bindings;
    *code = *native = 0;
    return p;
}

static void release(void *raw, void *handle) {
    Program *p = handle;
    if (raw != p->owner) return;
    if (cuCtxPushCurrent(p->owner->context) == CUDA_SUCCESS) {
        cuModuleUnload(p->module);
        pop();
    }
    free(p);
}

static void destroy_events(Event *e) {
    if (e->start) cuEventDestroy(e->start);
    if (e->done) cuEventDestroy(e->done);
}

static void *dispatch(void *raw, void *program, void *const *buffers, uint32_t count,
                      uint32_t groups, uint32_t rounds, int32_t *code, int64_t *native) {
    Cuda *c = raw;
    Program *p = program;
    if (!p || p->owner != c || !buffers || count != p->bindings ||
        !groups || groups > 65535 || !rounds || rounds > 256)
        return fail(code, native, AETHER_GPU_ARGUMENT, 0);
    uint32_t meta[8] = {0};
    CUdeviceptr addresses[8];
    void *args[8];
    for (uint32_t i = 0; i < count; ++i) {
        Buffer *b = buffers[i];
        if (!b || b->owner != c || b->bytes % 4 || b->bytes / 4 > UINT32_MAX ||
            (i == count - 1 && b->bytes != sizeof(meta)))
            return fail(code, native, AETHER_GPU_ARGUMENT, 0);
        for (uint32_t j = 0; j < i; j++)
            if (buffers[j] == b) return fail(code, native, AETHER_GPU_ARGUMENT, 0);
        if (i < count - 1) meta[i + 1] = (uint32_t)(b->bytes / 4);
        addresses[i] = b->address;
        args[i] = &addresses[i];
    }
    Event *e = calloc(1, sizeof(*e));
    if (!e) return fail(code, native, AETHER_GPU_ALLOCATION, 0);
    e->owner = c;
    CUresult rc = cuCtxPushCurrent(c->context);
    if (rc) { free(e); return fail(code, native, AETHER_GPU_DEVICE, rc); }
    // Reserve all event handles before the first possibly visible operation.
    rc = cuEventCreate(&e->done, c->profile ? CU_EVENT_DEFAULT : CU_EVENT_DISABLE_TIMING);
    if (!rc && c->profile) rc = cuEventCreate(&e->start, CU_EVENT_DEFAULT);
    if (rc) {
        destroy_events(e); pop(); free(e);
        return fail(code, native, rc == CUDA_ERROR_OUT_OF_MEMORY ? AETHER_GPU_ALLOCATION : AETHER_GPU_DEVICE, rc);
    }
    memcpy((void *)(uintptr_t)addresses[count - 1], meta, sizeof(meta));
    if (e->start) rc = cuEventRecord(e->start, c->stream);
    for (uint32_t i = 0; !rc && i < rounds; ++i)
        rc = cuLaunchKernel(p->fn, groups, 1, 1, 64, 1, 1, 0, c->stream, args, NULL);
    if (!rc) rc = cuEventRecord(e->done, c->stream);
    if (rc) {
        // A prefix can already be running, including when the final record
        // fails. Drain it before the caller can release buffers. Never retry.
        cuStreamSynchronize(c->stream);
        destroy_events(e); pop(); free(e);
        return fail(code, native, AETHER_GPU_EXECUTION, rc);
    }
    pop();
    *code = *native = 0;
    return e;
}

static int32_t finish(Cuda *c, Event *e, int wait, int64_t *native) {
    if (!e || e->owner != c) { *native = CUDA_ERROR_INVALID_HANDLE; return AETHER_GPU_FAILED; }
    CUresult rc = cuCtxPushCurrent(c->context);
    if (!rc) {
        rc = wait ? cuEventSynchronize(e->done) : cuEventQuery(e->done);
        if (rc && wait) cuStreamSynchronize(c->stream);
        pop();
    }
    *native = 0;
    if (rc == CUDA_SUCCESS) return AETHER_GPU_COMPLETE;
    if (!wait && rc == CUDA_ERROR_NOT_READY) return AETHER_GPU_PENDING;
    *native = rc;
    return AETHER_GPU_FAILED;
}
static int32_t status(void *raw, void *event, int64_t *native) { return finish(raw, event, 0, native); }
static int32_t wait_event(void *raw, void *event, int64_t *native) { return finish(raw, event, 1, native); }
static void event_free(void *raw, void *handle) {
    Event *e = handle;
    if (e->owner != raw) return;
    if (cuCtxPushCurrent(e->owner->context) == CUDA_SUCCESS) {
        destroy_events(e);
        pop();
    }
    free(e);
}

uint64_t aether_gpu_metrics_v1(void *raw, void *event, uint64_t *queue_ns) {
    Cuda *c = raw;
    Event *e = event;
    *queue_ns = 0;
    if (!e) { c->profile = 1; return c->driver; }
    if (e->owner != c || !e->start || cuCtxPushCurrent(c->context)) return 0;
    float ms = 0;
    CUresult rc = cuEventElapsedTime(&ms, e->start, e->done);
    pop();
    return !rc && ms > 0 && ms < 1.8e13f ? (uint64_t)((double)ms * 1e6) : 0;
}

const AetherGpuProviderV1 *aether_gpu_provider_v1(void) {
    static const AetherGpuProviderV1 api = {
        1, sizeof(api), AETHER_GPU_CUDA, open_device, close_device, caps, buffer_new,
        contents, buffer_free, NULL, status, wait_event, event_free
    };
    return &api;
}
const AetherDeviceV1 *aether_device_v1(void) {
    static const AetherDeviceV1 api = { 1, sizeof(api), compile, release, dispatch, NULL };
    return &api;
}
