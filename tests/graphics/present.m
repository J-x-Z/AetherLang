#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#include "gfx_present.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr,"present:%d failed %s %s\n",__LINE__,#x, \
    ag_present_error()); exit(1); } } while (0)
#define NATIVE(x) ((__bridge void *)(x))
#define OK(expr) do { int rc_=(expr); if (rc_) { fprintf(stderr,"present:%d %s returned %d %s\n", \
    __LINE__,#expr,rc_,ag_present_error()); exit(1); } } while (0)

enum { SW=19, SH=11, W=2*SW, H=2*SH, S=SW+4, D=W+9, B=W+5, SRC=3, BASE=SRC+S*SH+17 };
static unsigned checks, damage, guards, specialized, generic, doubled, pointmaps;
static id<MTLTexture> texture(id<MTLDevice> device, MTLPixelFormat fmt, unsigned width,
                              MTLTextureUsage usage) {
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:fmt
                                                               width:width height:H mipmapped:NO];
    td.usage = usage;
    td.storageMode = MTLStorageModeShared;
    id<MTLTexture> t = [device newTextureWithDescriptor:td];
    CHECK(t);
    return t;
}

static void reject(int expected, AGPresent *p, id<MTLCommandBuffer> cb, id<MTLTexture> t,
                   AGImage *plan, const AGImageDesc *d, AGPresentView src, AGPresentView base,
                   uint32_t flags) {
    AGPresentTicket *ticket = (void *)1;
    int status = ag_present_encode(p,NATIVE(cb),NATIVE(t),plan,d,src,base,flags,&ticket);
    CHECK(status==expected && !ticket);
    ++guards;
}

