// Metal execution of the four-view graphics variant of the devicec ABI.
// Built with ARC. Handles own Objective-C objects and can be dropped in any
// order. Only a command's completion handler retires its submitted leases.
#import "gfx_metal.h"
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <CommonCrypto/CommonDigest.h>
#include <sys/sysctl.h>
#include <time.h>

typedef struct { uint32_t fault, count[7]; } AGMeta;
_Static_assert(sizeof(AGMeta) == 32, "devicec metadata ABI");

@class AGMetalBuffer, AGMetalPipeline;
@interface AGMetalContext : NSObject {
@public
    id<MTLDevice> device;
    id<MTLCommandQueue> queue;
    ag_metal_caps caps;
    ag_metal_stats stats;
    dispatch_queue_t compiler;
    NSMutableDictionary<NSString *, AGMetalPipeline *> *cache;
    uint64_t tick;
    NSHashTable<AGMetalBuffer *> *buffers;
    NSMutableArray<id<MTLBuffer>> *freeMeta;
}
@end
@implementation AGMetalContext
@end

@interface AGMetalPipeline : NSObject {
@public
    __weak AGMetalContext *owner; // The context owns the cache.
    id<MTLComputePipelineState> state;
    dispatch_group_t ready;
    ag_metal_pipeline_info info;
    uint64_t used;
    char message[1024];
}
@end
@implementation AGMetalPipeline
@end

@interface AGMetalBuffer : NSObject {
@public
    AGMetalContext *owner;
    id<MTLBuffer> native;
    uint64_t length;
    uint32_t uses;
}
@end
@implementation AGMetalBuffer
- (void)dealloc {
    if (owner) {
        @synchronized (owner) { owner->stats.live_bytes -= length; }
    }
}
@end

@interface AGMetalFrame : NSObject {
@public
    AGMetalContext *owner;
    id<MTLCommandBuffer> command;
    id<MTLComputeCommandEncoder> encoder;
    id<MTLBuffer> meta;
    NSMutableArray<AGMetalBuffer *> *bindings;
    dispatch_group_t ready;
    ag_metal_timing timing;
    uint64_t submitTime;
    int32_t recordingError;
    BOOL reserved, submitted;
    char message[1024];
}
- (void)retire;
@end
@implementation AGMetalFrame
- (void)retire {
    if (!reserved) return;
    @synchronized (owner) {
        for (AGMetalBuffer *b in bindings) --b->uses;
        [bindings removeAllObjects];
        if (meta) [owner->freeMeta addObject:meta];
        meta = nil;
        --owner->stats.in_flight;
        reserved = NO;
    }
}
- (void)dealloc {
    [encoder endEncoding]; // Handles an abandoned recording.
    [self retire];
}
@end

#define AG_HANDLE(type, pointer) ((__bridge type *)(pointer))
#define AG_OWN(type, object) ((__bridge_retained type *)(object))

uint32_t ag_metal_abi(void) { return AG_METAL_ABI; }
void ag_metal_release(void *handle) {
    @autoreleasepool { if (handle) (void)CFBridgingRelease(handle); }
}
const char *ag_metal_strerror(int32_t status) {
    switch (status) {
        case AG_METAL_OK: return "completed";
        case AG_METAL_PENDING: return "pending";
        case AG_METAL_BUSY: return "resource busy";
        case AG_METAL_ARGUMENT: return "invalid argument or context";
        case AG_METAL_DEVICE: return "Metal device or queue unavailable";
        case AG_METAL_MEMORY: return "allocation failed";
        case AG_METAL_COMPILE: return "Metal pipeline compilation failed";
        case AG_METAL_BOUNDS: return "invalid range";
        case AG_METAL_ALIAS: return "overlapping bindings";
        case AG_METAL_STATE: return "invalid frame state";
        case AG_METAL_GPU: return "Metal command failed";
        case AG_METAL_FAULT: return "devicec kernel fault";
        case AG_METAL_UNSUPPORTED: return "unsupported resource or configuration";
        default: return "unknown Metal status";
    }
}

static uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static void finish_digest(CC_SHA256_CTX *hash, char result[65]) {
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(digest, hash);
    static const char hex[] = "0123456789abcdef";
    for (size_t i = 0; i < sizeof digest; ++i) {
        result[2*i] = hex[digest[i] >> 4];
        result[2*i+1] = hex[digest[i] & 15];
    }
    result[64] = 0;
}

static void identify(AGMetalContext *ctx) {
    id<MTLDevice> device = ctx->device;
    ag_metal_caps *caps = &ctx->caps;
    caps->registry_id = device.registryID;
    caps->max_buffer_bytes = device.maxBufferLength;
    caps->unified = device.hasUnifiedMemory;
    caps->max_group = (uint32_t)device.maxThreadsPerThreadgroup.width;
    caps->max_group_memory = (uint32_t)device.maxThreadgroupMemoryLength;
    strlcpy(caps->name, device.name.UTF8String ?: "", sizeof caps->name);
    char build[128] = {0};
    size_t size = sizeof build;
    if (sysctlbyname("kern.osversion", build, &size, NULL, 0) != 0)
        strlcpy(build, NSProcessInfo.processInfo.operatingSystemVersionString.UTF8String, sizeof build);
    // MAC OS ships the compiler and device driver. Version the entry layout,
    // precision policy and host SDK along with the system build and registry ID.
    const uint64_t shape[] = {AG_METAL_ABI, __MAC_OS_X_VERSION_MAX_ALLOWED,
        caps->registry_id, caps->max_buffer_bytes, caps->unified, caps->max_group,
        caps->max_group_memory, AG_METAL_PARAMS};
    CC_SHA256_CTX hash;
    CC_SHA256_Init(&hash);
    const char policy[] = "metal/safe/devicec/aether_main/3R1W-u32/meta32/v1";
    CC_SHA256_Update(&hash, policy, sizeof policy);
    CC_SHA256_Update(&hash, shape, sizeof shape);
    CC_SHA256_Update(&hash, caps->name, sizeof caps->name);
    CC_SHA256_Update(&hash, build, sizeof build);
    finish_digest(&hash, caps->fingerprint);
}

int32_t ag_metal_open(void *device, void *queue, uint32_t cache_capacity,
                      uint32_t max_frames, ag_metal_context **out) {
    if (!out) return AG_METAL_ARGUMENT;
    *out = NULL;
    if (!cache_capacity || cache_capacity > 256 || !max_frames || max_frames > 64)
        return AG_METAL_ARGUMENT;
    @autoreleasepool {
        id<MTLCommandQueue> q = (__bridge id<MTLCommandQueue>)queue;
        id<MTLDevice> dev = (__bridge id<MTLDevice>)device;
        if ((q && ![q conformsToProtocol:@protocol(MTLCommandQueue)]) ||
            (dev && ![dev conformsToProtocol:@protocol(MTLDevice)])) return AG_METAL_ARGUMENT;
        if (!dev) dev = q ? q.device : MTLCreateSystemDefaultDevice();
        if (!dev) return AG_METAL_DEVICE;
        if (q && q.device != dev) return AG_METAL_ARGUMENT;
        if (!q) q = [dev newCommandQueueWithMaxCommandBufferCount:max_frames];
        if (!q) return AG_METAL_DEVICE;
        AGMetalContext *ctx = [AGMetalContext new];
        ctx->device = dev;
        ctx->queue = q;
        ctx->caps.cache_capacity = cache_capacity;
        ctx->caps.max_frames = max_frames;
        ctx->compiler = dispatch_queue_create("org.aetherlang.gfx.metal.compile",
            dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0));
        ctx->cache = [NSMutableDictionary new];
        ctx->buffers = [NSHashTable weakObjectsHashTable];
        ctx->freeMeta = [NSMutableArray new];
        identify(ctx);
        *out = AG_OWN(ag_metal_context, ctx);
        return AG_METAL_OK;
    }
}

