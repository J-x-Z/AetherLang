// Test-only, in-process loader ABI. Reuse the fault provider's checked host
// allocations. Dispatch the actual devicec CPU kernels, never a GPU SDK.
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#else
#define _POSIX_C_SOURCE 200809L
#endif
#include "../regressions/compute/fault_provider.c"
#include <dlfcn.h>
#include <pthread.h>
#include <stdio.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach/mach.h>
#endif

typedef int (*Reference)(void **, const uint32_t *, uint32_t, uint32_t, uint32_t);
typedef struct { uint32_t layout, count, refs; void *lib; Reference run; } Kernel;
static Kernel kernels[] = {{140307, 5, 0, NULL, NULL}, {83012, 5, 0, NULL, NULL}, {1332, 3, 0, NULL, NULL}};
static struct { Buffer *handle; uint32_t words; } sizes[32];
static unsigned dispatches, injected, width, live_contexts, open_buffers;
static int32_t failure;

int rt_load(char **paths) {
    for (int i = 0; i < 3; ++i) {
        Kernel *k = &kernels[i];
        k->lib = dlopen(paths[i], RTLD_NOW | RTLD_LOCAL);
        if (!k->lib || !(k->run = (Reference)dlsym(k->lib, "aether_device_reference_v1"))) {
            fprintf(stderr, "CPU reference %s: %s\n", paths[i], dlerror());
            return 1;
        }
    }
    return 0;
}
int rt_close(void) {
    for (int i = 0; i < 3; ++i) {
        if (kernels[i].refs) return 1;
        dlclose(kernels[i].lib);
    }
    return live_contexts || open_buffers;
}
void rt_inject(uint32_t nth, int32_t code) {
    dispatches = width = 0;
    injected = nth;
    failure = code;
}
uint32_t rt_calls(void) { return dispatches; }
uint32_t rt_width(void) { return width; }

void *aether_gpu_open(int32_t backend, const char *path, int32_t *code, int64_t *native) {
    if (backend != AETHER_GPU_METAL || strcmp(path, "cpu-reference")) abort();
    ++live_contexts;
    return open_device(code, native);
}
void aether_gpu_close(void *ctx) { close_device(ctx); --live_contexts; }
void aether_gpu_caps(void *ctx, AetherGpuCaps *out) {
    caps(ctx, out);
    out->available_bytes = 68u << 20;
    strcpy(out->name, "CPU reference");
}
uint64_t aether_gpu_device_id(void *ctx) { (void)ctx; return 0; }
void *aether_gpu_buffer_new(void *ctx, uint64_t bytes, uint64_t remaining, uint64_t *charge,
                            int32_t *code, int64_t *native) {
    Buffer *b = buffer_new(ctx, bytes, remaining, charge, code, native);
    if (!b) return NULL;
    if (open_buffers == 32 || bytes % 4 || bytes/4 > UINT32_MAX) abort();
    sizes[open_buffers].handle = b;
    sizes[open_buffers++].words = (uint32_t)(bytes / 4);
    return b;
}
void *aether_gpu_buffer_contents(void *ctx, void *b) { return contents(ctx, b); }
static void release_gate(void);
void aether_gpu_buffer_free(void *ctx, void *b) {
    release_gate();
    for (unsigned i = 0; i < open_buffers; ++i) {
        if (sizes[i].handle == b) {
            sizes[i] = sizes[--open_buffers];
            buffer_free(ctx, b);
            return;
        }
    }
    abort();
}
void *aether_gpu_submit_gemm(void *ctx, void *a, void *b, void *c, const AetherGemm *params,
                             uint64_t remaining, uint64_t *charge, int32_t *code, int64_t *native) {
    return submit(ctx, a, b, c, params, remaining, charge, code, native);
}
void *aether_device_compile(void *ctx, const void *data, uint64_t bytes, uint32_t bindings,
                            int32_t *code, int64_t *native) {
    (void)ctx; (void)native;
    for (int i = 0; i < 3; ++i) {
        Kernel *k = &kernels[i];
        if (bytes == 4 && !memcmp(data, &k->layout, 4) && bindings == k->count + 1) {
            ++k->refs;
            return k;
        }
    }
    *code = AETHER_GPU_ARGUMENT;
    return NULL;
}
void aether_device_release(void *ctx, void *program) {
    (void)ctx;
    Kernel *k = program;
    if (!k->refs) abort();
    --k->refs;
}
void *aether_device_dispatch(void *ctx, void *program, void *const *buf, uint32_t bindings,
                             uint32_t groups, uint32_t rounds, int32_t *code, int64_t *native) {
    Kernel *k = program;
    Context *c = ctx;
    if (!k->refs || bindings != k->count + 1 || c->events) abort();
    if (++dispatches == injected) {
        *code = failure;
        *native = -811;
        return NULL;
    }
    void *args[7] = {0};
    uint32_t lengths[7] = {0};
    for (unsigned i = 0; i < k->count; ++i) {
        args[i] = contents(ctx, buf[i]);
        for (unsigned j = 0; j < open_buffers; ++j)
            if (sizes[j].handle == buf[i]) lengths[i] = sizes[j].words;
    }
    if (k == &kernels[0] && groups > width) width = groups;
    for (uint32_t i = 0; i < rounds; ++i) {
        int rc = k->run(args, lengths, k->count, k->layout, groups);
        if (rc) { *code = rc; return NULL; }
    }
    // A context has just one command. A stable sentinel lets the test
    // observe double consumption without dereferencing a freed event.
    ++c->events;
    return ctx;
}
void *aether_device_stage_read(void *ctx, void *program, void *buffer, uint64_t offset, uint64_t bytes,
                               uint64_t remaining, void **mapped, uint64_t *charge,
                               int32_t *code, int64_t *native) {
    abort(); // This fixture uses only the coherent-memory provider ABI.
}

