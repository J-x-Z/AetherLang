// End-to-end Metal checks. The tests deliberately include an invalid program
// and a devicec fault, neither of which may prevent subsequent execution.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <IOSurface/IOSurface.h>
#include "gfx_metal.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "metal:%d failed %s\n", __LINE__, #expr); exit(1); } } while (0)
#define OK(call) do { int32_t rc = (call); if (rc) { fprintf(stderr, "metal:%d %s -> %d %s\n", __LINE__, #call, rc, ag_metal_strerror(rc)); exit(1); } } while (0)

enum { N = 73, WORDS = 4*N + 2 };
typedef struct {
    void *signal;
    ag_metal_frame *frame;
    int calls;
    ag_metal_timing result;
} Callback;
static void notify(void *user, const ag_metal_timing *timing) {
    Callback *cb = user;
    ++cb->calls;
    cb->result = *timing;
    if (cb->frame) {
        ag_metal_timing inner = {0};
        CHECK(ag_metal_poll(cb->frame, &inner) == timing->status);
        CHECK(inner.dispatches == timing->dispatches);
        CHECK(ag_metal_wait(cb->frame, &inner) == timing->status);
        if (timing->status == AG_METAL_FAULT)
            CHECK(strstr(ag_metal_frame_error(cb->frame), "dispatch 2"));
    }
    if (cb->signal) dispatch_semaphore_signal((__bridge dispatch_semaphore_t)cb->signal);
}

static NSData *load(const char *path) {
    NSData *source = [NSData dataWithContentsOfFile:[NSString stringWithUTF8String:path]];
    CHECK(source.length);
    return source;
}

static void check_surface(ag_metal_buffer *buffer) {
    NSDictionary *properties = @{(id)kIOSurfaceWidth:@16, (id)kIOSurfaceHeight:@4,
        (id)kIOSurfaceBytesPerElement:@4, (id)kIOSurfaceBytesPerRow:@64};
    IOSurfaceRef surface = IOSurfaceCreate((__bridge CFDictionaryRef)properties);
    CHECK(surface);
    uint32_t *words = ag_metal_contents(buffer);
    words[4] = 0x12345678;
    words[5] = 0xabcdefab;
    OK(ag_metal_to_surface(buffer, 16, surface, 32, 8));
    CHECK(!IOSurfaceLock(surface, kIOSurfaceLockReadOnly, NULL));
    CHECK(!memcmp((uint8_t *)IOSurfaceGetBaseAddress(surface) + 32, words + 4, 8));
    CHECK(!IOSurfaceUnlock(surface, kIOSurfaceLockReadOnly, NULL));
    words[4] = words[5] = 0;
    OK(ag_metal_from_surface(buffer, 16, surface, 32, 8));
    CHECK(words[4] == 0x12345678 && words[5] == 0xabcdefab);
    CHECK(ag_metal_to_surface(buffer, 0, surface, UINT64_MAX, 8) == AG_METAL_BOUNDS);
    CFRelease(surface);
}

