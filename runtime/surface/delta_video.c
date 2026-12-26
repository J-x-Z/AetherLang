/* Synchronous one-in-flight VideoToolbox adapter. No Apple frameworks are
 * pulled into the portable delta library. All C callbacks finish before the
 * owning call returns. Inputs and outputs never share mutable storage. */
#include "adelta_video.h"
#include <CoreMedia/CoreMedia.h>
#include <CoreVideo/CoreVideo.h>
#include <VideoToolbox/VideoToolbox.h>
#include <stdlib.h>
#include <string.h>

#define ADV_MAGIC UINT32_C(0x31564441) /* ADV1, little-endian */
#define ADV_MAX_PARAM 4096u
#define ADV_MAX_SAMPLE (16u*1024u*1024u)

typedef struct {
    uint32_t magic,header,width,height,sps,pps,sample,key;
    uint64_t session,object,generation,sequence,base,checksum;
} VideoHeader;
_Static_assert(sizeof(VideoHeader)==80,"ADV1 header");
struct ADeltaVideo {
    ADeltaConfig c;
    ADeltaVideoOptions opt;
    ADeltaVideoStats stats;
    VTCompressionSessionRef encoder;
    VTDecompressionSessionRef decoder;
    CMVideoFormatDescriptionRef format;
    CMSampleBufferRef encoded;
    CVPixelBufferRef decoded,visible;
    uint8_t *wire;
    uint32_t capacity;
    OSStatus callback_status;
    int need_key;
};

uint32_t adelta_video_abi(void) {return 1;}

static uint64_t check(const VideoHeader *h,const uint8_t *body) {
    const uint8_t *p=(const uint8_t *)h;
    uint64_t val=1469598103934665603ull;
    for(size_t i=0;i<72;i++) val=(val^p[i])*1099511628211ull;
    for(size_t i=0;i<h->sps+h->pps+h->sample;i++) val=(val^body[i])*1099511628211ull;
    return val;
}
static uint32_t hardware(VTSessionRef s,CFStringRef name) {
    CFTypeRef value=NULL;
    if(VTSessionCopyProperty(s,name,NULL,&value) || !value) return ADELTA_VIDEO_HW_UNKNOWN;
    uint32_t hw=CFEqual(value,kCFBooleanTrue)?ADELTA_VIDEO_HW_YES:ADELTA_VIDEO_HW_NO;
    CFRelease(value);
    return hw;
}
static int supported(ADeltaVideo *v,uint32_t hw) {
    return v->opt.mode==ADELTA_VIDEO_AUTO ||
           (v->opt.mode==ADELTA_VIDEO_REQUIRE_HW && hw==ADELTA_VIDEO_HW_YES) ||
           (v->opt.mode==ADELTA_VIDEO_SOFTWARE && hw==ADELTA_VIDEO_HW_NO);
}
static CFDictionaryRef one(CFStringRef key,CFTypeRef value) {
    const void *keys[]={key},*values[]={value};
    return CFDictionaryCreate(NULL,keys,values,1,&kCFTypeDictionaryKeyCallBacks,
                              &kCFTypeDictionaryValueCallBacks);
}
static CFDictionaryRef specification(ADeltaVideo *v) {
    int tx=v->c.role==ADELTA_TX;
    if(v->opt.mode==ADELTA_VIDEO_REQUIRE_HW)
        return one(tx?kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder:
                      kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder,kCFBooleanTrue);
    return one(tx?kVTVideoEncoderSpecification_EnableHardwareAcceleratedVideoEncoder:
                  kVTVideoDecoderSpecification_EnableHardwareAcceleratedVideoDecoder,
               v->opt.mode==ADELTA_VIDEO_SOFTWARE?kCFBooleanFalse:kCFBooleanTrue);
}
static CFDictionaryRef attributes(void) {
    int32_t fmt=kCVPixelFormatType_32BGRA;
    CFNumberRef n=CFNumberCreate(NULL,kCFNumberSInt32Type,&fmt);
    if(!n) return NULL;
    CFDictionaryRef attrs=one(kCVPixelBufferPixelFormatTypeKey,n);
    CFRelease(n);
    return attrs;
}
static OSStatus set_number(VTSessionRef s,CFStringRef key,int32_t n) {
    CFNumberRef value=CFNumberCreate(NULL,kCFNumberSInt32Type,&n);
    if(!value) return kVTAllocationFailedErr;
    OSStatus status=VTSessionSetProperty(s,key,value);
    CFRelease(value);
    return status;
}
static void did_encode(void *user,void *ref,OSStatus status,VTEncodeInfoFlags flags,
                       CMSampleBufferRef sample) {
    (void)ref;
    ADeltaVideo *v=user;
    v->callback_status=status;
    if(!status && !(flags&kVTEncodeInfo_FrameDropped) && sample && !v->encoded)
        v->encoded=(CMSampleBufferRef)CFRetain(sample);
}
static void did_decode(void *user,void *ref,OSStatus status,VTDecodeInfoFlags flags,
                       CVImageBufferRef frame,CMTime pts,CMTime duration) {
    (void)ref;(void)pts;(void)duration;
    ADeltaVideo *v=user;
    v->callback_status=status;
    if(!status && !(flags&kVTDecodeInfo_FrameDropped) && frame && !v->decoded)
        v->decoded=CVPixelBufferRetain(frame);
}
static void close_decoder(ADeltaVideo *v) {
    if(v->decoder) {VTDecompressionSessionInvalidate(v->decoder);CFRelease(v->decoder);}
    if(v->format) CFRelease(v->format);
    v->decoder=NULL;v->format=NULL;
    CVPixelBufferRelease(v->decoded);v->decoded=NULL;
}
static void release_visible(ADeltaVideo *v) {
    if(v->visible) {
        CVPixelBufferUnlockBaseAddress(v->visible,kCVPixelBufferLock_ReadOnly);
        CVPixelBufferRelease(v->visible);
        v->visible=NULL;
    }
}
void adelta_video_drop(ADeltaVideo *v) {
    if(!v) return;
    if(v->encoder) {VTCompressionSessionInvalidate(v->encoder);CFRelease(v->encoder);}
    if(v->encoded) CFRelease(v->encoded);
    release_visible(v);
    close_decoder(v);
    free(v->wire);free(v);
}