static void image_case(id<MTLCommandQueue> q, AGPresent *p, MTLPixelFormat fmt, uint32_t ops,
                       unsigned sw, int negative) {
    id<MTLDevice> device = q.device;
    id<MTLTexture> t = texture(device,fmt,W,MTLTextureUsageRenderTarget);
    const MTLRegion region = MTLRegionMake2D(0,0,W,H);
    uint32_t expected[D*H], actual[D*H];
    for (unsigned i=0;i<D*H;i++) expected[i] = 0x98765432u + i*0x1009u;
    [t replaceRegion:region mipmapLevel:0 withBytes:expected bytesPerRow:D*4];
    id<MTLBuffer> buf = [device newBufferWithLength:(BASE+B*H)*4 options:MTLResourceStorageModeShared];
    uint32_t *words = buf.contents;
    CHECK(words);
    for (unsigned i=0;i<BASE+B*H;i++) words[i] = (i+31)*0xbced0839u;
    for (unsigned i=BASE;i<BASE+B*H;i++) words[i] |= 0xff000000u;
    AGPresentView src = {NATIVE(buf),SRC,S*SH}, base = {NATIVE(buf),BASE,B*H};
    if (!(ops&AG_OVER)) base = (AGPresentView){0};
    AGPixels views[4] = {{words+SRC,S*SH*4},{words+BASE,B*H*4},{expected,sizeof expected},{0}};
    AGImageDesc d;
    AGImage *plan;
    OK(ag_image_init(&d,sw,SH,W,H));
    d.ops = ops;
    d.src_stride = S; d.dst_stride = D; d.base_stride = B;
    d.x = 2; d.y = 3; d.width = 14; d.height = 12; d.opacity = 117;
    if (ops&AG_AFFINE) { d.xx = 32768; d.yy = 32768; d.tx = -65536; d.ty = 65536; }
    OK(ag_image_compile(&d,AG_FUSED,0,&plan));
    CHECK(ag_image_steps(plan)==1 && !ag_image_bytes(plan));
    OK(ag_present_warm(p,plan,&d,NATIVE(t)));
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLBuffer> markers = [device newBufferWithLength:8 options:MTLResourceStorageModeShared];
    id<MTLBlitCommandEncoder> before = [cb blitCommandEncoder];
    CHECK(before);
    if (negative) reject(AG_INVALID,p,cb,t,plan,&d,src,base,0); // Host encoder is still open.
    [before fillBuffer:markers range:NSMakeRange(0,4) value:0x9a];
    [before endEncoding];
    const uint32_t ready = AG_PRESENT_BETWEEN_ENCODERS;
    if (negative) {
        AGPresentView short_view = src;
        short_view.count = sw-1;
        reject(AG_BOUNDS,p,cb,t,plan,&d,short_view,base,ready);
        short_view = base;
        short_view.offset = UINT32_MAX;
        reject(AG_BOUNDS,p,cb,t,plan,&d,src,short_view,ready);
        reject(AG_INVALID,p,cb,t,plan,&d,src,(AGPresentView){0},ready);
        AGImageDesc invalid = d;
        invalid.width = W;
        reject(AG_BOUNDS,p,cb,t,plan,&invalid,src,base,ready);
        invalid = d;
        invalid.width = 0;
        reject(AG_PRESENT_IDLE,p,cb,t,plan,&invalid,src,base,ready);
        invalid = d;
        invalid.src_stride++;
        reject(AG_VARIANT,p,cb,t,plan,&invalid,src,base,ready);
        reject(AG_FORMAT,p,cb,texture(device,MTLPixelFormatRGBA8Unorm_sRGB,W,MTLTextureUsageRenderTarget),
               plan,&d,src,base,ready);
        reject(AG_BOUNDS,p,cb,texture(device,fmt,W+1,MTLTextureUsageRenderTarget),plan,&d,src,base,ready);
        reject(AG_UNAVAILABLE,p,cb,texture(device,fmt,W,MTLTextureUsageShaderRead),plan,&d,src,base,ready);
        reject(AG_UNAVAILABLE,p,[q commandBufferWithUnretainedReferences],t,plan,&d,src,base,ready);
        AGImage *different;
        OK(ag_image_compile(&d,AG_SEPARATE,0,&different));
        CHECK(ag_image_steps(different)>1);
        reject(AG_UNAVAILABLE,p,cb,t,different,&d,src,base,ready);
        ag_image_drop(different);
        invalid = d;
        invalid.ops |= AG_STORE_BGRA;
        OK(ag_image_compile(&invalid,AG_FUSED,0,&different));
        reject(AG_FORMAT,p,cb,t,different,&invalid,src,base,ready);
        ag_image_drop(different);
        invalid.ops = AG_ENCODE_YUV|AG_SCALE;
        OK(ag_image_compile(&invalid,AG_FUSED,0,&different));
        reject(AG_FORMAT,p,cb,t,different,&invalid,src,base,ready);
        ag_image_drop(different);
        AGPresentCaps caps;
        OK(ag_present_caps(p,&caps));
        CHECK(caps.in_flight==0);
    }
    AGPresentTicket *first, *second;
    AGPresentResult r;
    OK(ag_image_cpu_reference(plan,&d,views));
    OK(ag_present_encode(p,NATIVE(cb),NATIVE(t),plan,&d,src,base,ready,&first));
    CHECK(ag_present_poll(first,&r)==AG_PRESENT_PENDING && r.specialized && r.pixels==14*12);
    if (ops&AG_OPAQUE_INPUT) {
        CHECK(ag_present_pointwise(first)==1);
        pointmaps++;
        AGPresentView short_input=src;
        short_input.count=(SH-1)*S+sw-1;
        reject(AG_BOUNDS,p,cb,t,plan,&d,short_input,base,ready);
    } else CHECK(!ag_present_pointwise(first));
    CHECK(r.replica==((ops&AG_SCALE) && sw==SW?2u:0u));
    d.x = 18; d.y = 4; d.width = 16; d.height = 7; d.opacity = 241;
    OK(ag_image_cpu_reference(plan,&d,views));
    OK(ag_present_encode(p,NATIVE(cb),NATIVE(t),plan,&d,src,base,ready,&second));
    CHECK(ag_present_poll(second,&r)==AG_PRESENT_PENDING && !r.specialized);
    CHECK(!ag_present_pointwise(second));
    CHECK(cb.status==MTLCommandBufferStatusNotEnqueued);
    AGPresentCaps caps;
    OK(ag_present_caps(p,&caps));
    CHECK(caps.in_flight==2);
    reject(AG_FULL,p,cb,t,plan,&d,src,base,ready);
    id<MTLBlitCommandEncoder> after = [cb blitCommandEncoder];
    [after fillBuffer:markers range:NSMakeRange(4,4) value:0x7b];
    [after endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    CHECK(cb.status==MTLCommandBufferStatusCompleted);
    CHECK(((uint32_t *)markers.contents)[0]==0x9a9a9a9au && ((uint32_t *)markers.contents)[1]==0x7b7b7b7bu);
    if (negative) reject(AG_INVALID,p,cb,t,plan,&d,src,base,ready);
    ag_image_drop(plan);
    OK(ag_present_poll(first,&r));
    CHECK(r.specialized && !r.fault);
    ++specialized;
    if (r.replica==2) ++doubled;
    damage += r.pixels;
    OK(ag_present_poll(second,&r));
    CHECK(!r.specialized && !r.fault && r.pixels==16*7);
    ++generic;
    damage += r.pixels;
    OK(ag_present_caps(p,&caps));
    CHECK(!caps.in_flight);
    ag_present_release(first);
    ag_present_release(second);
    if (ops&AG_OPAQUE_INPUT) {
        // A changed pitch with the same damage width and operations must
        // never use a previously specialized row address.
        d.x=2;d.y=3;d.width=14;d.height=12;d.src_stride=S-1;
        OK(ag_image_compile(&d,AG_FUSED,0,&plan));
        OK(ag_image_cpu_reference(plan,&d,views));
        cb=[q commandBuffer];
        OK(ag_present_encode(p,NATIVE(cb),NATIVE(t),plan,&d,src,base,ready,&first));
        CHECK(!ag_present_pointwise(first));
        [cb commit]; [cb waitUntilCompleted];
        OK(ag_present_poll(first,&r));
        CHECK(!r.specialized && !r.fault);
        ag_present_release(first);ag_image_drop(plan);
    }
    [t getBytes:actual bytesPerRow:D*4 fromRegion:region mipmapLevel:0];
    for (unsigned y=0;y<H;y++) for (unsigned x=0;x<W;x++) {
        unsigned i = y*D+x;
        if (actual[i]!=expected[i]) fprintf(stderr,"ops=%u at (%u,%u): %08x != %08x\n",
                                             ops,x,y,actual[i],expected[i]);
        CHECK(actual[i]==expected[i]);
        ++checks;
    }
}

static void shared_alias(id<MTLCommandQueue> q, AGPresent *p) {
    // A bytesNoCopy view of the exact same IOSurface must be rejected.
    NSDictionary *props = @{(id)kIOSurfaceWidth:@64, (id)kIOSurfaceHeight:@64,
        (id)kIOSurfaceBytesPerElement:@4, (id)kIOSurfaceBytesPerRow:@256,
        (id)kIOSurfacePixelFormat:@(0x42475241u)};
    IOSurfaceRef surface = IOSurfaceCreate((__bridge CFDictionaryRef)props);
    CHECK(surface && !IOSurfaceLock(surface,0,NULL));
    void *map = IOSurfaceGetBaseAddress(surface);
    size_t size = IOSurfaceGetAllocSize(surface);
    CHECK(map && size>=64*64*4 && !IOSurfaceUnlock(surface,0,NULL));
    @autoreleasepool {
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:
                                    MTLPixelFormatBGRA8Unorm width:64 height:64 mipmapped:NO];
        td.usage = MTLTextureUsageRenderTarget;
        td.storageMode = MTLStorageModeShared;
        id<MTLTexture> t = [q.device newTextureWithDescriptor:td iosurface:surface plane:0];
        id<MTLBuffer> b = [q.device newBufferWithBytesNoCopy:map length:size
                                                    options:MTLResourceStorageModeShared deallocator:nil];
        CHECK(b && b.contents==map && t.iosurface==surface);
        AGImageDesc d;
        AGImage *plan;
        OK(ag_image_init(&d,64,64,64,64));
        OK(ag_image_compile(&d,AG_FUSED,0,&plan));
        reject(AG_ALIAS,p,[q commandBuffer],t,plan,&d,(AGPresentView){NATIVE(b),0,64*64},
               (AGPresentView){0},AG_PRESENT_BETWEEN_ENCODERS);
        ag_image_drop(plan);
    }
    CFRelease(surface);
}

