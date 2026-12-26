// Encode one fused graphics plan into the host's Metal command stream.
#import "gfx_present.h"
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#include <TargetConditionals.h>
#include <stdio.h>
#include <string.h>

typedef struct { uint32_t fault, n[7]; } AGPassMeta;
_Static_assert(sizeof(AGPassMeta)==32, "devicec AdMeta");

@interface AGPassOwner : NSObject {
@public
    id<MTLDevice> device;
    id<MTLLibrary> library;
    id<MTLFunction> vertex;
    id<MTLRenderPipelineState> generic[2], warm[2];
    uint32_t keys[2][4], formats, capacity;
    BOOL hasPoint, point[2];
    id<MTLBuffer> records[AG_PRESENT_MAX_SLOTS];
    MTLRenderPassDescriptor *pass;
    MTLRenderPassColorAttachmentDescriptor *color;
    uint64_t busy;
}
@end
@implementation AGPassOwner
@end

// The command retains the completion block and thus this receipt, never the
// reverse. Abandoning an uncommitted command and its ticket also frees the slot.
@interface AGPassReceipt : NSObject {
@public
    AGPassOwner *owner;
    uint32_t slot;
    AGPresentResult result;
    BOOL pointwise;
}
- (void)retire;
@end
@implementation AGPassReceipt
- (void)retire {
    if (owner) {
        @synchronized (owner) { owner->busy &= ~(UINT64_C(1) << slot); }
        owner = nil;
    }
}
- (void)dealloc { [self retire]; }
@end

static _Thread_local char diagnostic[1024];
uint32_t ag_present_abi(void) { return AG_PRESENT_ABI; }
const char *ag_present_error(void) { return diagnostic; }
void ag_present_release(void *handle) {
    @autoreleasepool { if (handle) (void)CFBridgingRelease(handle); }
}

static void diagnose(NSError *error) {
    const char *msg = error.localizedDescription.UTF8String;
    snprintf(diagnostic, sizeof diagnostic, "%s", msg ? msg : "Missing Metal render entry point");
}

static id<MTLRenderPipelineState> pipeline(AGPassOwner *p, unsigned index, const uint32_t *key, BOOL point) {
    MTLFunctionConstantValues *constants = [MTLFunctionConstantValues new];
    if (point) {
        uint32_t layout[2]={key[3],key[2]==2};
        [constants setConstantValues:layout type:MTLDataTypeUInt withRange:NSMakeRange(32,2)];
        [constants setConstantValue:key type:MTLDataTypeUInt atIndex:64];
    } else if (key) [constants setConstantValues:key type:MTLDataTypeUInt withRange:NSMakeRange(0,3)];
    NSError *error = nil;
    id<MTLFunction> fragment = [p->library newFunctionWithName:(point ? @"ag_point_v1" : @"ag_fragment")
                                               constantValues:constants error:&error];
    if (!fragment) { diagnose(error); return nil; }
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = p->vertex;
    d.fragmentFunction = fragment;
    d.colorAttachments[0].pixelFormat = index ? MTLPixelFormatBGRA8Unorm : MTLPixelFormatRGBA8Unorm;
    id<MTLRenderPipelineState> state = [p->device newRenderPipelineStateWithDescriptor:d error:&error];
    if (!state) diagnose(error);
    return state;
}

