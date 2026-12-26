// Compare one offscreen Metal command per frame. Both paths use the same
// device program. Staged has a raw compute encoder and a texture blit. Draw
// uses the public attachment ABI, including its validation and completion.
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#include "gfx_present.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define REQUIRE(X) do { if (!(X)) { fprintf(stderr,"attachment:%d %s %s\n", __LINE__, #X, ag_present_error()); exit(1); } } while (0)
#define NATIVE(X) ((__bridge void *)(X))
enum { W=1920,H=1080,N=W*H, SAMPLES=101, PAIRED=302, WARM=6 };
typedef struct { uint64_t wall, cpu, gpu, encode; } Sample;
static uint64_t now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }

// For the adapter-only comparison, compile the previous implementation under
// separate ObjC class names and C symbols. Both sides use identical shaders.
#ifdef AG_COMPARE_ENCODERS
#define PREVIOUS(name) previous_##name
extern __typeof__(ag_present_new) previous_new;
extern __typeof__(ag_present_warm) previous_warm;
extern __typeof__(ag_present_encode) previous_encode;
extern __typeof__(ag_present_poll) previous_poll;
extern __typeof__(ag_present_pointwise) previous_pointwise;
extern __typeof__(ag_present_release) previous_release;
#else
#define PREVIOUS(name) ag_present_##name
#endif

// XRGB8888 is little-endian B G R X. The high byte is not alpha.
static uint32_t expected(uint32_t v, int twice) {
    if (!twice) return v | 0xff000000u;
    uint32_t q=0xff000000u;
    for(unsigned n=0;n<24;n+=8) {
        uint32_t c=(v>>n)&255u;
        q |= ((c*c+127)/255)<<n;
    }
    return q;
}

static void check(IOSurfaceRef surface, const uint32_t *src, const AGImageDesc *d, int twice) {
    REQUIRE(!IOSurfaceLock(surface,kIOSurfaceLockReadOnly,NULL));
    const uint8_t *data=IOSurfaceGetBaseAddress(surface);
    for(unsigned y=0;y<H;y++) {
        const uint32_t *pixels=(const uint32_t *)(data+y*IOSurfaceGetBytesPerRow(surface));
        for(unsigned x=0;x<W;x++) {
            uint32_t ref=0x5a5a5a5a;
            if (y>=d->y && y<d->y+d->height)
                ref=expected(src[(y>>twice)*d->src_stride+(x>>twice)], twice);
            if (pixels[x]!=ref) {
                fprintf(stderr,"x=%u y=%u got=%x expected=%x\n",x,y,pixels[x],ref);
                exit(1);
            }
        }
    }
    REQUIRE(!IOSurfaceUnlock(surface,kIOSurfaceLockReadOnly,NULL));
}
static void reset(IOSurfaceRef surface) {
    REQUIRE(!IOSurfaceLock(surface,0,NULL));
    memset(IOSurfaceGetBaseAddress(surface),0x5a,IOSurfaceGetBytesPerRow(surface)*H);
    REQUIRE(!IOSurfaceUnlock(surface,0,NULL));
}