static int open_encoder(ADeltaVideo *v) {
    CFDictionaryRef spec=specification(v),attrs=attributes();
    OSStatus e=kVTAllocationFailedErr;
    if(spec && attrs) e=VTCompressionSessionCreate(NULL,v->c.width,v->c.height,kCMVideoCodecType_H264,
                            spec,attrs,NULL,did_encode,v,&v->encoder);
    if(attrs) CFRelease(attrs);
    if(spec) CFRelease(spec);
    VTCompressionSessionRef s=v->encoder;
    if(!e) e=VTSessionSetProperty(s,kVTCompressionPropertyKey_RealTime,kCFBooleanTrue);
    if(!e) e=VTSessionSetProperty(s,kVTCompressionPropertyKey_AllowFrameReordering,kCFBooleanFalse);
    if(!e) e=set_number(s,kVTCompressionPropertyKey_MaxKeyFrameInterval,v->opt.key_interval);
    if(!e) e=set_number(s,kVTCompressionPropertyKey_ExpectedFrameRate,v->opt.fps);
    if(!e) e=set_number(s,kVTCompressionPropertyKey_AverageBitRate,v->opt.bitrate);
    if(!e) e=VTCompressionSessionPrepareToEncodeFrames(s);
    if(e) return ADELTA_UNAVAILABLE;
    v->stats.hardware=hardware(s,kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder);
    return supported(v,v->stats.hardware)?0:ADELTA_UNAVAILABLE;
}
int32_t adelta_video_new(const ADeltaConfig *c,const ADeltaVideoOptions *o,ADeltaVideo **out) {
    if(!out) return ADELTA_INVALID;
    *out=NULL;
    if(!c || !o || !c->session || !c->object || !c->generation ||
       (c->role!=ADELTA_TX && c->role!=ADELTA_RX) || c->width<16 || c->height<16 ||
       (c->width|c->height)&1u || c->width>4096 || c->height>4096 || c->width*c->height>4096u*2160 ||
       !o->fps || o->fps>240 || !o->bitrate || o->bitrate>1000000000u ||
       !o->key_interval || o->key_interval>3600 || o->mode>ADELTA_VIDEO_SOFTWARE) return ADELTA_INVALID;
    uint32_t bytes=c->width*c->height*4;
    uint32_t cap=bytes<ADV_MAX_SAMPLE?bytes:ADV_MAX_SAMPLE;
    cap+=sizeof(VideoHeader)+2*ADV_MAX_PARAM;
    if(c->budget<sizeof(ADeltaVideo)+cap+bytes) return ADELTA_BUDGET;
    ADeltaVideo *v=calloc(1,sizeof(*v));
    if(!v) return ADELTA_NOMEM;
    v->c=*c;v->opt=*o;v->capacity=cap;v->need_key=1;
    v->stats.hardware=ADELTA_VIDEO_HW_UNKNOWN;
    if(c->role==ADELTA_TX) {
        v->wire=malloc(cap);
        if(!v->wire) {adelta_video_drop(v);return ADELTA_NOMEM;}
        int status=open_encoder(v);
        if(status) {adelta_video_drop(v);return status;}
    }
    *out=v;
    return 0;
}
int32_t adelta_video_stats(const ADeltaVideo *v,ADeltaVideoStats *out) {
    if(!v || !out) return ADELTA_INVALID;
    *out=v->stats;
    return 0;
}