int32_t ag_present_new(void *device, const void *msl, uint64_t bytes, uint32_t slots,
                       AGPresent **out) {
    diagnostic[0] = 0;
    if (!out) return AG_INVALID;
    *out = NULL;
    if (!device || !msl || !bytes || bytes > (1u<<20) || !slots ||
        slots > AG_PRESENT_MAX_SLOTS) return AG_INVALID;
    @autoreleasepool {
        id<MTLDevice> native = (__bridge id<MTLDevice>)device;
        if (![native conformsToProtocol:@protocol(MTLDevice)]) return AG_INVALID;
        AGPassOwner *p = [AGPassOwner new];
        if (!p) return AG_OOM;
        p->device = native;
        NSString *source = [[NSString alloc] initWithBytes:msl length:bytes encoding:NSUTF8StringEncoding];
        if (!source) return AG_FORMAT;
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
        p->library = [native newLibraryWithSource:source options:options error:&error];
        p->vertex = [p->library newFunctionWithName:@"ag_vertex"];
        if (!p->vertex) { diagnose(error); return AG_NATIVE; }
        p->hasPoint = [p->library.functionNames containsObject:@"ag_point_v1"];
        for (unsigned i=0; i<2; i++) {
            p->generic[i] = pipeline(p, i, NULL, NO);
            if (p->generic[i]) p->formats |= 1u<<i;
        }
        if (!p->formats) return AG_UNAVAILABLE;
        // One host encoding owner. The command takes a snapshot at encoder
        // creation. Never retain its drawable in the reusable descriptor.
        p->pass = [MTLRenderPassDescriptor renderPassDescriptor];
        p->color = p->pass.colorAttachments[0];
        if (!p->color) return AG_OOM;
        p->color.storeAction = MTLStoreActionStore;
        p->capacity = slots;
        for (uint32_t i=0; i<slots; i++) {
            p->records[i] = [native newBufferWithLength:sizeof(AGPassMeta) options:MTLResourceStorageModeShared];
            if (!p->records[i].contents) return AG_OOM;
        }
        *out = (__bridge_retained AGPresent *)p;
        return 0;
    }
}

int32_t ag_present_caps(AGPresent *handle, AGPresentCaps *out) {
    if (!handle || !out) return AG_INVALID;
    AGPassOwner *p = (__bridge AGPassOwner *)handle;
    @synchronized (p) {
        *out = (AGPresentCaps){p->device.registryID, p->device.maxBufferLength,
            p->capacity*sizeof(AGPassMeta), p->formats, p->device.hasUnifiedMemory,
            p->capacity, (uint32_t)__builtin_popcountll(p->busy)};
    }
    return 0;
}

static BOOL gpuAttachment(MTLStorageMode mode) {
    if (mode==MTLStorageModeShared || mode==MTLStorageModePrivate) return YES;
#if TARGET_OS_OSX
    // A borrowed CAMetalDrawable may still report Managed on Apple Silicon.
    // Never create a managed resource or read its CPU view in this adapter.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    if (mode==MTLStorageModeManaged) return YES;
#pragma clang diagnostic pop
#endif
    return NO;
}

static int32_t prepare(AGPassOwner *p, const AGImage *plan, const AGImageDesc *d,
                       id<MTLTexture> t, AGImageStep *s, unsigned *index, uint32_t key[4],
                       IOSurfaceRef *attachment) {
    if (!plan || !d || ![t conformsToProtocol:@protocol(MTLTexture)]) return AG_INVALID;
    if (ag_image_steps(plan)!=1 || ag_image_bytes(plan)) return AG_UNAVAILABLE;
    int32_t rc = ag_image_step(plan,d,0,s);
    if (rc) return rc;
    if (t.device!=p->device) return AG_INVALID;
    if (t.textureType!=MTLTextureType2D || t.sampleCount!=1 ||
        !(t.usage & MTLTextureUsageRenderTarget) || t.parentTexture ||
        t.hazardTrackingMode==MTLHazardTrackingModeUntracked || t.heap ||
        !gpuAttachment(t.storageMode))
        return AG_UNAVAILABLE;
    if (t.width!=d->dw || t.height!=d->dh) return AG_BOUNDS;
    MTLPixelFormat fmt = t.pixelFormat;
    if (fmt==MTLPixelFormatRGBA8Unorm) *index = 0;
    else if (fmt==MTLPixelFormatBGRA8Unorm) *index = 1;
    else return AG_FORMAT;
    if (!p->generic[*index]) return AG_UNAVAILABLE;
    IOSurfaceRef surface = t.iosurface;
    if (surface && (t.iosurfacePlane || IOSurfaceGetPlaneCount(surface)>1))
        return AG_UNAVAILABLE;
    if (attachment) *attachment = surface;
    if ((d->ops & AG_ENCODE_YUV) || ((d->ops & AG_STORE_BGRA) && !*index)) return AG_FORMAT;
    if (!s->lanes) return AG_PRESENT_IDLE;
    // The planner can cancel READ_BGRA + STORE_BGRA. Recover the physical
    // input from d. The color attachment performs the only output packing.
    s->p[0] = (s->p[0] & ~(AG_STORE_BGRA|AG_READ_BGRA)) | (d->ops & AG_READ_BGRA);
    key[0] = s->p[0];
    key[1] = s->p[10];
    key[2] = (key[0]&AG_SCALE) && d->dw==2*d->sw && d->dh==2*d->sh ? 2 : 0;
    key[3] = d->src_stride;
    return 0;
}