int32_t ag_metal_get_caps(ag_metal_context *c, ag_metal_caps *out) {
    if (!c || !out) return AG_METAL_ARGUMENT;
    AGMetalContext *ctx = AG_HANDLE(AGMetalContext, c);
    *out = ctx->caps;
    out->allocated_bytes = ctx->device.currentAllocatedSize;
    out->recommended_bytes = ctx->device.recommendedMaxWorkingSetSize;
    out->headroom_bytes = out->recommended_bytes > out->allocated_bytes
        ? out->recommended_bytes - out->allocated_bytes : 0;
    return AG_METAL_OK;
}
int32_t ag_metal_get_stats(ag_metal_context *c, ag_metal_stats *out) {
    if (!c || !out) return AG_METAL_ARGUMENT;
    AGMetalContext *ctx = AG_HANDLE(AGMetalContext, c);
    @synchronized (ctx) { *out = ctx->stats; }
    return AG_METAL_OK;
}

static void compile_kernel(AGMetalContext *ctx, AGMetalPipeline *kernel,
                           NSData *source, NSData *constants) {
    uint64_t start = now_ns();
    NSString *text = [[NSString alloc] initWithData:source encoding:NSUTF8StringEncoding];
    MTLCompileOptions *options = [MTLCompileOptions new];
#if __MAC_OS_X_VERSION_MAX_ALLOWED >= 150000
    if (@available(macOS 15.0, *)) options.mathMode = MTLMathModeSafe;
    else
#endif
    {
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        options.fastMathEnabled = NO;
#pragma clang diagnostic pop
    }
    NSError *error = nil;
    id<MTLLibrary> library = text ? [ctx->device newLibraryWithSource:text options:options error:&error] : nil;
    id<MTLFunction> function = [library newFunctionWithName:@"aether_main"];
    // Even an all-default variant needs a specialized function. Passing a
    // function template to newComputePipelineState would abort validation.
    if (function && (function.functionConstantsDictionary.count || kernel->info.constants)) {
        MTLFunctionConstantValues *values = [MTLFunctionConstantValues new];
        if (kernel->info.constants)
            [values setConstantValues:constants.bytes type:MTLDataTypeUInt
                             withRange:NSMakeRange(0, kernel->info.constants)];
        function = [library newFunctionWithName:@"aether_main" constantValues:values error:&error];
    }
    if (function)
        kernel->state = [ctx->device newComputePipelineStateWithFunction:function error:&error];
    if (kernel->state) {
        kernel->info.execution_width = (uint32_t)kernel->state.threadExecutionWidth;
        kernel->info.max_group = (uint32_t)kernel->state.maxTotalThreadsPerThreadgroup;
        kernel->info.static_group_bytes = kernel->state.staticThreadgroupMemoryLength;
        // SharedU32 / SharedF32 in devicec use one element per lane in a 64-wide tile.
        if (kernel->info.static_group_bytes || [text containsString:@"threadgroup_barrier("])
            kernel->info.required_group = 64;
    } else {
        strlcpy(kernel->message, error.localizedDescription.UTF8String ?:
                "invalid UTF-8 MSL or missing aether_main", sizeof kernel->message);
    }
    kernel->info.compile_ns = now_ns() - start;
    @synchronized (ctx) {
        ctx->stats.compile_ns += kernel->info.compile_ns;
        if (!kernel->state) ++ctx->stats.compile_errors;
        --ctx->stats.compiling;
        dispatch_group_leave(kernel->ready);
    }
}

// Do not evict a build in progress: coalesce identical requests and bound
// queued source memory by returning BUSY when every cache slot is compiling.
static BOOL make_cache_room(AGMetalContext *ctx) {
    if (ctx->cache.count < ctx->caps.cache_capacity) return YES;
    NSString *victim = nil;
    uint64_t oldest = UINT64_MAX;
    for (NSString *key in ctx->cache) {
        AGMetalPipeline *p = ctx->cache[key];
        if (p->used < oldest && !dispatch_group_wait(p->ready, DISPATCH_TIME_NOW)) {
            victim = key;
            oldest = p->used;
        }
    }
    if (!victim) return NO;
    [ctx->cache removeObjectForKey:victim];
    ++ctx->stats.cache_evictions;
    return YES;
}