static void scene(id<MTLCommandQueue> queue, AGPresent *pass, AGPresent *control,
                  id<MTLLibrary> lib, int twice, int damage) {
    id<MTLDevice> gpu=queue.device;
    size_t row=IOSurfaceAlignProperty(kIOSurfaceBytesPerRow,W*4);
    NSDictionary *props=@{(id)kIOSurfaceWidth:@(W), (id)kIOSurfaceHeight:@(H),
        (id)kIOSurfaceBytesPerElement:@4, (id)kIOSurfaceBytesPerRow:@(row),
        (id)kIOSurfacePixelFormat:@(0x42475241u)};
    IOSurfaceRef surface=IOSurfaceCreate((__bridge CFDictionaryRef)props);
    REQUIRE(surface);
    MTLTextureDescriptor *td=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:
        MTLPixelFormatBGRA8Unorm width:W height:H mipmapped:NO];
    td.usage=MTLTextureUsageRenderTarget;
    td.storageMode=MTLStorageModeShared;
    id<MTLTexture> tex=[gpu newTextureWithDescriptor:td iosurface:surface plane:0];
    unsigned pitch=(W>>twice)+(control?7:0);
    unsigned marker=pitch*(H>>twice);
    id<MTLBuffer> src;
    if (control) {
        size_t page=(size_t)getpagesize();
        size_t bytes=(marker*4+16+page-1)/page*page;
        void *data=NULL;
        REQUIRE(!posix_memalign(&data,page,bytes));
        src=[gpu newBufferWithBytesNoCopy:data length:bytes options:MTLResourceStorageModeShared
                             deallocator:^(void *p, NSUInteger n){(void)n;free(p);}];
        REQUIRE(src.contents==data);
    } else src=[gpu newBufferWithLength:marker*4 options:MTLResourceStorageModeShared];
    id<MTLBuffer> tmp=[gpu newBufferWithLength:N*4 options:MTLResourceStorageModePrivate];
    id<MTLBuffer> meta=[gpu newBufferWithLength:32 options:MTLResourceStorageModeShared];
    REQUIRE(tex && src && tmp && meta && tex.iosurface==surface);
    uint32_t *words=src.contents;
    for(unsigned i=0;i<marker;i++) words[i]=i%pitch>=(W>>twice)?0x7fcabbaau:i*0x259f8123u+0x006f372au;
    if(control) words[marker]=0x63774d31u;
    AGImageDesc d;
    AGImage *image;
    AGImageStep step;
    REQUIRE(!ag_image_init(&d,W>>twice,H>>twice,W,H));
    d.src_stride=pitch;
    d.ops |= AG_READ_BGRA|AG_OPAQUE_INPUT|(control?0:AG_STORE_BGRA)|(twice?AG_GAMMA2:0);
    if(damage){d.y=control?389:509;d.height=64;}
    REQUIRE(!ag_image_compile(&d,AG_FUSED,0,&image));
    REQUIRE(ag_image_steps(image)==1 && !ag_image_step(image,&d,0,&step));
    REQUIRE(!ag_present_warm(pass,image,&d,NATIVE(tex)));
    if(control) REQUIRE(!PREVIOUS(warm)(control,image,&d,NATIVE(tex)));
    uint32_t constants[]={step.p[0],W,twice?2:0};
    MTLFunctionConstantValues *values=[MTLFunctionConstantValues new];
    [values setConstantValues:constants type:MTLDataTypeUInt withRange:NSMakeRange(0,3)];
    NSError *err=nil;
    id<MTLFunction> func=[lib newFunctionWithName:@"aether_main" constantValues:values error:&err];
    REQUIRE(func);
    id<MTLComputePipelineState> pipe=[gpu newComputePipelineStateWithFunction:func error:&err];
    REQUIRE(pipe && pipe.maxTotalThreadsPerThreadgroup>=64);
    AGPresentView input={NATIVE(src),0,step.source_words};
    const uint32_t limits[8]={0,32,step.source_words,1,N,0,0,0};
    Sample samples[2][PAIRED]={0};
    const int count=control?PAIRED:SAMPLES;
    for(int r=-WARM-1;r<=count;r++) for(int j=0;j<2;j++) @autoreleasepool {
        int direct=(j+r+WARM+1)&1;
        if(control && r>=0) direct=j^(r&1)^((r/2)&1);
        int verify=(r==-WARM-1 || r==count);
        if(verify) reset(surface);
        uint64_t cpu=clock_gettime_nsec_np(CLOCK_PROCESS_CPUTIME_ID);
        uint64_t start=now();
        id<MTLCommandBuffer> cb=[queue commandBuffer];
        REQUIRE(cb);
        AGPresentTicket *ticket=NULL;
        uint64_t encode=0;
        if(direct || control){
#ifdef AG_COMPARE_ENCODERS
            encode=now();
#endif
            REQUIRE(!(direct?ag_present_encode:PREVIOUS(encode))(direct?pass:control,NATIVE(cb),NATIVE(tex),
                    image,&d,input,(AGPresentView){0},AG_PRESENT_BETWEEN_ENCODERS,&ticket));
#ifdef AG_COMPARE_ENCODERS
            encode=now()-encode;
#endif
        } else {
            memcpy(meta.contents,limits,sizeof limits);
            id<MTLComputeCommandEncoder> co=[cb computeCommandEncoder];
            REQUIRE(co);
            [co setComputePipelineState:pipe];
            [co setBytes:step.p length:sizeof step.p atIndex:0];
            [co setBuffer:src offset:0 atIndex:1];
            [co setBuffer:src offset:0 atIndex:2];
            [co setBuffer:tmp offset:0 atIndex:3];
            [co setBuffer:meta offset:0 atIndex:4];
            [co dispatchThreadgroups:MTLSizeMake((step.lanes+63)/64,1,1) threadsPerThreadgroup:MTLSizeMake(64,1,1)];
            [co endEncoding];
            id<MTLBlitCommandEncoder> blit=[cb blitCommandEncoder];
            REQUIRE(blit);
            [blit copyFromBuffer:tmp sourceOffset:d.y*W*4 sourceBytesPerRow:W*4
               sourceBytesPerImage:W*d.height*4 sourceSize:MTLSizeMake(W,d.height,1)
               toTexture:tex destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0,d.y,0)];
            [blit endEncoding];
        }
        [cb commit];
        [cb waitUntilCompleted];
        REQUIRE(cb.status==MTLCommandBufferStatusCompleted);
        if(direct || control) {
            AGPresentResult result;
            REQUIRE(!(direct?ag_present_poll:PREVIOUS(poll))(ticket,&result) && result.pixels==step.lanes &&
                    result.specialized && result.replica==(unsigned)twice*2 && result.iosurface);
#ifdef AG_COMPARE_ENCODERS
            REQUIRE((direct?ag_present_pointwise:PREVIOUS(pointwise))(ticket)==1);
#else
            if(control) REQUIRE(ag_present_pointwise(ticket)==direct);
#endif
            (direct?ag_present_release:PREVIOUS(release))(ticket);
        } else REQUIRE(!*(uint32_t *)meta.contents);
        uint64_t wall=now()-start;
        cpu=clock_gettime_nsec_np(CLOCK_PROCESS_CPUTIME_ID)-cpu;
        double dt=cb.GPUEndTime-cb.GPUStartTime;
        if(verify) {
            check(surface,words,&d,twice);
            if(control) REQUIRE(words[marker]==0x63774d31u);
        }
        if(r>=0 && r<count) samples[direct][r]=(Sample){wall,cpu,dt>0?(uint64_t)(dt*1e9):0,encode};
    }
    for(int r=0;r<count;r++) for(int j=0;j<2;j++) {
        Sample s=samples[j][r];
#ifdef AG_COMPARE_ENCODERS
        printf("%s,%s,%d,%u,%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
               damage?"damage":(twice?"hidpi":"xrgb"),j?"reuse":"previous",
               r,step.lanes,s.encode,s.wall,s.cpu,s.gpu);
#else
        printf("%s,%s,%d,%u,%u,%u,%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
               damage?"damage":(twice?"hidpi":"xrgb"),
               control?(j?"point":"checked"):(j?"draw":"compute-blit"),
               r,step.lanes,(control||j)?0:N*4,(control||j)?0:step.lanes*4,s.wall,s.cpu,s.gpu);
#endif
    }
    ag_image_drop(image);
    CFRelease(surface);
}