int32_t ag_present_warm(AGPresent *handle, const AGImage *plan, const AGImageDesc *d, void *texture) {
    diagnostic[0] = 0;
    if (!handle) return AG_INVALID;
    @autoreleasepool {
        AGPassOwner *p = (__bridge AGPassOwner *)handle;
        AGImageStep s;
        uint32_t key[4];
        unsigned i;
        int32_t rc = prepare(p,plan,d,(__bridge id<MTLTexture>)texture,&s,&i,key,NULL);
        if (rc) return rc;
        if (p->warm[i] && !memcmp(p->keys[i],key,sizeof key)) return 0;
        // For a point map the validated destination rectangle maps into
        // [0,sw) x [0,sh). Its maximum index is (sh-1)*stride+sw-1.
        // prepare() rechecks shape/stride, check_view() validates that span
        // before every draw. Any other address expression stays checked in MSL.
        const uint32_t allowed = AG_READ_BGRA|AG_GAMMA2|AG_PREMULTIPLY|AG_OPAQUE_INPUT|AG_SCALE;
        BOOL point = p->hasPoint && !(key[0]&~allowed) && (!(key[0]&AG_SCALE) || key[2]==2);
        id<MTLRenderPipelineState> state = pipeline(p,i,key,point);
        if (!state && point) {
            point = NO;
            state = pipeline(p,i,key,NO);
        }
        if (!state) return AG_NATIVE;
        p->warm[i] = state;
        p->point[i] = point;
        memcpy(p->keys[i],key,sizeof key);
        return 0;
    }
}

static int32_t check_view(AGPassOwner *p, AGPresentView v, uint32_t words,
                          id<MTLBuffer> target, IOSurfaceRef surface) {
    id<MTLBuffer> b = (__bridge id<MTLBuffer>)v.buffer;
    if (![b conformsToProtocol:@protocol(MTLBuffer)] || b.device!=p->device) return AG_INVALID;
    if (b.storageMode!=MTLStorageModeShared || b.hazardTrackingMode==MTLHazardTrackingModeUntracked ||
        b.heap) return AG_UNAVAILABLE;
    uintptr_t x = (uintptr_t)b.contents;
    if (!x) return AG_UNAVAILABLE;
    uint64_t length = b.length;
    if (words>v.count || (uint64_t)v.offset+v.count>length/4) return AG_BOUNDS;
    if (target==b) return AG_ALIAS;
    if (surface) {
        uintptr_t a = (uintptr_t)IOSurfaceGetBaseAddress(surface);
        if (a && (a<=x ? x-a<IOSurfaceGetAllocSize(surface) : a-x<length)) return AG_ALIAS;
    }
    return 0;
}

