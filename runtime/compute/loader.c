// Native provider loading. Scheduling, tensor layouts and ownership live in Aether.
#if defined(__linux__) && !defined(_XOPEN_SOURCE)
#define _XOPEN_SOURCE 700
#endif
#include "provider.h"
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#if defined(__APPLE__)
#include <mach-o/dyld.h>
#elif defined(_WIN32)
#include <windows.h>
#endif

// Resolve trusted package files next to the actual executable, including
// symlinked CLI installations. Never search the process working directory.
char *aether_executable_path(void) {
#if defined(__APPLE__)
    uint32_t length = 0;
    if (_NSGetExecutablePath(NULL, &length) != -1 || !length) return NULL;
    char *link = malloc(length);
    if (!link) return NULL;
    char *path = _NSGetExecutablePath(link, &length) ? NULL : realpath(link, NULL);
    free(link);
    return path;
#elif defined(__linux__)
    return realpath("/proc/self/exe", NULL);
#elif defined(_WIN32)
    wchar_t *wide = calloc(32768, sizeof(*wide));
    if (!wide) return NULL;
    DWORD n = GetModuleFileNameW(NULL, wide, 32768);
    int size = n && n < 32768 ? WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1,
                                                    NULL, 0, NULL, NULL) : 0;
    char *path = size ? malloc((size_t)size) : NULL;
    if (path && !WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1, path, size, NULL, NULL)) {
        free(path);
        path = NULL;
    }
    free(wide);
    return path;
#else
    return NULL;
#endif
}

static char *tool_relative(const char *dir, const char *name) {
    if (!name || !*name || strpbrk(name, "/\\:") || name[0] == '.') return NULL;
    char *path = aether_executable_path();
    if (!path) return NULL;
    size_t n = strlen(path), bytes = strlen(name);
    while (n && path[n-1] != '/'
#if defined(_WIN32)
           && path[n-1] != '\\'
#endif
    ) --n;
    const size_t prefix = strlen(dir);
    if (!n || n > SIZE_MAX - prefix - 1 || bytes > SIZE_MAX - n - prefix - 1) {
        free(path);
        return NULL;
    }
    char *out = realloc(path, n + prefix + bytes + 1);
    if (!out) { free(path); return NULL; }
    memcpy(out + n, dir, prefix);
    memcpy(out + n + prefix, name, bytes + 1);
    return out;
}

char *aether_device_asset(const char *name) {
    return tool_relative("runtime/device/", name);
}

char *aether_tool_sibling(const char *name) {
    return tool_relative("", name);
}

char *aether_device_provider_asset(int32_t backend) {
    if (backend == AETHER_GPU_METAL) return aether_device_asset("metal.dylib");
#if defined(__linux__) && !defined(__ANDROID__)
    if (backend == AETHER_GPU_CUDA) return aether_device_asset("cuda.so");
#endif
    if (backend != AETHER_GPU_VULKAN) return NULL;
#ifdef _WIN32
    return aether_device_asset("vulkan.dll");
#else
    return aether_device_asset("vulkan.so");
#endif
}

#ifdef _WIN32
typedef HMODULE Library;
typedef FARPROC Symbol;

static Library library_open(const char *path, int64_t *native) {
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
    if (!n) { *native = GetLastError(); return NULL; }
    wchar_t *wide = calloc(n, sizeof(*wide));
    if (!wide) { *native = ERROR_OUTOFMEMORY; return NULL; }
    Library library = NULL;
    DWORD needed = 0;
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, n))
        needed = GetFullPathNameW(wide, 0, NULL, NULL);
    if (!needed) {
        *native = GetLastError();
    } else {
        wchar_t *full = calloc(needed, sizeof(*full));
        if (full) {
            DWORD len = GetFullPathNameW(wide, needed, full, NULL);
            if (len && len < needed)
                library = LoadLibraryExW(full, NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
            if (!library) *native = len >= needed ? ERROR_INSUFFICIENT_BUFFER : GetLastError();
            free(full);
        } else {
            *native = ERROR_OUTOFMEMORY;
        }
    }
    free(wide);
    return library;
}

static int explicit_path(const char *path) { return strpbrk(path, "/\\") != NULL; }
static Symbol library_entry(Library lib) { return GetProcAddress(lib, "aether_gpu_provider_v1"); }
static void library_close(Library lib) { FreeLibrary(lib); }
#else
#include <dlfcn.h>
typedef void *Library;
typedef void *Symbol;
static Library library_open(const char *path, int64_t *native) {
    (void)native;
    return dlopen(path, RTLD_LOCAL | RTLD_NOW);
}
static int explicit_path(const char *path) { return strchr(path, '/') != NULL; }
static Symbol library_entry(Library lib) { return dlsym(lib, "aether_gpu_provider_v1"); }
static void library_close(Library lib) { dlclose(lib); }
#endif