int main(int argc,char **argv) {
    @autoreleasepool {
        REQUIRE(argc==3 || argc==4);
        id<MTLDevice> dev=MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> q=[dev newCommandQueue];
        NSData *msl=[NSData dataWithContentsOfFile:@(argv[1])];
        NSString *text=[NSString stringWithContentsOfFile:@(argv[2]) encoding:NSUTF8StringEncoding error:NULL];
        REQUIRE(q && msl && text);
        AGPresent *pass=NULL;
        REQUIRE(!ag_present_new(NATIVE(dev),msl.bytes,msl.length,1,&pass));
        AGPresent *control=NULL;
        if(argc==4) {
            NSData *baseline=[NSData dataWithContentsOfFile:@(argv[3])];
            REQUIRE(baseline && !PREVIOUS(new)(NATIVE(dev),baseline.bytes,baseline.length,1,&control));
        }
        id<MTLLibrary> lib=[dev newLibraryWithSource:text options:nil error:NULL];
        REQUIRE(lib);
#ifdef AG_COMPARE_ENCODERS
        REQUIRE(control);
        puts("case,path,trial,pixels,encode,wall,cpu,gpu");
#else
        puts("case,path,trial,pixels,temp_bytes,blit_bytes,wall,cpu,gpu");
#endif
        for(unsigned i=0;i<3;i++) @autoreleasepool { scene(q,pass,control,lib,i!=0,i==2); }
        ag_present_release(pass);
        PREVIOUS(release)(control);
    }
    return 0;
}
