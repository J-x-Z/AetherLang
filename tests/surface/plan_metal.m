/* A borrowed host command carries the incremental and full reference draws.
   Deliberately poison undamaged source storage in the incremental arm. */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include "asurface_plan_graphics.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#define REQUIRE(x) do { if (!(x)) { fprintf(stderr,"plan_metal:%d: %s (%s)\n", \
    __LINE__,#x,ag_present_error()); exit(1); } } while (0)
#define OK(x) do { int32_t rc=(x); if (rc) { fprintf(stderr,"plan_metal:%d: %s -> %d (%s)\n", \
    __LINE__,#x,rc,ag_present_error()); exit(1); } } while (0)
#define NATIVE(x) ((__bridge void *)(x))

typedef struct Scene {
    const char *name;
    unsigned sw,sh,dw,dh,transform,source,target,alpha,stride,scale;
} Scene;
static uint64_t now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static uint32_t color(uint32_t v,const Scene *s) {
    unsigned a=s->alpha==ASURF_ALPHA_OPAQUE?255:v>>24;
    unsigned r=v&255,g=(v>>8)&255,b=(v>>16)&255;
    if (s->source!=s->target) {unsigned t=r;r=b;b=t;}
    if (s->alpha==ASURF_ALPHA_STRAIGHT) {
        r=(r*a+127)/255;g=(g*a+127)/255;b=(b*a+127)/255;
    }
    return r|(g<<8)|(b<<16)|(a<<24);
}
static uint32_t index_at(const Scene *s,unsigned x,unsigned y) {
    unsigned a=s->transform>=4?s->dw-1-x:x;
    switch (s->transform&3) {
        case 1:return a*s->stride+s->sw-1-y;
        case 2:return (s->sh-1-y)*s->stride+s->sw-1-a;
        case 3:return (s->sh-1-a)*s->stride+y;
        default:return ((y*s->sh+s->sh/2)/s->dh)*s->stride+(a*s->sw+s->sw/2)/s->dw;
    }
}
static void fill(uint32_t *live,uint32_t *reference,const Scene *s,
                 const ASurfaceRegion *damage,unsigned frame,int full) {
    memset(live,0x6d,s->stride*s->sh*4);
    ASurfaceRect all={0,0,s->sw,s->sh};
    for (unsigned i=0;i<(full?1u:damage->count);i++) {
        const ASurfaceRect *r=full?&all:&damage->rects[i];
        for (unsigned y=0;y<r->height;y++) for (unsigned x=0;x<r->width;x++) {
            unsigned index=(r->y+y)*s->stride+r->x+x;
            unsigned v=(index+1)*0x96782127u+frame*0x423d0193u;
            if (s->alpha==ASURF_ALPHA_PREMULTIPLIED) v=(v&0x007f7f7fu)|0x80000000u;
            live[index]=reference[index]=v;
        }
    }
}
static void compare(const Scene *s,const uint32_t *ref,const uint32_t *actual,
                    const uint32_t *full,unsigned frame) {
    for (unsigned y=0;y<s->dh;y++) for (unsigned x=0;x<s->dw;x++) {
        unsigned index=y*s->dw+x;
        uint32_t expected=color(ref[index_at(s,x,y)],s);
        if (actual[index]!=expected || full[index]!=expected) {
            fprintf(stderr,"%s frame %u pixel %u,%u: %08x incremental %08x full %08x expected\n",
                    s->name,frame,x,y,actual[index],full[index],expected);
            exit(1);
        }
    }
}
static void scene(id<MTLCommandQueue> queue,AGPresent *pass,Scene s,FILE *csv,unsigned rounds) {
    id<MTLDevice> dev=queue.device;
    NSUInteger bytes=(NSUInteger)s.dw*s.dh*4;
    MTLTextureDescriptor *desc=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:
        s.target==ASPLAN_BGRA8?MTLPixelFormatBGRA8Unorm:MTLPixelFormatRGBA8Unorm
        width:s.dw height:s.dh mipmapped:NO];
    desc.storageMode=MTLStorageModeShared;
    desc.usage=MTLTextureUsageRenderTarget;
    id<MTLTexture> tex=[dev newTextureWithDescriptor:desc], full=[dev newTextureWithDescriptor:desc];
    id<MTLBuffer> sentinels=[dev newBufferWithLength:8 options:MTLResourceStorageModeShared];
    const uint32_t offset=12,words=s.stride*s.sh;
    id<MTLBuffer> live=[dev newBufferWithLength:(offset+words)*4 options:MTLResourceStorageModeShared];
    id<MTLBuffer> reference=[dev newBufferWithLength:words*4 options:MTLResourceStorageModeShared];
    uint32_t *actual=malloc(bytes), *control=malloc(bytes);
    REQUIRE(tex && full && sentinels && live && reference && actual && control);
    MTLRegion region=MTLRegionMake2D(0,0,s.dw,s.dh);
    ASurfaceRuntime *rt=asurf_new(1,4,1);
    ASurfaceRef surface,buffer={45,17};
    OK(asurf_create(rt,11,ASURF_OFFSCREEN,NULL,0,&surface));
    ASurfaceState state;
    OK(asurf_get_state(rt,&surface,ASURF_PENDING,&state));
    state.physical_width=s.sw;state.physical_height=s.sh;
    state.logical_width=((s.transform&1)?s.sh:s.sw)/s.scale;
    state.logical_height=((s.transform&1)?s.sw:s.sh)/s.scale;
    state.buffer_scale=s.scale;state.transform=s.transform;
    state.alpha_mode=s.alpha;state.pixel_format=400+s.source;
    OK(asurf_state(rt,&surface,&state));
    ASurfacePlanConfig cfg={surface,asurf_plan_layout(&state),s.stride,s.dw,s.dh,s.source,s.target,0};
    ASurfacePlan *plan=NULL;
    OK(asurf_plan_new(&cfg,&plan));
    ASurfacePlanGraphics graphics={0};
    ASurfacePlanTarget target={{71,9},6,0};
    unsigned draws=0;
    for (unsigned i=0;i<rounds+6;++i) @autoreleasepool {
        int redraw=i==1 || i==5;
        int idle=i==0 || i==3;
        if (i==5) {
            ++target.epoch;
            memset(actual,0xad,bytes);
            [tex replaceRegion:region mipmapLevel:0 withBytes:actual bytesPerRow:s.dw*4];
        }
        if (i) OK(asurf_attach(rt,&surface,&buffer,900+i));
        if (!idle && !redraw) {
            if (i==4) {
                ASurfaceRect r={1,1,3,4};
                OK(asurf_damage(rt,&surface,&r,ASURF_LOGICAL));
            } else {
                /* An adjacent pair, a hole and a separate bottom-right scissor. */
                ASurfaceRect rects[]={{1,1,5,3},{6,1,3,3},{(int)s.sw-7,(int)s.sh-6,7,6}};
                for (unsigned j=0;j<3;j++) OK(asurf_damage(rt,&surface,rects+j,ASURF_PHYSICAL));
            }
        }
        OK(asurf_request_frame(rt,&surface,1000+i));
        ASurfaceReceipt receipt;
        OK(asurf_commit(rt,&surface,&receipt));
        ASurfaceFrame f;
        OK(asurf_frame(rt,receipt.ticket,&f));
        if (i) {
            fill((uint32_t *)live.contents+offset,reference.contents,&s,&f.damage,i,redraw);
            OK(asurf_acquire(rt,receipt.ticket,900+i));
            OK(asurf_frame(rt,receipt.ticket,&f));
        }
        ASurfacePlanStep step;
        uint64_t start=now();
        OK(asurf_plan_prepare(plan,&f,&target,&step));
        uint64_t plan_ns=now()-start,warm_ns=0,encode_ns=0,full_ns=0,wall_ns=0,gpu_ns=0;
        ASurfacePlanSubmission sub={0};
        unsigned specialized=0,point=0;
        if (idle) {
            REQUIRE(step.action==(i?ASPLAN_KEEP:ASPLAN_CONTROL) && !step.count);
            REQUIRE(asurf_plan_encode(&graphics,plan,&step,NULL,NULL,NULL,0,&sub)==AG_PRESENT_IDLE);
            REQUIRE(!sub.count && graphics.compiles==(i?1u:0u));
        } else {
            REQUIRE(step.action==ASPLAN_DRAW && step.count && step.count<=2);
            if (redraw) REQUIRE((step.flags&ASPLAN_FULL) && step.pixels==s.dw*s.dh);
            else if (i!=4) REQUIRE(step.count==2 && (step.flags&ASPLAN_JOINED));
            ASurfacePlanViews v={buffer,target.texture,target.epoch,{NATIVE(live),offset,words},NATIVE(tex)};
            if (i==1 && !(s.transform&1)) {
                uint64_t t=now();
                OK(asurf_plan_warm(&graphics,plan,&step,pass,&v));
                warm_ns=now()-t;
            }
            id<MTLCommandBuffer> cb=[queue commandBuffer];
            REQUIRE(cb);
            const uint32_t flags=AG_PRESENT_BETWEEN_ENCODERS;
            if (i==1) {
                ASurfacePlanViews wrong=v;
                wrong.buffer.generation++;
                REQUIRE(asurf_plan_encode(&graphics,plan,&step,pass,NATIVE(cb),&wrong,flags,&sub)==AG_INVALID);
                wrong=v;wrong.epoch++;
                REQUIRE(asurf_plan_encode(&graphics,plan,&step,pass,NATIVE(cb),&wrong,flags,&sub)==AG_INVALID);
                REQUIRE(asurf_plan_encode(&graphics,plan,&step,pass,NATIVE(cb),&v,0,&sub)==AG_INVALID);
                REQUIRE(!sub.count);
                if (s.transform&1) REQUIRE(!graphics.image && !graphics.compiles);
            }
            memset(sentinels.contents,0,8);
            id<MTLBlitCommandEncoder> before=[cb blitCommandEncoder];
            [before fillBuffer:sentinels range:NSMakeRange(0,4) value:0xa5];
            [before endEncoding];
            AGPresentTicket *whole=NULL;
            AGPresentView ref={NATIVE(reference),0,words},none={0};
            uint64_t wall=now();
            for (unsigned arm=0;arm<2;arm++) {
                uint64_t t=now();
                if ((arm+i)&1) {
                    OK(asurf_plan_encode(&graphics,plan,&step,pass,NATIVE(cb),&v,flags,&sub));
                    encode_ns=now()-t;
                } else {
                    OK(ag_present_encode(pass,NATIVE(cb),NATIVE(full),graphics.image,
                        &graphics.desc,ref,none,flags,&whole));
                    full_ns=now()-t;
                }
            }
            REQUIRE(sub.count==step.count && asurf_plan_poll(&sub)==AG_PRESENT_PENDING);
            id<MTLBlitCommandEncoder> after=[cb blitCommandEncoder];
            [after fillBuffer:sentinels range:NSMakeRange(4,4) value:0x5a];
            [after endEncoding];
            REQUIRE(cb.status==MTLCommandBufferStatusNotEnqueued);
            [cb commit];[cb waitUntilCompleted];
            wall_ns=now()-wall;
            REQUIRE(cb.status==MTLCommandBufferStatusCompleted);
            if (cb.GPUEndTime>cb.GPUStartTime) gpu_ns=(uint64_t)((cb.GPUEndTime-cb.GPUStartTime)*1e9);
            const uint32_t *markers=sentinels.contents;
            REQUIRE(markers[0]==0xa5a5a5a5u && markers[1]==0x5a5a5a5au);
            OK(asurf_plan_poll(&sub));
            for (unsigned j=0;j<sub.count;j++) {
                AGPresentResult r;
                OK(ag_present_poll(sub.tickets[j],&r));
                specialized+=r.specialized;
                point+=ag_present_pointwise(sub.tickets[j])==1;
            }
            AGPresentResult result;
            OK(ag_present_poll(whole,&result));
            REQUIRE(result.pixels==s.dw*s.dh);
            ag_present_release(whole);
            asurf_plan_submission_drop(&sub);
            draws+=step.count;
        }
        if (i) {
            [tex getBytes:actual bytesPerRow:s.dw*4 fromRegion:region mipmapLevel:0];
            [full getBytes:control bytesPerRow:s.dw*4 fromRegion:region mipmapLevel:0];
            compare(&s,reference.contents,actual,control,i);
        }
        OK(asurf_present(rt,receipt.transaction,now()));
        ASurfaceCallbacks callbacks;
        OK(asurf_callbacks(rt,receipt.ticket,&callbacks));
        REQUIRE(callbacks.count==1 && callbacks.ids[0]==1000+i);
        OK(asurf_complete(rt,receipt.ticket));
        OK(asurf_plan_finish(rt,plan,&step));
        ASurfaceRelease release;
        OK(asurf_release(rt,receipt.ticket,&release));
        REQUIRE(release.emit==(i!=0));
        OK(asurf_retire(rt,receipt.ticket));
        target.base_ticket=receipt.ticket;
        fprintf(csv,"%s,%u,%u,%u,%u,%" PRIu64 ",%u,%u,%u,%u,%" PRIu64 ",%" PRIu64
                ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
                s.name,i,s.dw,s.dh,step.action,step.pixels,step.count,specialized,point,release.emit,
                plan_ns,warm_ns,encode_ns,full_ns,wall_ns,gpu_ns);
    }
    ASurfaceStats st;
    OK(asurf_stats(rt,&st));
    REQUIRE(graphics.compiles==1 && graphics.draws==draws && !st.frames && !st.buffers);
    REQUIRE(st.callbacks==rounds+6 && st.buffer_releases==rounds+5);
    asurf_plan_graphics_drop(&graphics);
    OK(asurf_plan_drop(plan));
    OK(asurf_destroy(rt,&surface));OK(asurf_drop(rt));
    free(actual);free(control);
}

