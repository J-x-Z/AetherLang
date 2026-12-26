/* ADV1/ADL1 -> bound in-process ATransport channel -> decoded BGRA ->
 * offscreen ag_present. The render oracle compares every decoded pixel.
 * Input-vs-decoder PSNR measures the separate lossy H.264 step. */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include "adelta_video.h"
#include "atransport.h"
#include "gfx_present.h"
#include <assert.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#define OK(expr) do {int status_=(expr); if(status_) {fprintf(stderr,"%d: %s -> %d\n",__LINE__,#expr,status_);abort();}} while(0)
#define REF(x) ((__bridge void *)(x))
enum { W=640,H=360,P=656,O=8,RAW=W*H*4,LOSSLESS_ONLY=3 };
static uint64_t now(void) {return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);}
typedef struct {
    ADeltaVideo *video;
    ADelta *delta;
    ADeltaView visible;
    int result;
    uint64_t decode_ns;
} Sink;

static int32_t receive(void *opaque,uint32_t mode,const uint8_t *data,uint32_t n) {
    Sink *sink=opaque;
    ADeltaPacket pkt={data,n};
    uint64_t start=now();
    if(mode==ATR_COMPRESS) sink->result=adelta_video_decode(sink->video,&pkt,&sink->visible);
    else {
        assert(mode==ATR_STAGE);
        sink->result=adelta_decode(sink->delta,&pkt,NULL,NULL);
        if(!sink->result) sink->result=adelta_view(sink->delta,&sink->visible);
    }
    sink->decode_ns=now()-start;
    return sink->result?ATR_FORMAT:0;
}
static int send_packet(ATransport *channel,const ADeltaPacket *pkt,int video) {
    unsigned mode=video?ATR_COMPRESS:ATR_STAGE;
    ATransportOffer offer={ATR_BIT(ATR_STREAM),ATR_BIT(mode),ATR_BIT(ATR_BUFFER),ATR_CAN_COMPRESS};
    ATransportRequest req={video?RAW:pkt->bytes,0,video?pkt->bytes:0,ATR_BUFFER,1,ATR_STREAM,mode,0,0};
    ATransportRoute route={.path=ATR_STREAM,.mode=mode,.kinds=ATR_BIT(ATR_BUFFER)};
    ATransportPlan plan;
    OK(atr_select(channel,&offer,&offer,&req,&route,1,&plan));
    assert(plan.payload_bytes==pkt->bytes && pkt->bytes<=UINT32_MAX);
    return atr_send(channel,&plan,pkt->data,(uint32_t)pkt->bytes);
}

static void generate(uint32_t *p,unsigned frame) {
    for(unsigned y=0;y<H;y++) for(unsigned x=0;x<W;x++) {
        unsigned r=40+((x+frame*3)%W)*160/W;
        unsigned g=30+((y+frame*2)%H)*180/H;
        unsigned b=80+(x+y)/12;
        if(x>=frame*7%520 && x<frame*7%520+100 && y>=100 && y<200) {r=205;g=60;b=45;}
        p[O+y*P+x]=0xff000000u|(r<<16)|(g<<8)|b;
    }
    if(frame==15) p[O+P+1]&=0x7fffffff; /* Transparency must use ADL1. */
}
static uint64_t distortion(const uint32_t *input,const ADeltaView *output) {
    uint64_t sse=0;
    for(unsigned y=0;y<H;y++) for(unsigned x=0;x<W;x++) {
        uint32_t a=input[O+y*P+x],b=output->pixels[output->offset+y*output->pitch+x];
        assert((a>>24)==(b>>24));
        for(int shift=0;shift<24;shift+=8) {
            int d=(int)((a>>shift)&255)-(int)((b>>shift)&255);
            sse+=d*d;
        }
    }
    return sse;
}
static void malformed(Sink *sink,const ADeltaPacket *pkt) {
    ADeltaView discarded;
    ADeltaPacket short_packet={pkt->data,pkt->bytes-1};
    assert(adelta_video_decode(sink->video,&short_packet,&discarded)==ADELTA_FORMAT);
    uint8_t *copy=malloc(pkt->bytes);assert(copy);memcpy(copy,pkt->data,pkt->bytes);
    ADeltaPacket altered={copy,pkt->bytes};
    copy[48]^=4;
    assert(adelta_video_decode(sink->video,&altered,&discarded)==ADELTA_STALE);
    copy[48]^=4;copy[pkt->bytes-1]^=2;
    assert(adelta_video_decode(sink->video,&altered,&discarded)==ADELTA_CORRUPT);
    free(copy);
}

