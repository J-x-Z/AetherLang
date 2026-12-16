// Driver protocol fault injection. Nothing in this file simulates a GPU.
#include "../../runtime/compute/provider.h"
#include <cuda.h>
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int supported = 1, contexts, pushed, streams, allocated, modules, events;
static int launches, pending, drains, fail_launch, fail_event, fail_record, fail_wait;
static char token;
#define HANDLE(T) ((T)(void *)&token)
CUresult cuInit(unsigned f) { assert(!f); return 0; }
CUresult cuDriverGetVersion(int *v) { *v = 12090; return 0; }
CUresult cuDeviceGet(CUdevice *d, int i) { assert(!i); *d = 2; return 0; }
CUresult cuDeviceGetName(char *out, int n, CUdevice d) { assert(d==2); snprintf(out,n,"mock"); return 0; }
CUresult cuDeviceGetUuid_v2(CUuuid *uuid, CUdevice d) { memset(uuid,d,sizeof(*uuid)); return 0; }
CUresult cuDeviceTotalMem(size_t *n, CUdevice d) { assert(d==2); *n=1<<20; return 0; }
CUresult cuDeviceGetAttribute(int *a, CUdevice_attribute attr, CUdevice d) {
    assert(d==2);
    *a = attr==CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR ? 8 :
         attr==CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR ? 6 : supported;
    return 0;
}
CUresult cuDevicePrimaryCtxRetain(CUcontext *c, CUdevice d) {
    assert(d==2); contexts++; *c=HANDLE(CUcontext); return 0;
}
CUresult cuDevicePrimaryCtxRelease(CUdevice d) {
    assert(d==2 && !pushed && !allocated && !streams && !events && !modules);
    contexts--; return 0;
}
CUresult cuCtxPushCurrent(CUcontext c) { assert(c && !pushed); pushed++; return 0; }
CUresult cuCtxPopCurrent(CUcontext *p) { assert(pushed==1); pushed--; *p=HANDLE(CUcontext); return 0; }
CUresult cuStreamCreate(CUstream *s, unsigned f) {
    assert(pushed && f==CU_STREAM_NON_BLOCKING); *s=HANDLE(CUstream); streams++; return 0;
}
CUresult cuStreamDestroy(CUstream s) { assert(pushed && s && !pending); streams--; return 0; }
CUresult cuStreamSynchronize(CUstream s) { assert(pushed && s); pending=0; drains++; return 0; }
CUresult cuMemGetInfo(size_t *a, size_t *t) { assert(pushed); *a=0; *t=1<<20; return 0; }
CUresult cuMemAllocManaged(CUdeviceptr *p, size_t n, unsigned f) {
    assert(pushed && f==CU_MEM_ATTACH_GLOBAL && n==4096);
    *p=(uintptr_t)calloc(1,n); allocated++; return 0;
}
CUresult cuMemFree(CUdeviceptr p) {
    assert(pushed && !pending); allocated--; free((void *)(uintptr_t)p); return 0;
}
CUresult cuModuleLoadData(CUmodule *m, const void *src) {
    assert(pushed && strcmp(src,"ptx")==0); *m=HANDLE(CUmodule); modules++; return 0;
}
CUresult cuModuleGetFunction(CUfunction *f, CUmodule m, const char *name) {
    assert(pushed && m && !strcmp(name,"aether_main")); *f=HANDLE(CUfunction); return 0;
}
CUresult cuModuleUnload(CUmodule m) { assert(pushed && m && !pending); modules--; return 0; }
CUresult cuEventCreate(CUevent *e, unsigned f) {
    assert(pushed && !f);
    if (events==1 && fail_event) return CUDA_ERROR_OUT_OF_MEMORY;
    *e=HANDLE(CUevent); events++; return 0;
}
CUresult cuEventDestroy(CUevent e) { assert(pushed && e && !pending); events--; return 0; }
CUresult cuEventRecord(CUevent e, CUstream s) {
    assert(pushed && e && s);
    return fail_record && pending ? CUDA_ERROR_INVALID_VALUE : CUDA_SUCCESS;
}
CUresult cuEventQuery(CUevent e) {
    assert(pushed && e);
    return pending ? CUDA_ERROR_NOT_READY : CUDA_SUCCESS;
}
CUresult cuEventSynchronize(CUevent e) {
    assert(pushed && e);
    if (fail_wait) return CUDA_ERROR_LAUNCH_FAILED;
    pending=0; return 0;
}
CUresult cuEventElapsedTime(float *ms, CUevent a, CUevent b) {
    assert(pushed && a && b && !pending); *ms=0.5f; return 0;
}
CUresult cuLaunchKernel(CUfunction f, unsigned x, unsigned y, unsigned z, unsigned dx,
                        unsigned dy, unsigned dz, unsigned bytes, CUstream s, void **args, void **extra) {
    assert(pushed && f && x==3 && y==1 && z==1 && dx==64 && dy==1 && dz==1 && !bytes && s && !extra);
    uint32_t *meta=(void *)(uintptr_t)*(CUdeviceptr *)args[1];
    assert(meta[0]==0 && meta[1]==7 && !meta[2]);
    if (++launches==fail_launch) return CUDA_ERROR_LAUNCH_FAILED;
    (*(uint32_t *)(uintptr_t)*(CUdeviceptr *)args[0])++;
    pending++;
    return 0;
}