int main(int argc,char **argv) {
    @autoreleasepool {
        REQUIRE(argc==4);
        unsigned rounds=(unsigned)strtoul(argv[3],NULL,10);
        REQUIRE(rounds>=1 && rounds<=64);
        id<MTLDevice> dev=MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> queue=[dev newCommandQueue];
        NSData *msl=[NSData dataWithContentsOfFile:@(argv[1])];
        REQUIRE(dev && queue && msl.length && ag_present_abi()==1);
        AGPresent *pass=NULL;
        OK(ag_present_new(NATIVE(dev),msl.bytes,msl.length,12,&pass));
        FILE *csv=fopen(argv[2],"wx");
        REQUIRE(csv);
        fprintf(csv,"scene,frame,width,height,action,pixels,draws,specialized,pointwise,released,"
                    "plan_ns,warm_ns,encode_ns,full_encode_ns,paired_wall_ns,paired_gpu_ns\n");
        const Scene scenes[]={
            {"xrgb",1920,1080,1920,1080,0,ASPLAN_BGRA8,ASPLAN_BGRA8,ASURF_ALPHA_OPAQUE,1920,2},
            {"twice",960,540,1920,1080,0,ASPLAN_RGBA8,ASPLAN_BGRA8,ASURF_ALPHA_STRAIGHT,967,1},
            {"fractional",243,137,365,206,0,ASPLAN_BGRA8,ASPLAN_RGBA8,ASURF_ALPHA_PREMULTIPLIED,248,1},
            {"down",71,51,47,39,0,ASPLAN_RGBA8,ASPLAN_RGBA8,ASURF_ALPHA_OPAQUE,77,1}
        };
        for (unsigned i=0;i<sizeof scenes/sizeof scenes[0];i++)
            @autoreleasepool {scene(queue,pass,scenes[i],csv,rounds);}
        for (unsigned t=0;t<8;t++) @autoreleasepool {
            char name[16];snprintf(name,sizeof name,"transform%u",t);
            Scene s={name,37,25,t&1?25:37,t&1?37:25,t,ASPLAN_BGRA8,ASPLAN_RGBA8,
                     ASURF_ALPHA_STRAIGHT,40,1};
            scene(queue,pass,s,csv,rounds);
        }
        REQUIRE(!ferror(csv) && !fclose(csv));
        AGPresentCaps caps;
        OK(ag_present_caps(pass,&caps));
        REQUIRE(!caps.in_flight);
        ag_present_release(pass);
        printf("{\"device\":\"%s\",\"scenes\":12,\"frames_per_scene\":%u,\"in_flight\":0}\n",
               dev.name.UTF8String,rounds+6);
    }
}