static void draw(AGPresent *present,AGImage *plan,const AGImageDesc *desc,id<MTLCommandQueue> q,
                 id<MTLBuffer> staging,id<MTLTexture> target,const ADeltaView *v) {
    uint32_t *dst=staging.contents;
    for(unsigned y=0;y<H;y++) memcpy(dst+y*W,v->pixels+v->offset+y*v->pitch,W*4);
    id<MTLCommandBuffer> command=[q commandBuffer];
    AGPresentTicket *ticket=NULL;
    OK(ag_present_encode(present,REF(command),REF(target),plan,desc,
                         (AGPresentView){REF(staging),0,W*H},(AGPresentView){0},
                         AG_PRESENT_BETWEEN_ENCODERS,&ticket));
    [command commit];[command waitUntilCompleted];
    assert(command.status==MTLCommandBufferStatusCompleted);
    AGPresentResult result;
    OK(ag_present_poll(ticket,&result));
    assert(!result.fault && result.pixels==W*H);
    ag_present_release(ticket);
}
static int run(const char *shader,const char *csv_path,unsigned mode,unsigned frames) {
    ADeltaConfig cfg={101,202,303,16*1024*1024,W,H,32,ADELTA_VIDEO,20,0,ADELTA_TX,1};
    ADeltaVideoOptions opt={30,4000000,60,mode};
    ADeltaVideo *tx=NULL;
    Sink sink={0};
    ADelta *lossless=NULL;
    ADeltaVideoEncode encode=adelta_video_encode;
    assert(adelta_video_abi()==1 && ag_present_abi()==1 && atr_abi()==1);
    if(mode!=LOSSLESS_ONLY) {
        ADeltaConfig small=cfg;small.budget=4096;
        assert(adelta_video_new(&small,&opt,&tx)==ADELTA_BUDGET && !tx);
        int opening=adelta_video_new(&cfg,&opt,&tx);
        if(opening==ADELTA_UNAVAILABLE) {
            printf("{\"available\":false,\"stage\":\"encoder\",\"code\":%d}\n",opening);
            return 0;
        }
        OK(opening);
        cfg.role=ADELTA_RX;OK(adelta_video_new(&cfg,&opt,&sink.video));
        cfg.role=ADELTA_TX;
    }
    OK(adelta_new(&cfg,&lossless));cfg.role=ADELTA_RX;
    OK(adelta_new(&cfg,&sink.delta));cfg.role=ADELTA_TX;
    ATransport *channel;
    OK(atr_open(1,&channel));
    ATransportChannel binding={ATR_STREAM,ATR_BIT(ATR_COMPRESS)|ATR_BIT(ATR_STAGE),ATR_BIT(ATR_BUFFER),
                               ATR_CAN_COMPRESS,&sink,receive};
    OK(atr_bind(channel,&binding));
    NSData *msl=[NSData dataWithContentsOfFile:[NSString stringWithUTF8String:shader]];
    id<MTLDevice> device=MTLCreateSystemDefaultDevice();
    id<MTLCommandQueue> queue=[device newCommandQueue];
    id<MTLBuffer> staging=[device newBufferWithLength:RAW options:MTLResourceStorageModeShared];
    MTLTextureDescriptor *td=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                width:W height:H mipmapped:NO];
    td.usage=MTLTextureUsageRenderTarget;
    td.storageMode=MTLStorageModeShared;
    id<MTLTexture> target=[device newTextureWithDescriptor:td];
    assert(msl.length && device && queue && staging && target);
    AGPresent *present;
    AGImageDesc desc;
    AGImage *image;
    OK(ag_present_new(REF(device),msl.bytes,msl.length,1,&present));
    OK(ag_image_init(&desc,W,H,W,H));desc.ops=AG_READ_BGRA;
    OK(ag_image_compile(&desc,AG_FUSED,0,&image));
    OK(ag_present_warm(present,image,&desc,REF(target)));
    uint32_t *pixels=calloc(P*H+O,4),*actual=malloc(RAW);
    assert(pixels && actual);
    ADeltaView source={pixels,P*H+O,0,0,O,P};
    ADeltaOffer offer={ADELTA_HW_VIDEO,1000,50,0,500,20000};
    assert(adelta_route(&cfg,&offer)==ADELTA_ROUTE_VIDEO);
    FILE *csv=fopen(csv_path,"w");assert(csv);
    fprintf(csv,"sequence,video,key,wire_bytes,codec_copy_bytes,render_copy_bytes,encode_ns,send_ns,"
                "decode_ns,ack_ns,present_ns,total_ns,rgb_sse\n");
    unsigned videos=0,keys=0,exact=0,stale=0,lost=0,alpha=0;
    ADeltaVideoStats enc={0},dec={0};
    int decoder_missing=0;
    for(unsigned i=1;i<=frames;i++) @autoreleasepool {
        generate(pixels,i);
        int video=tx && i!=24;
        ADeltaFrame frame={i,i==10 || i==16 || i==25?ADELTA_KEY:0,0};
        ADeltaPacket pkt;
        uint64_t start=now(),copied=0;
        unsigned key=0;
        if(video) {
            int rc=encode(tx,&cfg,&frame,&source,&pkt);
            if(i==15) {assert(rc==ADELTA_FORMAT);video=0;alpha++;}
            else {
                OK(rc);
                OK(adelta_video_stats(tx,&enc));
                assert(enc.sequence==i && enc.packet_bytes==pkt.bytes && !enc.native_status);
                key=enc.key;
                if(i==1 || frame.flags) assert(key);
                if(i==8) {lost++;continue;}
            }
        }
        if(!video) {
            frame.flags=ADELTA_KEY;
            OK(adelta_encode(lossless,&frame,&source,NULL,0,&pkt,NULL));
            key=1;
        }
        uint64_t after_encode=now();
        if(video && i==4) {
            uint32_t prior=sink.visible.pixels[0];
            malformed(&sink,&pkt);
            assert(sink.visible.pixels[0]==prior);
        }
        uint64_t before_send=now();
        int rc=send_packet(channel,&pkt,video);
        uint64_t after_send=now();
        if(video && sink.result==ADELTA_UNAVAILABLE && i==1) {decoder_missing=1;break;}
        if(video && i==9 && !key) {
            assert(rc==ATR_FORMAT && sink.result==ADELTA_STALE);stale++;continue;
        }
        OK(rc);
        uint64_t ack=0;
        if(video) {
            OK(adelta_video_stats(sink.video,&dec));
            assert(dec.sequence==i && dec.key==enc.key && dec.base==enc.base && !dec.native_status);
            copied=enc.copied_bytes+dec.copied_bytes;
            videos++;keys+=key;
        } else {
            ADeltaStats a,b;
            uint64_t before_ack=now();
            OK(adelta_finish(lossless,i,1));ack=now()-before_ack;
            OK(adelta_stats(lossless,&a));OK(adelta_stats(sink.delta,&b));
            copied=a.copied_bytes+b.copied_bytes;
            exact++;
        }
        uint64_t before_draw=now();
        draw(present,image,&desc,queue,staging,target,&sink.visible);
        uint64_t end=now();
        [target getBytes:actual bytesPerRow:W*4 fromRegion:MTLRegionMake2D(0,0,W,H) mipmapLevel:0];
        assert(!memcmp(actual,staging.contents,RAW));
        uint64_t sse=distortion(pixels,&sink.visible);
        assert(video || !sse);
        uint64_t total=after_encode-start+after_send-before_send+ack+end-before_draw;
        fprintf(csv,"%u,%u,%u,%"PRIu64",%"PRIu64",%u,%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64
                ",%"PRIu64",%"PRIu64",%"PRIu64"\n",i,video,key,pkt.bytes,copied,RAW,
                after_encode-start,after_send-before_send,sink.decode_ns,ack,end-before_draw,total,sse);
    }
    fclose(csv);
    ATransportStats st;
    OK(atr_stats(channel,&st));
    assert(st.sent==videos+exact);
    struct rusage rss;
    assert(!getrusage(RUSAGE_SELF,&rss) && rss.ru_maxrss<512*1024*1024);
    if(decoder_missing) printf("{\"available\":false,\"stage\":\"decoder\",\"code\":-8}\n");
    else {
        assert(videos+exact+stale+lost==frames);
        if(tx) assert(videos>keys && keys>=4 && exact==2 && alpha==1 && lost==1);
        printf("{\"available\":true,\"width\":%d,\"height\":%d,\"video\":%u,\"keys\":%u,"
               "\"lossless\":%u,\"alpha_fallback\":%u,\"lost\":%u,\"stale\":%u,"
               "\"hardware_encoder\":%u,\"hardware_decoder\":%u,\"render_verified\":%"PRIu64
               ",\"wire_bytes\":%"PRIu64",\"peak_rss\":%ld}\n",W,H,videos,keys,exact,alpha,lost,
               stale,enc.hardware,dec.hardware,st.sent,st.wire_bytes,rss.ru_maxrss);
    }
    free(actual);free(pixels);
    ag_image_drop(image);ag_present_release(present);
    OK(atr_close(channel));
    adelta_drop(sink.delta);adelta_drop(lossless);
    adelta_video_drop(sink.video);adelta_video_drop(tx);
    return 0;
}
int main(int argc,char **argv) {
    if(argc!=5) return 2;
    unsigned mode=atoi(argv[3]),frames=atoi(argv[4]);
    if(mode>3 || frames<26 || frames>600) return 2;
    @autoreleasepool {return run(argv[1],argv[2],mode,frames);}
}