typedef struct {
    Library library;
    void *device;
    const AetherGpuProviderV1 *api;
    uint64_t (*metrics)(void *, void *, uint64_t *);
    uint64_t last_ns, queue_ns;
} Provider;

void *aether_gpu_open(int32_t backend, const char *path, int32_t *code, int64_t *native) {
    *code = AETHER_GPU_ARGUMENT;
    *native = 0;
    if (!path || !explicit_path(path)) return NULL;
    *code = AETHER_GPU_DEVICE;
    Library library = library_open(path, native);
    if (!library) return NULL;
    Symbol symbol = library_entry(library);
    const AetherGpuProviderV1 *(*entry)(void) = NULL;
    _Static_assert(sizeof(entry) == sizeof(symbol), "provider function pointer ABI");
    memcpy(&entry, &symbol, sizeof(entry));
    const AetherGpuProviderV1 *api = entry ? entry() : NULL;
    if (!api || api->version != AETHER_GPU_ABI_V1 || api->struct_bytes < sizeof(*api)
        || api->backend != backend || !api->open || !api->close || !api->caps
        || !api->buffer_new || !api->buffer_contents || !api->buffer_free
        || (!api->submit_gemm && backend != AETHER_GPU_CUDA)
        || !api->event_status || !api->event_wait || !api->event_free) {
        library_close(library);
        return NULL;
    }
    Provider *provider = malloc(sizeof(*provider));
    if (!provider) {
        *code = AETHER_GPU_ALLOCATION;
        library_close(library);
        return NULL;
    }
    void *device = api->open(code, native);
    if (!device) {
        if (!*code) *code = AETHER_GPU_DEVICE;
        free(provider);
        library_close(library);
        return NULL;
    }
    *provider = (Provider){.library=library, .device=device, .api=api};
    *code = 0;
    return provider;
}

void aether_gpu_close(void *ctx) {
    Provider *p = ctx;
    if (!p) return;
    p->api->close(p->device);
    library_close(p->library);
    free(p);
}

void aether_gpu_caps(void *ctx, AetherGpuCaps *caps) {
    Provider *p = ctx;
    memset(caps, 0, sizeof(*caps));
    if (p) p->api->caps(p->device, caps);
}

uint64_t aether_gpu_device_id(void *ctx) {
    AetherGpuCaps caps;
    aether_gpu_caps(ctx, &caps);
    return caps.device_id;
}

void *aether_gpu_buffer_new(void *ctx, uint64_t bytes, uint64_t remaining, uint64_t *charge, int32_t *code, int64_t *native) {
    Provider *p = ctx;
    *charge = 0;
    *native = 0;
    if (!p || !bytes) { *code = AETHER_GPU_ARGUMENT; return NULL; }
    if (bytes > remaining) { *code = AETHER_GPU_BUDGET; return NULL; }
    return p->api->buffer_new(p->device, bytes, remaining, charge, code, native);
}

void *aether_gpu_buffer_contents(void *ctx, void *buffer) {
    Provider *p = ctx;
    return p && buffer ? p->api->buffer_contents(p->device, buffer) : NULL;
}

void aether_gpu_buffer_free(void *ctx, void *buffer) {
    Provider *p = ctx;
    if (p && buffer) p->api->buffer_free(p->device, buffer);
}

void *aether_gpu_submit_gemm(void *ctx, void *a, void *b, void *c, const AetherGemm *params,
                             uint64_t remaining, uint64_t *charge, int32_t *code, int64_t *native) {
    Provider *p = ctx;
    *charge = 0;
    *native = 0;
    if (!p || !a || !b || !c || !params) { *code = AETHER_GPU_ARGUMENT; return NULL; }
    if (!p->api->submit_gemm) { *code = AETHER_GPU_DEVICE; return NULL; }
    return p->api->submit_gemm(p->device, a, b, c, params, remaining, charge, code, native);
}

int32_t aether_gpu_event_status(void *ctx, void *event, int64_t *native) {
    Provider *p = ctx;
    *native = 0;
    if (!p || !event) return AETHER_GPU_FAILED;
    return p->api->event_status(p->device, event, native);
}