int32_t ag_present_encode(AGPresent *handle, void *command, void *texture,
                          const AGImage *plan, const AGImageDesc *d, AGPresentView source,
                          AGPresentView base, uint32_t flags, AGPresentTicket **out) {
    if (!out) return AG_INVALID;
    *out = NULL;
    if (!handle || flags!=AG_PRESENT_BETWEEN_ENCODERS) return AG_INVALID;
    @autoreleasepool {
        AGPassOwner *p = (__bridge AGPassOwner *)handle;
        id<MTLCommandBuffer> cb = (__bridge id<MTLCommandBuffer>)command;
        id<MTLTexture> t = (__bridge id<MTLTexture>)texture;
        if (![cb conformsToProtocol:@protocol(MTLCommandBuffer)] || cb.device!=p->device ||
            cb.status>MTLCommandBufferStatusEnqueued) return AG_INVALID;
        if (!cb.retainedReferences) return AG_UNAVAILABLE;
        AGImageStep s;
        uint32_t key[4];
        unsigned i;
        IOSurfaceRef surface = NULL;
        int32_t rc = prepare(p,plan,d,t,&s,&i,key,&surface);
        if (rc) return rc;
        id<MTLBuffer> target = t.buffer;
        rc = check_view(p,source,s.source_words,target,surface);
        if (rc) return rc;
        if (s.base_words) {
            rc = check_view(p,base,s.base_words,target,surface);
            if (rc) return rc;
        } else base = source;
        // Linear texture aliases can be hidden behind a second buffer object.
        if (target) return AG_UNAVAILABLE;
        BOOL specialized = p->warm[i] && !memcmp(p->keys[i],key,sizeof key);
        BOOL point = specialized && p->point[i];
        id<MTLRenderPipelineState> state = specialized ? p->warm[i] : p->generic[i];

        AGPassReceipt *ticket;
        @synchronized (p) {
            uint32_t slot = 0;
            while (slot<p->capacity && (p->busy & (UINT64_C(1)<<slot))) slot++;
            if (slot==p->capacity) return AG_FULL;
            ticket = [AGPassReceipt new];
            if (!ticket) return AG_OOM;
            p->busy |= UINT64_C(1)<<slot;
            ticket->slot = slot;
            ticket->owner = p;
        }
        ticket->result = (AGPresentResult){AG_PRESENT_PENDING, 0, s.lanes, 1u<<i,
                                            surface!=NULL, specialized, specialized?key[2]:0, 0};
        ticket->pointwise = point;
        id<MTLBuffer> metadata = point ? nil : p->records[ticket->slot];
        if (!point) {
            AGPassMeta meta = {0,{32,s.source_words,s.base_words?s.base_words:1,s.target_words}};
            memcpy(metadata.contents,&meta,sizeof meta);
        }

        p->color.texture = t;
        // A successful full-screen triangle overwrites every channel. A fault
        // invalidates the whole frame, including any discarded fragments.
        BOOL full = !d->x && !d->y && d->width==d->dw && d->height==d->dh;
        p->color.loadAction = full ? MTLLoadActionDontCare : MTLLoadActionLoad;
        id<MTLRenderCommandEncoder> encoder = [cb renderCommandEncoderWithDescriptor:p->pass];
        p->color.texture = nil;
        if (!encoder) { [ticket retire]; return AG_NATIVE; }
        [encoder setRenderPipelineState:state];
        [encoder setScissorRect:(MTLScissorRect){d->x,d->y,d->width,d->height}];
        [encoder setFragmentBuffer:(__bridge id<MTLBuffer>)source.buffer
                             offset:(uint64_t)source.offset*4 atIndex:1];
        if (!point) {
            [encoder setFragmentBytes:s.p length:sizeof s.p atIndex:0];
            [encoder setFragmentBuffer:(__bridge id<MTLBuffer>)base.buffer
                                 offset:(uint64_t)base.offset*4 atIndex:2];
            [encoder setFragmentBuffer:metadata offset:0 atIndex:4];
        }
        [encoder drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        [encoder endEncoding];

        [cb addCompletedHandler:^(id<MTLCommandBuffer> finished) {
            @synchronized (ticket) {
                if (finished.status!=MTLCommandBufferStatusCompleted) {
                    ticket->result.native_error = finished.error.code;
                    ticket->result.status = AG_NATIVE;
                } else {
                    ticket->result.fault = point ? 0 : ((const AGPassMeta *)metadata.contents)->fault;
                    ticket->result.status = ticket->result.fault ? AG_FAULT : 0;
                }
                [ticket retire];
            }
        }];
        *out = (__bridge_retained AGPresentTicket *)ticket;
        return 0;
    }
}

int32_t ag_present_pointwise(AGPresentTicket *handle) {
    return handle ? ((__bridge AGPassReceipt *)handle)->pointwise : AG_INVALID;
}

int32_t ag_present_poll(AGPresentTicket *handle, AGPresentResult *out) {
    if (!handle || !out) return AG_INVALID;
    AGPassReceipt *ticket = (__bridge AGPassReceipt *)handle;
    @synchronized (ticket) { *out = ticket->result; }
    return out->status;
}