int32_t ag_metal_specialize(ag_metal_context *c, const void *msl, uint64_t bytes,
                            uint32_t flags, const uint32_t *values, uint32_t count,
                            ag_metal_pipeline **out) {
    if (!out) return AG_METAL_ARGUMENT;
    *out = NULL;
    if (!c || !msl || !bytes || bytes > 16u*1024u*1024u || (flags & ~(AG_METAL_ASYNC | AG_METAL_GROUP64))
        || count > AG_METAL_MAX_CONSTANTS || (count && !values)) return AG_METAL_ARGUMENT;
    @autoreleasepool {
        AGMetalContext *ctx = AG_HANDLE(AGMetalContext, c);
        CC_SHA256_CTX hash;
        CC_SHA256_Init(&hash);
        const uint32_t policy[] = {flags & AG_METAL_GROUP64, count};
        CC_SHA256_Update(&hash, ctx->caps.fingerprint, 64);
        CC_SHA256_Update(&hash, policy, sizeof policy);
        if (count) CC_SHA256_Update(&hash, values, count*sizeof *values);
        CC_SHA256_Update(&hash, msl, (CC_LONG)bytes);
        char digest[65];
        finish_digest(&hash, digest);
        NSString *key = [NSString stringWithUTF8String:digest];
        AGMetalPipeline *kernel;
        @synchronized (ctx) {
            kernel = ctx->cache[key];
            if (kernel) {
                ++ctx->stats.cache_hits;
            } else {
                if (!make_cache_room(ctx)) return AG_METAL_BUSY;
                kernel = [AGMetalPipeline new];
                kernel->owner = ctx;
                kernel->info.constants = count;
                kernel->info.required_group = (flags & AG_METAL_GROUP64) ? 64 : 0;
                memcpy(kernel->info.key, digest, sizeof digest);
                kernel->ready = dispatch_group_create();
                dispatch_group_enter(kernel->ready);
                ctx->cache[key] = kernel;
                ++ctx->stats.cache_misses;
                ++ctx->stats.compiling;
                ctx->stats.cache_entries = (uint32_t)ctx->cache.count;
                NSData *source = [NSData dataWithBytes:msl length:(NSUInteger)bytes];
                NSData *constants = count ? [NSData dataWithBytes:values length:count*sizeof *values] : nil;
                dispatch_async(ctx->compiler, ^{
                    @autoreleasepool { compile_kernel(ctx, kernel, source, constants); }
                });
            }
            kernel->used = ++ctx->tick;
        }
        *out = AG_OWN(ag_metal_pipeline, kernel);
        return (flags & AG_METAL_ASYNC) ? AG_METAL_OK : ag_metal_pipeline_wait(*out, NULL);
    }
}

int32_t ag_metal_prepare(ag_metal_context *c, const void *msl, uint64_t bytes,
                         uint32_t flags, ag_metal_pipeline **out) {
    return ag_metal_specialize(c, msl, bytes, flags, NULL, 0, out);
}

static int32_t pipeline_result(ag_metal_pipeline *k, ag_metal_pipeline_info *out, dispatch_time_t until) {
    if (!k) return AG_METAL_ARGUMENT;
    AGMetalPipeline *kernel = AG_HANDLE(AGMetalPipeline, k);
    if (dispatch_group_wait(kernel->ready, until)) return AG_METAL_PENDING;
    if (out) *out = kernel->info;
    return kernel->state ? AG_METAL_OK : AG_METAL_COMPILE;
}
int32_t ag_metal_pipeline_poll(ag_metal_pipeline *k, ag_metal_pipeline_info *out) {
    return pipeline_result(k, out, DISPATCH_TIME_NOW);
}
int32_t ag_metal_pipeline_wait(ag_metal_pipeline *k, ag_metal_pipeline_info *out) {
    return pipeline_result(k, out, DISPATCH_TIME_FOREVER);
}
const char *ag_metal_pipeline_error(ag_metal_pipeline *k) {
    int32_t status = ag_metal_pipeline_poll(k, NULL);
    return status == AG_METAL_COMPILE ? AG_HANDLE(AGMetalPipeline, k)->message : ag_metal_strerror(status);
}

