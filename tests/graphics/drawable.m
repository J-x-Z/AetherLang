// Offscreen CAMetalLayer, no AppKit window and no display reconfiguration.
// The presentation adapter uses the target exclusively as a render attachment.
// The final blit below is a test-only GPU readback into a different shared buffer.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <QuartzCore/CAMetalLayer.h>
#include "gfx_present.h"
#include <stdio.h>
#include <stdlib.h>
#define NATIVE(x) ((__bridge void *)(x))
#define REQUIRE(e) do { if (!(e)) {fprintf(stderr,"drawable:%d %s\n",__LINE__,#e);exit(1);} } while(0)

enum { W=1920, H=1080 };
static void draw(id<MTLCommandQueue> q,id<MTLTexture> target,id<MTLBuffer> source,
                 AGPresent *p,AGImage *plan,AGImageDesc *desc) {
    int rc=ag_present_warm(p,plan,desc,NATIVE(target));
    if (rc) fprintf(stderr,"warm returned %d for storage %lu usage %lu\n",rc,
                    (unsigned long)target.storageMode,(unsigned long)target.usage);
    REQUIRE(!rc);
    id<MTLCommandBuffer> cb=[q commandBuffer];
    AGPresentTicket *ticket=NULL;
    AGPresentView view={NATIVE(source),0,W*H};
    REQUIRE(!ag_present_encode(p,NATIVE(cb),NATIVE(target),plan,desc,view,(AGPresentView){0},
                               AG_PRESENT_BETWEEN_ENCODERS,&ticket));
    REQUIRE(ag_present_pointwise(ticket)==1);
    id<MTLBuffer> check=[q.device newBufferWithLength:W*H*4 options:MTLResourceStorageModeShared];
    REQUIRE(check);
    id<MTLBlitCommandEncoder> readback=[cb blitCommandEncoder];
    REQUIRE(readback);
    [readback copyFromTexture:target sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
                   sourceSize:MTLSizeMake(W,H,1) toBuffer:check destinationOffset:0
        destinationBytesPerRow:W*4 destinationBytesPerImage:W*H*4];
    [readback endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    AGPresentResult result;
    REQUIRE(cb.status==MTLCommandBufferStatusCompleted && !ag_present_poll(ticket,&result));
    REQUIRE(result.pixels==W*H && !result.fault && !result.status);
    ag_present_release(ticket);
    const uint32_t *src=source.contents,*dst=check.contents;
    for(uint32_t i=0;i<W*H;i++) REQUIRE(dst[i]==(src[i]|0xff000000u));
}

int main(int argc,char **argv) {
    @autoreleasepool {
        REQUIRE(argc==2);
        id<MTLDevice> dev=MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> q=[dev newCommandQueue];
        id<MTLBuffer> source=[dev newBufferWithLength:W*H*4 options:MTLResourceStorageModeShared];
        NSData *msl=[NSData dataWithContentsOfFile:@(argv[1])];
        REQUIRE(q && source && msl);
        uint32_t *src=source.contents;
        for(uint32_t i=0;i<W*H;i++)src[i]=(i*0xa2198b71u)^0x004b12ab;
        CAMetalLayer *layer=[CAMetalLayer layer];
        layer.device=dev;
        layer.pixelFormat=MTLPixelFormatBGRA8Unorm;
        layer.framebufferOnly=NO;
        layer.drawableSize=CGSizeMake(W,H);
        id<CAMetalDrawable> drawable=[layer nextDrawable];
        REQUIRE(drawable);
        MTLTextureDescriptor *td=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:layer.pixelFormat
                                      width:W height:H mipmapped:NO];
        td.usage=MTLTextureUsageRenderTarget|MTLTextureUsageShaderRead|MTLTextureUsageShaderWrite;
        id<MTLTexture> implicit=[dev newTextureWithDescriptor:td];
        td.storageMode=MTLStorageModePrivate;
        id<MTLTexture> gpu=[dev newTextureWithDescriptor:td];
        REQUIRE(implicit && gpu);
        AGImageDesc d; AGImage *plan=NULL; AGPresent *pass=NULL;
        REQUIRE(!ag_image_init(&d,W,H,W,H));
        d.ops=AG_READ_BGRA|AG_OPAQUE_INPUT;
        REQUIRE(!ag_image_compile(&d,AG_FUSED,0,&plan));
        REQUIRE(!ag_present_new(NATIVE(dev),msl.bytes,msl.length,1,&pass));
        draw(q,drawable.texture,source,pass,plan,&d);
        draw(q,implicit,source,pass,plan,&d);
        draw(q,gpu,source,pass,plan,&d);
        ag_image_drop(plan);ag_present_release(pass);
        printf("{\"pixels\":%u,\"drawable_mode\":%lu,\"drawable_usage\":%lu,\"implicit_mode\":%lu,\"private_mode\":%lu}\n",
            3*W*H,(unsigned long)drawable.texture.storageMode,(unsigned long)drawable.texture.usage,
            (unsigned long)implicit.storageMode,(unsigned long)gpu.storageMode);
    }
}