// Validate 4-byte AVCC lengths, disallow parameter set changes in-band,
// and require a real IDR before opening or restarting a decoder.
static int nal_key(const uint8_t *p,uint32_t bytes) {
    int idr=0,slice=0;
    while(bytes) {
        if(bytes<5) return -1;
        uint32_t n=((uint32_t)p[0]<<24)|((uint32_t)p[1]<<16)|((uint32_t)p[2]<<8)|p[3];
        if(!n || n>bytes-4 || (p[4]&128)) return -1;
        unsigned kind=p[4]&31;
        if(kind==5) idr=1;
        else if(kind==1) slice=1;
        else if(kind!=6 && kind!=9 && kind!=12) return -1;
        p+=n+4;bytes-=n+4;
    }
    return idr==slice?-1:idr;
}
static int packetize(ADeltaVideo *v,uint64_t sequence,ADeltaPacket *out) {
    CMSampleBufferRef sample=v->encoded;
    if(!sample || !CMSampleBufferDataIsReady(sample) || CMSampleBufferGetNumSamples(sample)!=1)
        return ADELTA_STATE;
    CMVideoFormatDescriptionRef fmt=CMSampleBufferGetFormatDescription(sample);
    CMBlockBufferRef data=CMSampleBufferGetDataBuffer(sample);
    const uint8_t *sps=NULL,*pps=NULL;
    size_t ns=0,np=0,count=0;
    int prefix=0;
    if(!fmt || !data ||
       CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt,0,&sps,&ns,&count,&prefix) ||
       count!=2 || prefix!=4 ||
       CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt,1,&pps,&np,NULL,NULL) ||
       !ns || ns>ADV_MAX_PARAM || !np || np>ADV_MAX_PARAM) return ADELTA_FORMAT;
    size_t bytes=CMBlockBufferGetDataLength(data);
    if(!bytes || bytes>ADV_MAX_SAMPLE || bytes+ns+np+sizeof(VideoHeader)>v->capacity) return ADELTA_BOUNDS;
    uint8_t *body=v->wire+sizeof(VideoHeader);
    /* Reserve room for SPS/PPS only on sync samples. Verify against the actual NALs. */
    CFArrayRef list=CMSampleBufferGetSampleAttachmentsArray(sample,false);
    CFDictionaryRef meta=list && CFArrayGetCount(list)?CFArrayGetValueAtIndex(list,0):NULL;
    CFTypeRef non_sync=meta?CFDictionaryGetValue(meta,kCMSampleAttachmentKey_NotSync):NULL;
    int key=!non_sync || !CFEqual(non_sync,kCFBooleanTrue);
    if(!key && v->need_key) return ADELTA_STATE;
    if(key) {memcpy(body,sps,ns);memcpy(body+ns,pps,np);}
    else {ns=0;np=0;}
    if(CMBlockBufferCopyDataBytes(data,0,bytes,body+ns+np) ||
       nal_key(body+ns+np,(uint32_t)bytes)!=key) return ADELTA_FORMAT;
    VideoHeader h={ADV_MAGIC,sizeof h,v->c.width,v->c.height,(uint32_t)ns,(uint32_t)np,
                   (uint32_t)bytes,key,v->c.session,v->c.object,v->c.generation,sequence,
                   key?0:v->stats.sequence,0};
    h.checksum=check(&h,body);
    memcpy(v->wire,&h,sizeof h);
    *out=(ADeltaPacket){v->wire,sizeof h+ns+np+bytes};
    v->stats.sequence=sequence;v->stats.base=h.base;v->stats.key=key;
    v->stats.packet_bytes=out->bytes;
    v->stats.copied_bytes=(uint64_t)v->c.width*v->c.height*4+ns+np+bytes;
    v->need_key=0;
    return 0;
}
static int copy_input(ADeltaVideo *v,const ADeltaView *src,CVPixelBufferRef *out) {
    uint64_t end=(uint64_t)src->offset+(uint64_t)(v->c.height-1)*src->pitch+v->c.width;
    if(!src->pixels || ((uintptr_t)src->pixels&3) || src->pitch<v->c.width ||
       end>src->words || end>(UINTPTR_MAX-(uintptr_t)src->pixels)/4) return ADELTA_BOUNDS;
    CVPixelBufferPoolRef pool=VTCompressionSessionGetPixelBufferPool(v->encoder);
    CVPixelBufferRef b=NULL;
    if(!pool || CVPixelBufferPoolCreatePixelBuffer(NULL,pool,&b)) return ADELTA_NOMEM;
    if(CVPixelBufferLockBaseAddress(b,0)) {CVPixelBufferRelease(b);return ADELTA_STATE;}
    int status=0;
    size_t stride=CVPixelBufferGetBytesPerRow(b);
    uint8_t *dst=CVPixelBufferGetBaseAddress(b);
    if(!dst || stride<v->c.width*4 || CVPixelBufferGetPixelFormatType(b)!=kCVPixelFormatType_32BGRA ||
       CVPixelBufferGetWidth(b)!=v->c.width || CVPixelBufferGetHeight(b)!=v->c.height)
        status=ADELTA_FORMAT;
    for(size_t y=0;!status && y<v->c.height;y++) {
        const uint32_t *row=src->pixels+src->offset+y*src->pitch;
        for(unsigned x=0;x<v->c.width;x++)
            if((row[x]>>24)!=255) {status=ADELTA_FORMAT;break;}
        if(!status) memcpy(dst+y*stride,row,v->c.width*4);
    }
    CVPixelBufferUnlockBaseAddress(b,0);
    if(status) CVPixelBufferRelease(b);else *out=b;
    return status;
}
int32_t adelta_video_encode(void *user,const ADeltaConfig *c,const ADeltaFrame *f,
                            const ADeltaView *input,ADeltaPacket *out) {
    ADeltaVideo *v=user;
    if(!v || !c || !f || !input || !out || !v->encoder || c->role!=ADELTA_TX ||
       f->flags>ADELTA_KEY || f->scroll_y || f->sequence>INT64_MAX) return ADELTA_INVALID;
    if(c->width!=v->c.width || c->height!=v->c.height || c->session!=v->c.session ||
       c->object!=v->c.object || c->generation!=v->c.generation ||
       f->sequence<=v->stats.sequence) return ADELTA_STALE;
    CVPixelBufferRef b=NULL;
    int rc=copy_input(v,input,&b);
    if(rc) return rc;
    if(f->flags&ADELTA_KEY) v->need_key=1;
    CFDictionaryRef options=v->need_key?one(kVTEncodeFrameOptionKey_ForceKeyFrame,kCFBooleanTrue):NULL;
    if(v->need_key && !options) {CVPixelBufferRelease(b);return ADELTA_NOMEM;}
    v->callback_status=0;
    OSStatus e=VTCompressionSessionEncodeFrame(v->encoder,b,CMTimeMake(f->sequence,v->opt.fps),
        CMTimeMake(1,v->opt.fps),options,NULL,NULL);
    if(options) CFRelease(options);
    CVPixelBufferRelease(b);
    if(!e) e=VTCompressionSessionCompleteFrames(v->encoder,kCMTimeInvalid);
    if(e) {
        /* Drain or invalidate before freeing callback-held objects. */
        VTCompressionSessionInvalidate(v->encoder);
        CFRelease(v->encoder);v->encoder=NULL;
    }
    v->stats.native_status=e?e:v->callback_status;
    rc=v->stats.native_status?ADELTA_STATE:packetize(v,f->sequence,out);
    if(v->encoded) {CFRelease(v->encoded);v->encoded=NULL;}
    if(rc) v->need_key=1;
    return rc;
}