static BOOL overlaps(uintptr_t a, uint64_t n, uintptr_t b, uint64_t m) {
    return a <= b ? b - a < n : a - b < m;
}

// One lease counter per physical buffer in this context, including repeat
// imports. Refuse distinct no-copy Metal objects with aliased host backing.
static int32_t register_buffer(AGMetalContext *ctx, id<MTLBuffer> native,
                               BOOL imported, ag_metal_buffer **out) {
    if (native.device != ctx->device) return AG_METAL_ARGUMENT;
    if (native.storageMode != MTLStorageModeShared ||
        native.hazardTrackingMode != MTLHazardTrackingModeTracked ||
        !native.contents || ((uintptr_t)native.contents & 3) || !native.length ||
        (native.length & 3)) return AG_METAL_UNSUPPORTED;
    @synchronized (ctx) {
        for (AGMetalBuffer *known in ctx->buffers) {
            if (known->native == native) {
                ++ctx->stats.imports;
                *out = AG_OWN(ag_metal_buffer, known);
                return AG_METAL_OK;
            }
            if (overlaps((uintptr_t)known->native.contents, known->length,
                         (uintptr_t)native.contents, native.length)) return AG_METAL_ALIAS;
        }
        AGMetalBuffer *buffer = [AGMetalBuffer new];
        buffer->native = native;
        buffer->length = native.length;
        buffer->owner = ctx;
        [ctx->buffers addObject:buffer];
        if (imported) ++ctx->stats.imports;
        else ++ctx->stats.allocations;
        ctx->stats.live_bytes += buffer->length;
        ctx->stats.peak_bytes = MAX(ctx->stats.peak_bytes, ctx->stats.live_bytes);
        *out = AG_OWN(ag_metal_buffer, buffer);
        return AG_METAL_OK;
    }
}

int32_t ag_metal_alloc(ag_metal_context *c, uint64_t bytes, ag_metal_buffer **out) {
    if (!out) return AG_METAL_ARGUMENT;
    *out = NULL;
    if (!c || !bytes || (bytes & 3)) return AG_METAL_ARGUMENT;
    @autoreleasepool {
        AGMetalContext *ctx = AG_HANDLE(AGMetalContext, c);
        if (bytes > ctx->caps.max_buffer_bytes) return AG_METAL_BOUNDS;
        id<MTLBuffer> native = [ctx->device newBufferWithLength:(NSUInteger)bytes
                                                       options:MTLResourceStorageModeShared];
        return native ? register_buffer(ctx, native, NO, out) : AG_METAL_MEMORY;
    }
}
int32_t ag_metal_import(ag_metal_context *c, void *mtl_buffer, ag_metal_buffer **out) {
    if (!out) return AG_METAL_ARGUMENT;
    *out = NULL;
    if (!c || !mtl_buffer) return AG_METAL_ARGUMENT;
    @autoreleasepool {
        id<MTLBuffer> native = (__bridge id<MTLBuffer>)mtl_buffer;
        if (![native conformsToProtocol:@protocol(MTLBuffer)]) return AG_METAL_ARGUMENT;
        return register_buffer(AG_HANDLE(AGMetalContext, c), native, YES, out);
    }
}
void *ag_metal_native(ag_metal_buffer *b) {
    return b ? (__bridge void *)AG_HANDLE(AGMetalBuffer, b)->native : NULL;
}
void *ag_metal_contents(ag_metal_buffer *b) {
    if (!b) return NULL;
    AGMetalBuffer *buffer = AG_HANDLE(AGMetalBuffer, b);
    @synchronized (buffer->owner) { return buffer->uses ? NULL : buffer->native.contents; }
}
uint64_t ag_metal_length(ag_metal_buffer *b) {
    return b ? AG_HANDLE(AGMetalBuffer, b)->length : 0;
}