uint64_t aether_gpu_profile(void *ctx) {
    Provider *p = ctx;
    if (!p) return 0;
#if defined(_WIN32)
    Symbol symbol = GetProcAddress(p->library, "aether_gpu_metrics_v1");
#else
    Symbol symbol = dlsym(p->library, "aether_gpu_metrics_v1");
#endif
    memcpy(&p->metrics, &symbol, sizeof(p->metrics));
    p->last_ns = p->queue_ns = 0;
    return p->metrics ? p->metrics(p->device, NULL, &p->queue_ns) : 0;
}

uint64_t aether_gpu_elapsed(void *ctx, uint64_t *queue_ns) {
    Provider *p = ctx;
    if (queue_ns) *queue_ns = p ? p->queue_ns : 0;
    return p ? p->last_ns : 0;
}

int32_t aether_gpu_event_wait(void *ctx, void *event, int64_t *native) {
    Provider *p = ctx;
    *native = 0;
    if (!p || !event) return AETHER_GPU_FAILED;
    int32_t result = p->api->event_wait(p->device, event, native);
    if (p->metrics) {
        p->queue_ns = 0;
        p->last_ns = result == AETHER_GPU_COMPLETE
            ? p->metrics(p->device, event, &p->queue_ns) : 0;
    }
    return result;
}

void aether_gpu_event_free(void *ctx, void *event) {
    Provider *p = ctx;
    if (p && event) p->api->event_free(p->device, event);
}

typedef struct {
    Provider *owner;
    const AetherDeviceV1 *api;
    void *handle;
    uint32_t bindings;
} DeviceProgram;

void *aether_device_compile(void *ctx, const void *data, uint64_t bytes, uint32_t bindings,
                            int32_t *code, int64_t *native) {
    Provider *p=ctx;
    *code=AETHER_GPU_ARGUMENT; *native=0;
    if (!p || !data || !bytes || bytes>16777216 || bindings<2 || bindings>8) return NULL;
#ifdef _WIN32
    Symbol symbol=GetProcAddress(p->library,"aether_device_v1");
#else
    Symbol symbol=dlsym(p->library,"aether_device_v1");
#endif
    const AetherDeviceV1 *(*entry)(void)=NULL;
    memcpy(&entry,&symbol,sizeof(entry));
    const AetherDeviceV1 *api=entry ? entry() : NULL;
    *code=AETHER_GPU_DEVICE;
    if (!api || api->version!=1 || api->struct_bytes<offsetof(AetherDeviceV1,stage_read) ||
        !api->compile || !api->release || !api->dispatch) return NULL;
    DeviceProgram *obj=calloc(1,sizeof(*obj));
    if (!obj) { *code=AETHER_GPU_ALLOCATION; return NULL; }
    obj->handle=api->compile(p->device,data,bytes,bindings,code,native);
    if (!obj->handle) { free(obj); return NULL; }
    obj->owner=p; obj->api=api; obj->bindings=bindings;
    *code=0; return obj;
}
void aether_device_release(void *ctx, void *program) {
    DeviceProgram *obj=program;
    if (!obj || obj->owner!=ctx) return;
    obj->api->release(obj->owner->device,obj->handle);
    free(obj);
}
void *aether_device_dispatch(void *ctx, void *program, void *const *buffers, uint32_t bindings,
                             uint32_t groups, uint32_t rounds, int32_t *code, int64_t *native) {
    DeviceProgram *obj=program;
    *code=AETHER_GPU_ARGUMENT; *native=0;
    if (!ctx || !obj || obj->owner!=ctx || !buffers || bindings!=obj->bindings ||
        !groups || groups>65535 || !rounds || rounds>256) return NULL;
    for (uint32_t i=0;i<bindings;i++) {
        if (!buffers[i]) return NULL;
        for (uint32_t j=0;j<i;j++) if (buffers[i]==buffers[j]) return NULL;
    }
    return obj->api->dispatch(obj->owner->device,obj->handle,buffers,bindings,groups,rounds,code,native);
}

void *aether_device_stage_read(void *ctx, void *program, void *buffer, uint64_t offset,
                               uint64_t bytes, uint64_t remaining, void **mapped,
                               uint64_t *charge, int32_t *code, int64_t *native) {
    DeviceProgram *obj = program;
    *mapped = NULL; *charge = 0; *native = 0; *code = AETHER_GPU_ARGUMENT;
    if (!ctx || !obj || obj->owner != ctx || !buffer || !bytes ||
        (offset | bytes) % 4 || offset > UINT64_MAX - bytes) return NULL;
    *code = 0;
    if (obj->api->struct_bytes < sizeof(AetherDeviceV1) || !obj->api->stage_read ||
        bytes > remaining) return NULL;
    return obj->api->stage_read(obj->owner->device, buffer, offset, bytes,
                                remaining, mapped, charge, code, native);
}