int main(int argc, char **argv) {
    @autoreleasepool {
        CHECK(argc == 3 && ag_metal_abi() == AG_METAL_ABI);
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> queue = [device newCommandQueue];
        CHECK(device && queue);
        ag_metal_context *c = NULL;
        OK(ag_metal_open((__bridge void *)device, (__bridge void *)queue, 3, 2, &c));
        ag_metal_caps caps;
        OK(ag_metal_get_caps(c, &caps));
        CHECK(caps.registry_id == device.registryID && caps.max_group >= 256);
        CHECK(strlen(caps.fingerprint) == 64 && caps.max_frames == 2);
        ag_metal_buffer *b, *alias, *scratch;
        id<MTLBuffer> native = [device newBufferWithLength:WORDS*4 options:MTLResourceStorageModeShared];
        id<MTLBuffer> private = [device newBufferWithLength:256 options:MTLResourceStorageModePrivate];
        CHECK(ag_metal_import(c, (__bridge void *)private, &b) == AG_METAL_UNSUPPORTED && !b);
        OK(ag_metal_import(c, (__bridge void *)native, &b));
        OK(ag_metal_import(c, (__bridge void *)native, &alias));
        CHECK(ag_metal_native(b) == (__bridge void *)native && ag_metal_contents(b) == native.contents);
        CHECK(ag_metal_alloc(c, 1, &scratch) == AG_METAL_ARGUMENT && !scratch);
        CHECK(ag_metal_alloc(c, UINT64_MAX-3, &scratch) == AG_METAL_BOUNDS && !scratch);
        OK(ag_metal_alloc(c, N*4, &scratch));
        CHECK(ag_metal_length(scratch) == N*4);
        check_surface(scratch);
        uint32_t *words = native.contents;
        uint32_t p[AG_METAL_PARAMS] = {2}, constant = 19, partial[3] = {0};
        words[0] = words[WORDS-1] = 0xfeed;
        for (uint32_t i = 0; i < N; ++i) {
            words[1+i] = i*7;
            words[1+N+i] = i+11;
        }
        ag_metal_view src = {b, 1, N}, base = {b, 1+N, N};
        ag_metal_view dst = {b, 1+2*N, N}, result = {alias, 1+3*N, N}, tmp = {scratch, 0, N};
        NSData *simple = load(argv[1]), *tile = load(argv[2]);
        ag_metal_pipeline *plain, *hit, *special, *shared, *invalid;
        ag_metal_pipeline_info a, h, s, t;
        OK(ag_metal_prepare(c, simple.bytes, simple.length, AG_METAL_ASYNC, &plain));
        int32_t pending = ag_metal_pipeline_poll(plain, NULL);
        CHECK(pending == AG_METAL_PENDING || pending == AG_METAL_OK);
        OK(ag_metal_prepare(c, simple.bytes, simple.length, 0, &hit));
        OK(ag_metal_specialize(c, simple.bytes, simple.length, AG_METAL_ASYNC, &constant, 1, &special));
        constant = 0; // Asynchronous builds copy their inputs on entry.
        OK(ag_metal_prepare(c, tile.bytes, tile.length, 0, &shared));
        OK(ag_metal_pipeline_wait(plain, &a));
        OK(ag_metal_pipeline_poll(hit, &h));
        OK(ag_metal_pipeline_wait(special, &s));
        OK(ag_metal_pipeline_wait(shared, &t));
        CHECK(!strcmp(a.key,h.key) && strcmp(a.key,s.key) && a.execution_width && s.constants == 1);
        CHECK(!a.required_group && t.required_group == 64);
        ag_metal_release(hit);
        CHECK(ag_metal_prepare(c, "bad MSL", 7, 0, &invalid) == AG_METAL_COMPILE);
        CHECK(invalid && strlen(ag_metal_pipeline_error(invalid)));
        ag_metal_release(invalid); // Cache eviction does not invalidate the caller's handle.
        ag_metal_frame *f, *other, *overflow;
        OK(ag_metal_begin(c, &f));
        OK(ag_metal_begin(c, &other));
        CHECK(ag_metal_begin(c, &overflow) == AG_METAL_BUSY && !overflow);
        CHECK(ag_metal_submit(other, NULL, NULL) == AG_METAL_STATE);
        OK(ag_metal_dispatch(other, plain, p, src, base, tmp, N, 64));
        CHECK(!ag_metal_contents(scratch));
        ag_metal_release(other); // Cancelling a recording must also retire its leases.
        CHECK(ag_metal_contents(scratch));
        CHECK(ag_metal_poll(f, NULL) == AG_METAL_STATE);
        CHECK(ag_metal_dispatch(f, shared, p, src, base, tmp, N, 128) == AG_METAL_UNSUPPORTED);
        CHECK(ag_metal_dispatch(f, plain, p, src, base, (ag_metal_view){alias, N, 2}, N, 32) == AG_METAL_ALIAS);
        CHECK(ag_metal_dispatch(f, plain, p, src, base, (ag_metal_view){alias, UINT32_MAX, 2}, N, 32) == AG_METAL_BOUNDS);
        OK(ag_metal_dispatch(f, plain, p, src, base, dst, N, 32));
        p[0] = 4;
        OK(ag_metal_dispatch(f, special, p, src, base, tmp, N, 128));
        p[0] = 3;
        OK(ag_metal_dispatch(f, shared, p, dst, tmp, result, N, 64));
        p[0] = 200;
        CHECK(!ag_metal_contents(alias) && ag_metal_read(b, 0, partial, 4) == AG_METAL_BUSY);
        CHECK(ag_metal_write(scratch, 0, partial, 4) == AG_METAL_BUSY);
        Callback cb = {.frame = f};
        OK(ag_metal_submit(f, notify, &cb));
        CHECK(ag_metal_submit(f, NULL, NULL) == AG_METAL_STATE);
        ag_metal_timing timing;
        OK(ag_metal_wait(f, &timing));
        OK(ag_metal_poll(f, NULL));
        CHECK(cb.calls == 1 && cb.result.status == 0 && cb.result.dispatches == 3);
        CHECK(timing.parameter_bytes == 384 && timing.metadata_bytes == 96 && !timing.fault);
        CHECK(ag_metal_contents(b) && ag_metal_contents(scratch));
        for (uint32_t i = 0; i < N; ++i) {
            CHECK(words[dst.offset+i] == i*7/2-1);
            CHECK(((uint32_t *)ag_metal_contents(scratch))[i] == i*7/4+19);
            CHECK(words[result.offset+i] == (i*7/2-1) + (i*7/4+19) + 3);
        }
        CHECK(words[0] == 0xfeed && words[WORDS-1] == 0xfeed);
        OK(ag_metal_read(b, (result.offset+5)*4, partial, sizeof partial));
        CHECK(!memcmp(partial, words+result.offset+5, sizeof partial));
        CHECK(ag_metal_read(b, UINT64_MAX-1, partial, 4) == AG_METAL_BOUNDS);
        ag_metal_release(f);

        // The second dispatch faults even though the last one is valid.
        OK(ag_metal_begin(c, &f));
        OK(ag_metal_dispatch(f, plain, p, src, base, dst, N, 256));
        OK(ag_metal_dispatch(f, special, p, (ag_metal_view){b, 1, 1}, base, tmp, N, 32));
        OK(ag_metal_dispatch(f, plain, p, src, base, result, N, 32));
        Callback fault_cb = {.frame = f};
        OK(ag_metal_submit(f, notify, &fault_cb));
        ag_metal_timing fault;
        CHECK(ag_metal_wait(f, &fault) == AG_METAL_FAULT && fault.fault == 1 && fault.fault_dispatch == 2);
        CHECK(fault_cb.calls == 1 && fault_cb.result.fault_dispatch == 2);
        CHECK(strstr(ag_metal_frame_error(f), "dispatch 2"));
        ag_metal_release(f);
        ag_metal_release(special);
        ag_metal_release(shared);
        ag_metal_release(alias);

        // Gate the actual host queue to make a pending observation deterministic.
        id<MTLSharedEvent> gate = [device newSharedEvent];
        id<MTLCommandBuffer> hold = [queue commandBuffer];
        [hold encodeWaitForEvent:gate value:1];
        [hold commit];
        dispatch_semaphore_t signal = dispatch_semaphore_create(0);
        Callback delayed = {.signal = (__bridge void *)signal};
        p[0] = 1;
        OK(ag_metal_begin(c, &f));
        OK(ag_metal_dispatch(f, plain, p, src, base, dst, N, 64));
        OK(ag_metal_submit(f, notify, &delayed));
        pending = ag_metal_poll(f, NULL);
        ag_metal_release(plain);
        ag_metal_release(f);
        ag_metal_release(scratch);
        ag_metal_release(b);
        gate.signaledValue = 1;
        CHECK(!dispatch_semaphore_wait(signal, dispatch_time(DISPATCH_TIME_NOW, 5*NSEC_PER_SEC)));
        CHECK(pending == AG_METAL_PENDING && delayed.calls == 1 && !delayed.result.status);
        for (uint32_t i = 0; i < N; ++i) CHECK(words[dst.offset+i] == i*7-1);

        ag_metal_stats stats;
        OK(ag_metal_get_stats(c, &stats));
        CHECK(stats.allocations == 1 && stats.imports == 2 && !stats.live_bytes && stats.metadata_allocations == 2);
        CHECK(stats.cache_hits == 1 && stats.cache_misses == 4 && stats.cache_evictions == 1);
        CHECK(stats.cache_entries == 3 && !stats.compiling && stats.compile_errors == 1);
        CHECK(stats.submissions == 3 && stats.completions == 3 && stats.dispatches == 7 && stats.failures == 1);
        CHECK(stats.parameter_bytes == 7*128 && stats.metadata_bytes == 7*32 && !stats.in_flight);
        CHECK(stats.read_bytes == 20 && stats.write_bytes == 8 && stats.backpressure == 1);
        NSDictionary *report = @{
            @"device":@(caps.name), @"registry_id":@(caps.registry_id), @"fingerprint":@(caps.fingerprint),
            @"unified":@(caps.unified), @"max_buffer_bytes":@(caps.max_buffer_bytes),
            @"execution_width":@(a.execution_width), @"max_group":@(a.max_group),
            @"default_key":@(a.key), @"special_key":@(s.key), @"shared_bytes":@(t.static_group_bytes),
            @"compile_ns":@(stats.compile_ns), @"cache_hits":@(stats.cache_hits), @"cache_misses":@(stats.cache_misses),
            @"evictions":@(stats.cache_evictions), @"expected_compile_errors":@(stats.compile_errors),
            @"submissions":@(stats.submissions), @"dispatches":@(stats.dispatches),
            @"expected_fault_dispatch":@(fault.fault_dispatch), @"partial_read_bytes":@(sizeof partial),
            @"iosurface_bytes_each_way":@8, @"parameter_bytes":@(stats.parameter_bytes),
            @"metadata_bytes":@(stats.metadata_bytes), @"metadata_allocations":@(stats.metadata_allocations),
            @"live_bytes_after_release":@(stats.live_bytes), @"peak_frames":@(stats.peak_frames),
            @"observed_pending":@YES, @"chain_gpu_ns":@(timing.gpu_ns), @"chain_queue_ns":@(timing.queue_ns),
            @"chain_elapsed_ns":@(timing.elapsed_ns), @"words_checked_per_view":@(N), @"status":@"passed"
        };
        NSData *json = [NSJSONSerialization dataWithJSONObject:report options:NSJSONWritingSortedKeys error:NULL];
        CHECK(json);
        fwrite(json.bytes, 1, json.length, stdout);
        putchar('\n');
        ag_metal_release(c);
    }
}