static int32_t copy_range(ag_metal_buffer *b, uint64_t offset, void *memory,
                          uint64_t bytes, BOOL write) {
    if (!b || !memory || !bytes) return AG_METAL_ARGUMENT;
    AGMetalBuffer *buffer = AG_HANDLE(AGMetalBuffer, b);
    if (offset > buffer->length || bytes > buffer->length - offset) return AG_METAL_BOUNDS;
    @synchronized (buffer->owner) {
        if (buffer->uses) return AG_METAL_BUSY;
        ag_metal_stats *stats = &buffer->owner->stats;
        uint8_t *start = (uint8_t *)buffer->native.contents + offset;
        if (write) {
            memmove(start, memory, bytes);
            ++stats->writes;
            stats->write_bytes += bytes;
        } else {
            memmove(memory, start, bytes);
            ++stats->reads;
            stats->read_bytes += bytes;
        }
        return AG_METAL_OK;
    }
}
int32_t ag_metal_read(ag_metal_buffer *b, uint64_t offset, void *dst, uint64_t bytes) {
    return copy_range(b, offset, dst, bytes, NO);
}
int32_t ag_metal_write(ag_metal_buffer *b, uint64_t offset, const void *src, uint64_t bytes) {
    return copy_range(b, offset, (void *)src, bytes, YES);
}

int32_t ag_metal_begin(ag_metal_context *c, ag_metal_frame **out) {
    if (!out) return AG_METAL_ARGUMENT;
    *out = NULL;
    if (!c) return AG_METAL_ARGUMENT;
    @autoreleasepool {
        AGMetalContext *ctx = AG_HANDLE(AGMetalContext, c);
        AGMetalFrame *frame = [AGMetalFrame new];
        frame->owner = ctx;
        @synchronized (ctx) {
            if (ctx->stats.in_flight >= ctx->caps.max_frames) {
                ++ctx->stats.backpressure;
                return AG_METAL_BUSY;
            }
            frame->reserved = YES;
            ++ctx->stats.in_flight;
            ctx->stats.peak_frames = MAX(ctx->stats.peak_frames, ctx->stats.in_flight);
            frame->meta = ctx->freeMeta.lastObject;
            if (frame->meta) [ctx->freeMeta removeLastObject];
        }
        if (!frame->meta) {
            frame->meta = [ctx->device newBufferWithLength:AG_METAL_MAX_DISPATCHES*sizeof(AGMeta)
                                                   options:MTLResourceStorageModeShared];
            if (!frame->meta) return AG_METAL_MEMORY;
            @synchronized (ctx) { ++ctx->stats.metadata_allocations; }
        }
        frame->bindings = [NSMutableArray new];
        frame->ready = dispatch_group_create();
        frame->command = [ctx->queue commandBuffer];
        frame->encoder = [frame->command computeCommandEncoderWithDispatchType:MTLDispatchTypeSerial];
        if (!frame->encoder) return AG_METAL_DEVICE;
        *out = AG_OWN(ag_metal_frame, frame);
        return AG_METAL_OK;
    }
}

int32_t ag_metal_buffer_barrier(ag_metal_frame *f) {
    if (!f) return AG_METAL_ARGUMENT;
    @autoreleasepool {
        AGMetalFrame *frame = AG_HANDLE(AGMetalFrame, f);
        if (frame->submitted) return AG_METAL_STATE;
        if (frame->recordingError) return frame->recordingError;
        // Metal ignores memoryBarrierWithScope: on serial compute encoders.
        // End this pass instead. All resources are directly bound and tracked,
        // so the next pass observes RAW, WAR and WAW dependencies. Keep the
        // same command, buffer leases and per-dispatch metadata until completion.
        if (frame->timing.dispatches && frame->encoder) {
            [frame->encoder endEncoding];
            frame->encoder = nil;
        }
        return AG_METAL_OK;
    }
}

static int32_t validate_view(AGMetalContext *ctx, ag_metal_view view) {
    AGMetalBuffer *b = AG_HANDLE(AGMetalBuffer, view.buffer);
    if (!b || b->owner != ctx) return AG_METAL_ARGUMENT;
    if (!view.count || (uint64_t)view.offset + view.count > b->length/sizeof(uint32_t))
        return AG_METAL_BOUNDS;
    return AG_METAL_OK;
}