// Block the first waiter *inside* the provider. The main thread then tries
// to release a live key and consume the same command, with no timing race.
extern int32_t rt_wait(void *session);
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;
static pthread_t worker;
static int held, waits, releases, result;
static int gate_active, entered;
static void release_gate(void) {
    pthread_mutex_lock(&lock);
    if (gate_active) {
        ++entered;
        pthread_cond_broadcast(&changed);
        while (held) pthread_cond_wait(&changed, &lock);
    }
    pthread_mutex_unlock(&lock);
}
extern int32_t rt_drop(void *, void *);
static struct { void *session, *key; } item;
static void *drop_one(void *unused) { (void)unused; result=rt_drop(item.session, item.key); return NULL; }
int rt_start_drop(void *s, void *key) {
    item.session=s; item.key=key;
    held=gate_active=1; entered=0;
    if (pthread_create(&worker,NULL,drop_one,NULL)) return 1;
    pthread_mutex_lock(&lock);
    while (!entered) pthread_cond_wait(&changed,&lock);
    pthread_mutex_unlock(&lock);
    return 0;
}
int rt_end_drop(void) {
    pthread_mutex_lock(&lock);
    held=gate_active=0;
    pthread_cond_broadcast(&changed);
    pthread_mutex_unlock(&lock);
    return pthread_join(worker,NULL) || entered!=1 || result!=0;
}
static void *wait_one(void *s) { result = rt_wait(s); return NULL; }
int rt_start_wait(void *s) {
    waits = releases = 0;
    held = 1;
    if (pthread_create(&worker, NULL, wait_one, s)) return 1;
    pthread_mutex_lock(&lock);
    while (!waits) pthread_cond_wait(&changed, &lock);
    pthread_mutex_unlock(&lock);
    return 0;
}
int rt_end_wait(void) {
    pthread_mutex_lock(&lock);
    held = 0;
    pthread_cond_broadcast(&changed);
    pthread_mutex_unlock(&lock);
    if (pthread_join(worker, NULL)) return 1;
    printf("provider_waits=%d provider_releases=%d first_wait=%d\n", waits, releases, result);
    return waits != 1 || releases != 1 || result != 0;
}
int32_t aether_gpu_event_status(void *ctx, void *event, int64_t *native) {
    (void)native;
    return ctx == event ? AETHER_GPU_COMPLETE : AETHER_GPU_FAILED;
}
int32_t aether_gpu_event_wait(void *ctx, void *event, int64_t *native) {
    pthread_mutex_lock(&lock);
    if (++waits == 1) {
        pthread_cond_broadcast(&changed);
        while (held) pthread_cond_wait(&changed, &lock);
    }
    pthread_mutex_unlock(&lock);
    return aether_gpu_event_status(ctx, event, native);
}
void aether_gpu_event_free(void *ctx, void *event) {
    Context *c = ctx;
    ++releases;
    if (ctx == event && c->events) --c->events;
}
uint64_t rt_ns(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) abort();
    return (uint64_t)now.tv_sec * 1000000000 + now.tv_nsec;
}
uint64_t rt_rss(int peak) {
    if (peak) {
        struct rusage usage;
        if (getrusage(RUSAGE_SELF, &usage)) abort();
#ifdef __APPLE__
        return usage.ru_maxrss;
#else
        return (uint64_t)usage.ru_maxrss * 1024;
#endif
    }
#ifdef __APPLE__
    mach_task_basic_info_data_t info;
    mach_msg_type_number_t count = MACH_TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO, (task_info_t)&info, &count) != KERN_SUCCESS) abort();
    return info.resident_size;
#else
    FILE *f = fopen("/proc/self/statm", "r");
    unsigned long pages;
    if (!f || fscanf(f, "%*u%lu", &pages) != 1) abort();
    fclose(f);
    return pages * (uint64_t)sysconf(_SC_PAGESIZE);
#endif
}