// Probe the completion fault path without issuing an invalid device access.
// Check all four lengths for a full, tightly packed, single-input draw.
static const char fault_shader[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct Meta {atomic_uint fault; uint n[7];};"
    "vertex float4 ag_vertex(uint i [[vertex_id]]) {"
    "  return float4(float2((i<<1u)&2u,i&2u)*2.0f-1.0f,0.0f,1.0f); }"
    "fragment float4 ag_fragment(device Meta *m [[buffer(4)]]) {"
    "  uint code=m->n[0]==32 && m->n[1]==836 && m->n[2]==1 && m->n[3]==836 ? 77u:99u;"
    "  atomic_store_explicit(&m->fault,code,memory_order_relaxed); return float4(0.0f); }";

static void full_and_lifetime(id<MTLCommandQueue> q, AGPresent *p) {
    id<MTLTexture> t = texture(q.device,MTLPixelFormatRGBA8Unorm,W,MTLTextureUsageRenderTarget);
    id<MTLBuffer> b = [q.device newBufferWithLength:W*H*4 options:MTLResourceStorageModeShared];
    CHECK(b);
    uint32_t *pixels = b.contents;
    for (unsigned i=0;i<W*H;i++) pixels[i] = 0x11223344u+i*0x701303u;
    AGPresentView src = {NATIVE(b),0,W*H}, none = {0};
    AGImageDesc d;
    AGImage *plan;
    OK(ag_image_init(&d,W,H,W,H));
    OK(ag_image_compile(&d,AG_FUSED,0,&plan));
    AGPresentTicket *ticket;
    AGPresentCaps caps;
    const uint32_t ready = AG_PRESENT_BETWEEN_ENCODERS;
    @autoreleasepool {
        id<MTLCommandBuffer> abandoned = [q commandBuffer];
        OK(ag_present_encode(p,NATIVE(abandoned),NATIVE(t),plan,&d,src,none,ready,&ticket));
        ag_present_release(ticket);
        OK(ag_present_caps(p,&caps));
        CHECK(caps.in_flight==1);
        // Dropping both the ticket and this uncommitted command discards the draw.
    }
    OK(ag_present_caps(p,&caps));
    CHECK(!caps.in_flight);
    id<MTLCommandBuffer> cb = [q commandBuffer];
    OK(ag_present_encode(p,NATIVE(cb),NATIVE(t),plan,&d,src,none,ready,&ticket));
    ag_present_release(ticket);
    [cb commit];
    [cb waitUntilCompleted];
    CHECK(cb.status==MTLCommandBufferStatusCompleted);
    OK(ag_present_caps(p,&caps));
    CHECK(!caps.in_flight);
    uint32_t actual[W*H];
    [t getBytes:actual bytesPerRow:W*4 fromRegion:MTLRegionMake2D(0,0,W,H) mipmapLevel:0];
    CHECK(!memcmp(pixels,actual,sizeof actual));
    checks += W*H;
    damage += W*H;

    // Rotation reuses one pass descriptor. Never use its previous texture
    // or full-screen load action for the next partial update. A retained
    // receipt is still immutable after the completion frees its slot.
    AGPresentTicket *old, *partial, *reuse;
    AGPresentResult before, later;
    id<MTLTexture> other = texture(q.device,MTLPixelFormatRGBA8Unorm,W,MTLTextureUsageRenderTarget);
    for (unsigned i=0;i<W*H;i++) actual[i]=0x174da53cu;
    [other replaceRegion:MTLRegionMake2D(0,0,W,H) mipmapLevel:0 withBytes:actual bytesPerRow:W*4];
    cb = [q commandBuffer];
    OK(ag_present_encode(p,NATIVE(cb),NATIVE(t),plan,&d,src,none,ready,&old));
    d.x=3; d.y=2; d.width=9; d.height=7;
    OK(ag_present_encode(p,NATIVE(cb),NATIVE(other),plan,&d,src,none,ready,&partial));
    [cb commit];
    [cb waitUntilCompleted];
    OK(ag_present_poll(old,&before));
    OK(ag_present_poll(partial,&later));
    CHECK(before.pixels==W*H && later.pixels==9*7);
    ag_present_release(partial);
    [other getBytes:actual bytesPerRow:W*4 fromRegion:MTLRegionMake2D(0,0,W,H) mipmapLevel:0];
    for (unsigned i=0;i<W*H;i++) {
        unsigned x=i%W,y=i/W;
        CHECK(actual[i]==((x>=3 && x<12 && y>=2 && y<9) ? pixels[i] : 0x174da53cu));
    }
    cb = [q commandBuffer];
    OK(ag_present_encode(p,NATIVE(cb),NATIVE(t),plan,&d,src,none,ready,&reuse));
    CHECK(ag_present_poll(reuse,&later)==AG_PRESENT_PENDING);
    OK(ag_present_poll(old,&later));
    CHECK(later.pixels==W*H && later.format==before.format);
    [cb commit];
    [cb waitUntilCompleted];
    OK(ag_present_poll(reuse,&later));
    CHECK(later.pixels==9*7);
    OK(ag_present_poll(old,&later));
    CHECK(later.pixels==W*H && !later.fault);
    ag_present_release(old);
    ag_present_release(reuse);
    d.x=d.y=0; d.width=W; d.height=H;

    AGPresent *fault;
    OK(ag_present_new(NATIVE(q.device),fault_shader,sizeof fault_shader-1,1,&fault));
    cb = [q commandBuffer];
    OK(ag_present_encode(fault,NATIVE(cb),NATIVE(t),plan,&d,src,none,ready,&ticket));
    ag_present_release(fault); // The ticket and callback keep the owner alive.
    ag_image_drop(plan);
    [cb commit];
    [cb waitUntilCompleted];
    AGPresentResult r;
    CHECK(ag_present_poll(ticket,&r)==AG_FAULT && r.fault==77 && !r.native_error);
    ag_present_release(ticket);
}

int main(int argc, char **argv) {
    @autoreleasepool {
        CHECK(argc==2 && ag_present_abi()==AG_PRESENT_ABI);
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> q = [device newCommandQueue];
        NSData *msl = [NSData dataWithContentsOfFile:@(argv[1])];
        CHECK(q && msl);
        AGPresent *p;
        CHECK(ag_present_new(NATIVE(device),msl.bytes,msl.length,65,&p)==AG_INVALID && !p);
        CHECK(ag_present_new(NATIVE(device),"invalid msl",11,1,&p)==AG_NATIVE && !p && *ag_present_error());
        OK(ag_present_new(NATIVE(device),msl.bytes,msl.length,2,&p));
        AGPresentCaps caps;
        OK(ag_present_caps(p,&caps));
        CHECK(caps.registry_id==device.registryID && caps.max_buffer_bytes==device.maxBufferLength);
        CHECK(caps.formats==3 && caps.capacity==2 && caps.metadata_bytes==64 && !caps.in_flight);
        image_case(q,p,MTLPixelFormatRGBA8Unorm,
                   AG_SCALE|AG_READ_BGRA|AG_BOX3|AG_PREMULTIPLY|AG_OPACITY|AG_OVER,SW,1);
        image_case(q,p,MTLPixelFormatBGRA8Unorm,AG_SCALE|AG_READ_BGRA|AG_STORE_BGRA|AG_OPACITY,SW,0);
        image_case(q,p,MTLPixelFormatBGRA8Unorm,AG_SCALE|AG_PREMULTIPLY|AG_OVER|AG_STORE_BGRA,SW,0);
        image_case(q,p,MTLPixelFormatRGBA8Unorm,AG_AFFINE|AG_PREMULTIPLY|AG_GAMMA2,SW,0);
        image_case(q,p,MTLPixelFormatRGBA8Unorm,AG_SCALE|AG_GAMMA2,SW-1,0);
        image_case(q,p,MTLPixelFormatBGRA8Unorm,
                   AG_SCALE|AG_READ_BGRA|AG_OPAQUE_INPUT|AG_GAMMA2|AG_STORE_BGRA,SW,0);
        image_case(q,p,MTLPixelFormatRGBA8Unorm,
                   AG_SCALE|AG_READ_BGRA|AG_OPAQUE_INPUT|AG_PREMULTIPLY,SW,0);
        shared_alias(q,p);
        full_and_lifetime(q,p);
        OK(ag_present_caps(p,&caps));
        CHECK(!caps.in_flight);
        ag_present_release(p);
        NSDictionary *data = @{@"device":device.name, @"registry_id":@(caps.registry_id),
            @"formats":@(caps.formats), @"unified":@(caps.unified), @"metadata_bytes":@(caps.metadata_bytes),
            @"checked":@(checks), @"drawn":@(damage), @"preserved":@(checks-damage), @"guards":@(guards),
            @"rotated":@(W*H), @"retained_receipt":@YES,
            @"point_maps":@(pointmaps),
            @"specialized":@(specialized), @"generic_fallback":@(generic), @"replica2":@(doubled),
            @"full":@(W*H), @"in_flight":@(caps.in_flight), @"fault":@77, @"alias_rejected":@YES};
        NSData *json = [NSJSONSerialization dataWithJSONObject:data options:0 error:NULL];
        CHECK(json);
        fwrite(json.bytes,1,json.length,stdout);
        puts("");
    }
    return 0;
}