int32_t ag_metal_dispatch(ag_metal_frame *f, ag_metal_pipeline *k,
                          const uint32_t params[AG_METAL_PARAMS],
                          ag_metal_view src, ag_metal_view base, ag_metal_view out,
                          uint32_t pixels, uint32_t group) {
    if (!f || !k || !params || !pixels || (group != 32 && group != 64 && group != 128 && group != 256))
        return AG_METAL_ARGUMENT;
    @autoreleasepool {
        AGMetalFrame *frame = AG_HANDLE(AGMetalFrame, f);
        AGMetalContext *ctx = frame->owner;
        AGMetalPipeline *kernel = AG_HANDLE(AGMetalPipeline, k);
        if (frame->submitted) return AG_METAL_STATE;
        if (frame->recordingError) return frame->recordingError;
        if (kernel->owner != ctx) return AG_METAL_ARGUMENT;
        int32_t status = ag_metal_pipeline_poll(k, NULL);
        if (status) return status;
        if (group > kernel->info.max_group || (kernel->info.required_group && group != kernel->info.required_group))
            return AG_METAL_UNSUPPORTED;
        uint32_t index = frame->timing.dispatches;
        if (index >= AG_METAL_MAX_DISPATCHES) return AG_METAL_BOUNDS;
        ag_metal_view views[] = {src, base, out};
        for (unsigned i = 0; i < 3; ++i) {
            status = validate_view(ctx, views[i]);
            if (status) return status;
            if (i < 2 && views[i].buffer == out.buffer &&
                overlaps(views[i].offset, views[i].count, out.offset, out.count)) return AG_METAL_ALIAS;
        }
        // Allocate only for a validated dispatch, at most one pass per
        // dispatch. Never submit a truncated frame if encoder creation fails.
        if (!frame->encoder) {
            frame->encoder = [frame->command computeCommandEncoderWithDispatchType:MTLDispatchTypeSerial];
            if (!frame->encoder) {
                frame->recordingError = AG_METAL_DEVICE;
                return frame->recordingError;
            }
        }
        @synchronized (ctx) {
            for (unsigned i = 0; i < 3; ++i) {
                AGMetalBuffer *b = AG_HANDLE(AGMetalBuffer, views[i].buffer);
                ++b->uses;
                [frame->bindings addObject:b];
            }
        }
        AGMeta *meta = frame->meta.contents;
        meta[index] = (AGMeta){0, {AG_METAL_PARAMS, src.count, base.count, out.count}};
        id<MTLComputeCommandEncoder> enc = frame->encoder;
        [enc setComputePipelineState:kernel->state];
        [enc setBytes:params length:AG_METAL_PARAMS*sizeof(*params) atIndex:0];
        for (unsigned i = 0; i < 3; ++i) {
            AGMetalBuffer *b = AG_HANDLE(AGMetalBuffer, views[i].buffer);
            [enc setBuffer:b->native offset:views[i].offset*sizeof(uint32_t) atIndex:i+1];
        }
        [enc setBuffer:frame->meta offset:index*sizeof(AGMeta) atIndex:4];
        NSUInteger groups = ((NSUInteger)pixels + group - 1)/group;
        [enc dispatchThreadgroups:MTLSizeMake(groups, 1, 1) threadsPerThreadgroup:MTLSizeMake(group, 1, 1)];
        ++frame->timing.dispatches;
        frame->timing.parameter_bytes += AG_METAL_PARAMS*sizeof(*params);
        frame->timing.metadata_bytes += sizeof(AGMeta);
        return AG_METAL_OK;
    }
}