int main(void) {
    const AetherGpuProviderV1 *g=aether_gpu_provider_v1();
    const AetherDeviceV1 *d=aether_device_v1();
    int32_t code;
    int64_t native;
    uint64_t charge, queue;
    supported=0;
    assert(!g->open(&code,&native) && code==AETHER_GPU_DEVICE && !contexts);
    supported=1;
    void *c=g->open(&code,&native);
    assert(c && !code && !pushed);
    AetherGpuCaps caps;
    g->caps(c,&caps);
    assert(caps.available_bytes==1 && caps.heap_bytes==(1<<20));
    assert(aether_gpu_metrics_v1(c,NULL,&queue) && !queue);
    assert(!g->buffer_new(c,28,4095,&charge,&code,&native) && !allocated && !charge && code==AETHER_GPU_BUDGET);
    void *b[2];
    for (unsigned i=0; i<2; ++i) {
        b[i]=g->buffer_new(c,28+i*4,4096,&charge,&code,&native);
        assert(b[i] && charge==4096);
    }
    uint32_t *word=g->buffer_contents(c,b[0]);
    assert(!d->compile(c,"ptx",4,2,&code,&native) && !modules);
    void *p=d->compile(c,"ptx",3,2,&code,&native);
    assert(p && !code && !pushed);
    fail_event=1;
    assert(!d->dispatch(c,p,b,2,3,4,&code,&native));
    assert(!events && !launches && code==AETHER_GPU_ALLOCATION);
    fail_event=0;
    fail_launch=2;
    assert(!d->dispatch(c,p,b,2,3,4,&code,&native));
    assert(drains==1 && !pending && !events && *word==1 && launches==2);
    assert(code==AETHER_GPU_EXECUTION && native==CUDA_ERROR_LAUNCH_FAILED);
    fail_launch=0;
    fail_record=1;
    assert(!d->dispatch(c,p,b,2,3,3,&code,&native));
    assert(drains==2 && !pending && !events && *word==4 && code==AETHER_GPU_EXECUTION);
    fail_record=0;
    void *e=d->dispatch(c,p,b,2,3,2,&code,&native);
    assert(e && !code && !pushed && g->event_status(c,e,&native)==AETHER_GPU_PENDING && !native);
    assert(g->event_wait(c,e,&native)==AETHER_GPU_COMPLETE && !native && *word==6);
    assert(aether_gpu_metrics_v1(c,e,&queue)==500000 && !queue);
    g->event_free(c,e);
    fail_wait=1;
    e=d->dispatch(c,p,b,2,3,1,&code,&native);
    assert(e && g->event_wait(c,e,&native)==AETHER_GPU_FAILED && native==CUDA_ERROR_LAUNCH_FAILED);
    assert(drains==3 && !pending && *word==7);
    g->event_free(c,e);
    d->release(c,p);
    for (unsigned i=0; i<2; ++i) g->buffer_free(c,b[i]);
    g->close(c);
    assert(!contexts && !pushed);
    puts("{\"mode\":\"mock-driver\",\"visible_effects\":7,\"fault_drains\":3,\"live_handles\":0}");
    return 0;
}