static int open_decoder(ADeltaVideo *v,const VideoHeader *h,const uint8_t *body) {
    const uint8_t *sets[]={body,body+h->sps};
    size_t lens[]={h->sps,h->pps};
    CMVideoFormatDescriptionRef fmt=NULL;
    OSStatus e=CMVideoFormatDescriptionCreateFromH264ParameterSets(NULL,2,sets,lens,4,&fmt);
    if(e || !fmt) return ADELTA_FORMAT;
    CMVideoDimensions dims=CMVideoFormatDescriptionGetDimensions(fmt);
    if(dims.width!=(int32_t)h->width || dims.height!=(int32_t)h->height) {
        CFRelease(fmt);return ADELTA_FORMAT;
    }
    if(v->decoder && CMFormatDescriptionEqual(v->format,fmt)) {CFRelease(fmt);return 0;}
    CFDictionaryRef spec=specification(v),attrs=attributes();
    VTDecompressionSessionRef s=NULL;
    VTDecompressionOutputCallbackRecord callback={did_decode,v};
    e=spec && attrs?VTDecompressionSessionCreate(NULL,fmt,spec,attrs,&callback,&s):kVTAllocationFailedErr;
    if(attrs) CFRelease(attrs);
    if(spec) CFRelease(spec);
    uint32_t hw=e?ADELTA_VIDEO_HW_UNKNOWN:hardware(s,kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder);
    if(e || !supported(v,hw)) {
        if(s) {VTDecompressionSessionInvalidate(s);CFRelease(s);}
        CFRelease(fmt);v->stats.native_status=e;
        return ADELTA_UNAVAILABLE;
    }
    close_decoder(v);
    v->decoder=s;v->format=fmt;v->stats.hardware=hw;
    return 0;
}