static void complete(AGMetalFrame *frame, id<MTLCommandBuffer> command) {
    ag_metal_timing *time = &frame->timing;
    time->elapsed_ns = now_ns() - frame->submitTime;
    double start = command.GPUStartTime, end = command.GPUEndTime;
    if (start > 0 && end > start) {
        time->gpu_ns = (uint64_t)((end - start)*1e9);
        uint64_t started = (uint64_t)(start*1e9);
        if (started > frame->submitTime) time->queue_ns = started - frame->submitTime;
    }
    if (command.status != MTLCommandBufferStatusCompleted) {
        time->status = AG_METAL_GPU;
        time->native_error = command.error.code;
        strlcpy(frame->message, command.error.localizedDescription.UTF8String ?:
                "Metal command failed", sizeof frame->message);
    } else {
        time->status = AG_METAL_OK;
        const AGMeta *records = frame->meta.contents;
        for (uint32_t i = 0; i < time->dispatches; ++i) {
            if (records[i].fault && !time->fault) {
                time->fault = records[i].fault;
                time->fault_dispatch = i + 1;
                time->status = AG_METAL_FAULT;
                snprintf(frame->message, sizeof frame->message, "devicec fault %u in dispatch %u",
                         time->fault, time->fault_dispatch);
            }
        }
    }
    @synchronized (frame->owner) {
        ag_metal_stats *stats = &frame->owner->stats;
        ++stats->completions;
        if (time->status) ++stats->failures;
        stats->gpu_ns += time->gpu_ns;
        stats->queue_ns += time->queue_ns;
        [frame retire];
    }
}

// A callback observes a completed result, but the outer wait must also
// guarantee that user storage is no longer in use. Do not signal it early.
static _Thread_local ag_metal_frame *notifying;

int32_t ag_metal_submit(ag_metal_frame *f, ag_metal_callback callback, void *user) {
    if (!f) return AG_METAL_ARGUMENT;
    @autoreleasepool {
        AGMetalFrame *frame = AG_HANDLE(AGMetalFrame, f);
        if (frame->submitted || !frame->timing.dispatches) return AG_METAL_STATE;
        if (frame->recordingError) return frame->recordingError;
        [frame->encoder endEncoding];
        frame->encoder = nil;
        id<MTLCommandBuffer> command = frame->command;
        frame->command = nil; // The command retains the completion block, which owns frame.
        dispatch_group_enter(frame->ready);
        frame->submitted = YES;
        [command addCompletedHandler:^(id<MTLCommandBuffer> done) {
            @autoreleasepool {
                complete(frame, done);
                if (callback) {
                    ag_metal_frame *previous = notifying;
                    notifying = f;
                    callback(user, &frame->timing);
                    notifying = previous;
                }
                dispatch_group_leave(frame->ready);
            }
        }];
        @synchronized (frame->owner) {
            ag_metal_stats *stats = &frame->owner->stats;
            ++stats->submissions;
            stats->dispatches += frame->timing.dispatches;
            stats->parameter_bytes += frame->timing.parameter_bytes;
            stats->metadata_bytes += frame->timing.metadata_bytes;
        }
        frame->submitTime = now_ns();
        [command commit];
        return AG_METAL_OK;
    }
}

static int32_t frame_result(ag_metal_frame *f, ag_metal_timing *out, dispatch_time_t until) {
    if (!f) return AG_METAL_ARGUMENT;
    AGMetalFrame *frame = AG_HANDLE(AGMetalFrame, f);
    if (!frame->submitted) return frame->recordingError ? frame->recordingError : AG_METAL_STATE;
    if (notifying != f && dispatch_group_wait(frame->ready, until)) return AG_METAL_PENDING;
    if (out) *out = frame->timing;
    return frame->timing.status;
}
int32_t ag_metal_poll(ag_metal_frame *f, ag_metal_timing *out) {
    return frame_result(f, out, DISPATCH_TIME_NOW);
}
int32_t ag_metal_wait(ag_metal_frame *f, ag_metal_timing *out) {
    return frame_result(f, out, DISPATCH_TIME_FOREVER);
}
const char *ag_metal_frame_error(ag_metal_frame *f) {
    int32_t status = ag_metal_poll(f, NULL);
    if (status == AG_METAL_GPU || status == AG_METAL_FAULT) return AG_HANDLE(AGMetalFrame, f)->message;
    return ag_metal_strerror(status);
}
