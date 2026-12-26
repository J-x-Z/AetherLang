// The existing ABI fault fixture already checks single disposal and poisons
// the first event. Hold observation until wait. The second wait spans a
// deadline while the first command of a dependent batch is still in flight.
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#include <time.h>
#else
#include <windows.h>
#endif
#define aether_gpu_provider_v1 task_fault_base
#include "../regressions/compute/fault_provider.c"
#undef aether_gpu_provider_v1

static int32_t pending(void *ctx, void *handle, int64_t *native) {
    (void)status(ctx,handle,native);
    *native=0;
    return AETHER_GPU_PENDING;
}
static int32_t await_result(void *ctx, void *handle, int64_t *native) {
    // Deliberately violate event_wait's terminal-only ABI once. The
    // supervisor must retain that event and preserve its first error.
    static int deferred=0;
    if (((Context *)ctx)->submissions==4 && !deferred) {
        deferred=1;
        return pending(ctx,handle,native);
    }
    if (((Context *)ctx)->submissions==2) {
#ifdef _WIN32
        Sleep(100);
#else
        const struct timespec delay={0,100000000L};
        nanosleep(&delay,NULL);
#endif
    }
    return status(ctx,handle,native);
}
#if defined(_WIN32)
__declspec(dllexport)
#endif
const AetherGpuProviderV1 *aether_gpu_provider_v1(void) {
    static const AetherGpuProviderV1 fixture={1,sizeof(AetherGpuProviderV1),
        AETHER_GPU_METAL,open_device,close_device,caps,buffer_new,contents,
        buffer_free,submit,pending,await_result,event_free};
    return &fixture;
}