static int submit(ADeltaVideo *v,const VideoHeader *h,const uint8_t *sample) {
    CMBlockBufferRef data=NULL;
    CMSampleBufferRef buffer=NULL;
    size_t size=h->sample;
    CMSampleTimingInfo time={CMTimeMake(1,v->opt.fps),CMTimeMake(h->sequence,v->opt.fps),kCMTimeInvalid};
    OSStatus e=CMBlockBufferCreateWithMemoryBlock(NULL,NULL,size,kCFAllocatorDefault,NULL,0,size,0,&data);
    if(!e) e=CMBlockBufferReplaceDataBytes(sample,data,0,size);
    if(!e) e=CMSampleBufferCreateReady(NULL,data,v->format,1,1,&time,1,&size,&buffer);
    v->callback_status=0;
    if(!e) e=VTDecompressionSessionDecodeFrame(v->decoder,buffer,0,NULL,NULL);
    if(!e) e=VTDecompressionSessionWaitForAsynchronousFrames(v->decoder);
    if(buffer) CFRelease(buffer);
    if(data) CFRelease(data);
    v->stats.native_status=e?e:v->callback_status;
    CVPixelBufferRef b=v->decoded;
    if(v->stats.native_status || !b) return ADELTA_CORRUPT;
    if(CVPixelBufferGetWidth(b)!=h->width || CVPixelBufferGetHeight(b)!=h->height ||
       CVPixelBufferGetPixelFormatType(b)!=kCVPixelFormatType_32BGRA ||
       CVPixelBufferIsPlanar(b)) return ADELTA_FORMAT;
    if(CVPixelBufferLockBaseAddress(b,kCVPixelBufferLock_ReadOnly)) return ADELTA_STATE;
    size_t stride=CVPixelBufferGetBytesPerRow(b);
    if(!CVPixelBufferGetBaseAddress(b) || stride<h->width*4 || stride>UINT32_MAX ||
       (stride&3) || CVPixelBufferGetDataSize(b)<stride*h->height) {
        CVPixelBufferUnlockBaseAddress(b,kCVPixelBufferLock_ReadOnly);
        return ADELTA_FORMAT;
    }
    return 0;
}

