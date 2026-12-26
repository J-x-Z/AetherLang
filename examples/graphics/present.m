// macOS Metal host. Render a damaged rectangle straight to an IOSurface.
// The host owns submission. No window, drawable, or intermediate image.
#if defined(__APPLE__) && defined(AG_WITH_METAL)
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#include "gfx_present.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define REQUIRE(test) do { if (!(test)) { fprintf(stderr,"present:%d %s %s\n", \
    __LINE__,#test,ag_present_error()); exit(1); } } while (0)
#define NATIVE(x) ((__bridge void *)(x))

// Called between host encoders. AGImage and the pipeline can be reused.
static int32_t draw(AGPresent *pass, id<MTLCommandBuffer> command, id<MTLTexture> target,
                    AGImage *image, const AGImageDesc *d, id<MTLBuffer> input, AGPresentTicket **out) {
    AGPresentView src = {NATIVE(input), 4, d->sw*d->sh};
    return ag_present_encode(pass,NATIVE(command),NATIVE(target),image,d,src,(AGPresentView){0},
                             AG_PRESENT_BETWEEN_ENCODERS,out);
}

int main(int argc, char **argv) {
    @autoreleasepool {
        REQUIRE(argc==2 && ag_present_abi()==AG_PRESENT_ABI);
        NSData *msl = [NSData dataWithContentsOfFile:@(argv[1])];
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> queue = [device newCommandQueue];
        AGPresent *pass;
        REQUIRE(msl && queue && !ag_present_new(NATIVE(device),msl.bytes,msl.length,2,&pass));
        AGPresentCaps caps;
        REQUIRE(!ag_present_caps(pass,&caps) && (caps.formats&AG_PRESENT_BGRA8));

        enum { W=37, H=23, N=W*H };
        size_t row = IOSurfaceAlignProperty(kIOSurfaceBytesPerRow,W*4);
        NSDictionary *props = @{(id)kIOSurfaceWidth:@(W), (id)kIOSurfaceHeight:@(H),
            (id)kIOSurfaceBytesPerElement:@4, (id)kIOSurfaceBytesPerRow:@(row),
            (id)kIOSurfacePixelFormat:@(0x42475241u)}; // BGRA
        IOSurfaceRef surface = IOSurfaceCreate((__bridge CFDictionaryRef)props);
        REQUIRE(surface && !IOSurfaceLock(surface,0,NULL));
        memset(IOSurfaceGetBaseAddress(surface),0x5a,row*H);
        REQUIRE(!IOSurfaceUnlock(surface,0,NULL));
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:
                                    MTLPixelFormatBGRA8Unorm width:W height:H mipmapped:NO];
        td.usage = MTLTextureUsageRenderTarget;
        td.storageMode = MTLStorageModeShared;
        id<MTLTexture> target = [device newTextureWithDescriptor:td iosurface:surface plane:0];
        REQUIRE(target && target.iosurface==surface);
        id<MTLBuffer> input = [device newBufferWithLength:(N+4)*4 options:MTLResourceStorageModeShared];
        REQUIRE(input);
        uint32_t *pixels = (uint32_t *)input.contents+4;
        for (unsigned i=0; i<N; ++i) pixels[i] = 0xef128897u+i*0x183701u;

        AGImageDesc d;
        AGImage *image;
        REQUIRE(!ag_image_init(&d,W,H,W,H));
        d.ops = AG_PREMULTIPLY;
        d.x = 2; d.y = 1; d.width = W-6; d.height = H-3;
        REQUIRE(!ag_image_compile(&d,AG_FUSED,0,&image));
        REQUIRE(!ag_present_warm(pass,image,&d,NATIVE(target)));
        // Validation only. The production path needs no CPU output image.
        uint32_t expected[N];
        memset(expected,0x5a,sizeof expected);
        AGPixels views[4] = {{pixels,N*4},{0},{expected,sizeof expected},{0}};
        REQUIRE(!ag_image_cpu_reference(image,&d,views));

        id<MTLCommandBuffer> command = [queue commandBuffer];
        AGPresentTicket *ticket;
        REQUIRE(!draw(pass,command,target,image,&d,input,&ticket));
        ag_image_drop(image);
        [command commit];
        [command waitUntilCompleted];
        AGPresentResult result;
        REQUIRE(!ag_present_poll(ticket,&result) && result.iosurface && result.specialized);
        REQUIRE(result.pixels==d.width*d.height && result.format==AG_PRESENT_BGRA8);
        REQUIRE(!IOSurfaceLock(surface,kIOSurfaceLockReadOnly,NULL));
        const uint8_t *map = IOSurfaceGetBaseAddress(surface);
        for (unsigned y=0; y<H; ++y) for (unsigned x=0; x<W; ++x) {
            uint32_t v = expected[y*W+x];
            // Metal packs a logical RGBA value as BGRA8 on this attachment.
            uint32_t bgra = (v&0xff00ff00u) | ((v&255)<<16) | ((v>>16)&255);
            REQUIRE(((const uint32_t *)(map+y*row))[x]==bgra);
        }
        REQUIRE(!IOSurfaceUnlock(surface,kIOSurfaceLockReadOnly,NULL));
        printf("{\"iosurface\":true,\"drawn\":%u,\"preserved\":%u,\"row_bytes\":%zu,"
               "\"checked\":%u,\"fault\":%u}\n",result.pixels,N-result.pixels,row,N,result.fault);
        ag_present_release(ticket);
        ag_present_release(pass);
        CFRelease(surface);
    }
    return 0;
}
#endif