int32_t adelta_video_decode(ADeltaVideo *v,const ADeltaPacket *packet,ADeltaView *out) {
    if(!v || !packet || !out || !packet->data || v->c.role!=ADELTA_RX) return ADELTA_INVALID;
    if(packet->bytes<sizeof(VideoHeader) || packet->bytes>v->capacity ||
       (uintptr_t)packet->data>UINTPTR_MAX-packet->bytes) return ADELTA_BOUNDS;
    VideoHeader h;
    memcpy(&h,packet->data,sizeof h);
    const uint8_t *body=packet->data+sizeof h;
    if(h.magic!=ADV_MAGIC || h.header!=sizeof h || h.width!=v->c.width || h.height!=v->c.height ||
       h.key>1 || h.sps>ADV_MAX_PARAM || h.pps>ADV_MAX_PARAM || !h.sample ||
       h.sample>ADV_MAX_SAMPLE || sizeof h+h.sps+h.pps+h.sample!=packet->bytes ||
       (h.key?(!h.sps || !h.pps || h.base):(h.sps || h.pps || !h.base))) return ADELTA_FORMAT;
    if(h.session!=v->c.session || h.object!=v->c.object || h.generation!=v->c.generation ||
       h.sequence>INT64_MAX || h.sequence<=v->stats.sequence ||
       (!h.key && (v->need_key || h.base!=v->stats.sequence))) return ADELTA_STALE;
    if(h.checksum!=check(&h,body)) return ADELTA_CORRUPT;
    const uint8_t *sample=body+h.sps+h.pps;
    if(nal_key(sample,h.sample)!=(int)h.key) return ADELTA_FORMAT;
    if(h.key) {
        if((body[0]&31)!=7 || (body[h.sps]&31)!=8) return ADELTA_FORMAT;
        int status=open_decoder(v,&h,body);
        if(status) return status;
    }
    int rc=submit(v,&h,sample);
    if(rc) {
        close_decoder(v);v->need_key=1;
        return rc;
    }
    release_visible(v);
    v->visible=v->decoded;v->decoded=NULL;
    size_t pitch=CVPixelBufferGetBytesPerRow(v->visible)/4;
    *out=(ADeltaView){CVPixelBufferGetBaseAddress(v->visible),pitch*h.height,0,0,0,(uint32_t)pitch};
    v->need_key=0;
    v->stats.sequence=h.sequence;v->stats.base=h.base;v->stats.key=h.key;
    v->stats.packet_bytes=packet->bytes;v->stats.copied_bytes=h.sample;
    return 0;
}
