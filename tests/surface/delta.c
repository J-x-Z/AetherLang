#include "adelta.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define OK(expr) do { int rc=(expr); if(rc) { fprintf(stderr,"%d: %s -> %d\n",__LINE__,#expr,rc); abort(); } } while(0)
#define MIB (1024u*1024u)
enum { W=131,H=89,P=144,O=7 };
static uint32_t seed=20261226;
static uint32_t next(void) {
    seed=seed*1664525u+1013904223u;
    return seed;
}
static uint64_t sum(uint64_t s,const uint8_t *p,size_t n) {
    while (n>=8) {
        uint64_t word;
        memcpy(&word,p,8);
        s=(s^word)*1099511628211ull;
        p+=8;n-=8;
    }
    while(n--) s=(s^*p++)*1099511628211ull;
    return s;
}
static void reseal(uint8_t *wire,size_t bytes) {
    uint64_t h=sum(sum(1469598103934665603ull,wire,104),wire+112,bytes-112);
    memcpy(wire+104,&h,8);
}
static void word(uint8_t *p,uint32_t v) { memcpy(p,&v,4); }
static void compare(ADelta *rx,const ADeltaView *v,unsigned w,unsigned h) {
    ADeltaView out;
    OK(adelta_view(rx,&out));
    for(unsigned y=0;y<h;y++)
        assert(!memcmp(v->pixels+v->offset+y*v->pitch,out.pixels+out.offset+y*out.pitch,w*4));
}
static void pair(ADeltaConfig c,ADelta **tx,ADelta **rx) {
    c.role=ADELTA_TX; OK(adelta_new(&c,tx));
    c.role=ADELTA_RX; OK(adelta_new(&c,rx));
}
static ADeltaStats send_frame(ADelta *tx,ADelta *rx,const ADeltaView *v,ADeltaFrame f,
                             const ADeltaRect *rects,unsigned n,unsigned w,unsigned h) {
    ADeltaPacket pkt;
    ADeltaStats t,r;
    OK(adelta_encode(tx,&f,v,rects,n,&pkt,&t));
    assert(pkt.bytes==t.wire_bytes && !memcmp(pkt.data,"ADL1",4));
    OK(adelta_decode(rx,&pkt,v,&r));
    assert(r.mode==t.mode && r.codec==t.codec && r.raw_bytes==t.raw_bytes && r.base==t.base);
    OK(adelta_finish(tx,f.sequence,1));
    OK(adelta_stats(tx,&t));
    assert(t.sequence==r.sequence && t.copied_bytes>=r.copied_bytes);
    compare(rx,v,w,h);
    return t;
}
static void policy_check(ADeltaConfig c) {
    ADelta *p=NULL;
    assert(adelta_abi()==1 && adelta_required(NULL)==0);
    for(unsigned scene=0;scene<9;scene++) {
        c.scene=scene;
        ADeltaPolicy info;
        OK(adelta_policy(&c,&info));
        assert(info.tile>0 && info.dense_percent<=100 && info.mbps>0);
    }
    ADeltaOffer o={ADELTA_GPU_DIFF|ADELTA_HW_VIDEO,900,150,20,3,128};
    assert(adelta_route(&c,&o)==ADELTA_ROUTE_GPU);
    c.scene=ADELTA_GAME;c.mbps=10;
    assert(adelta_route(&c,&o)==ADELTA_ROUTE_VIDEO);
    o.available|=ADELTA_READY;
    assert(adelta_route(&c,&o)==ADELTA_ROUTE_SHARED);
    o.changed_permille=1001;
    assert(adelta_route(&c,&o)==ADELTA_INVALID);
    c.tile=8;assert(adelta_new(&c,&p)==ADELTA_INVALID && !p);
    c.tile=0;c.width=16384;c.height=16384;
    assert(adelta_new(&c,&p)==ADELTA_INVALID && !p);
    c.width=3840;c.height=2160;c.budget=8*MIB;
    assert(adelta_new(&c,&p)==ADELTA_BUDGET && !p);
    c.budget=adelta_required(&c)-1;
    assert(adelta_new(&c,&p)==ADELTA_BUDGET && !p);
    c.caps=ADELTA_ONLY_SHARED|ADELTA_SHARE;c.budget=4096;
    assert(adelta_required(&c)<4096);
    OK(adelta_new(&c,&p));adelta_drop(p);
    c.caps=ADELTA_LZ4|ADELTA_ZSTD;c.budget=120*MIB;
    if ((adelta_capabilities()&6)!=6) assert(adelta_new(&c,&p)==ADELTA_UNAVAILABLE);
}
static void rejection(ADeltaConfig c,ADeltaView v,uint32_t *p) {
    ADelta *tx,*rx; pair(c,&tx,&rx);
    ADeltaFrame f={1,0,0};
    ADeltaPacket pkt;
    ADeltaStats t,r;
    ADeltaView bad=v;
    assert(adelta_view(rx,&bad)==ADELTA_STATE);
    bad.pitch=W-1;assert(adelta_encode(tx,&f,&bad,NULL,0,&pkt,NULL)==ADELTA_BOUNDS);
    bad=v;bad.words=O+(H-1)*P+W-1;
    assert(adelta_encode(tx,&f,&bad,NULL,0,&pkt,NULL)==ADELTA_BOUNDS);
    bad.words=UINT64_MAX;bad.pixels=(const uint32_t *)(uintptr_t)(UINTPTR_MAX-3);
    assert(adelta_encode(tx,&f,&bad,NULL,0,&pkt,NULL)==ADELTA_BOUNDS);
    bad=v;bad.pitch=UINT32_MAX;
    assert(adelta_encode(tx,&f,&bad,NULL,0,&pkt,NULL)==ADELTA_BOUNDS);
    f.scroll_y=INT32_MIN;
    assert(adelta_encode(tx,&f,&v,NULL,0,&pkt,NULL)==ADELTA_BOUNDS);
    f=(ADeltaFrame){1,ADELTA_DAMAGE,0};
    ADeltaRect rects[]={{W-1,H-1,UINT32_MAX,1},{0,0,1,1}};
    assert(adelta_encode(tx,&f,&v,rects,2,&pkt,NULL)==ADELTA_BOUNDS);
    assert(adelta_encode(tx,&f,&v,rects,257,&pkt,NULL)==ADELTA_INVALID);
    f.flags=0;
    OK(adelta_encode(tx,&f,&v,NULL,0,&pkt,&t));
    assert(adelta_encode(tx,&f,&v,NULL,0,&pkt,&t)==ADELTA_STATE);
    assert(adelta_finish(tx,42,1)==ADELTA_STALE);
    assert(t.mode==ADELTA_FULL && t.wire_bytes==112+W*H*4);
    uint8_t *buf=malloc(pkt.bytes+1);assert(buf);
    ADeltaPacket odd={buf+1,pkt.bytes};
    memcpy(buf+1,pkt.data,pkt.bytes);
    OK(adelta_decode(rx,&odd,NULL,&r)); /* deliberately unaligned */
    assert(adelta_decode(rx,&pkt,NULL,NULL)==ADELTA_STALE);
    OK(adelta_finish(tx,1,1));
    assert(adelta_finish(tx,1,1)==ADELTA_STATE);
    assert(adelta_encode(tx,&f,&v,NULL,0,&pkt,&t)==ADELTA_STALE);
    compare(rx,&v,W,H);

    uint32_t old[P*H+O];
    memcpy(old,v.pixels,sizeof old);
    ADeltaView previous=v;previous.pixels=old;
    p[0]^=1;p[(H-1)*P+W-1]^=2;
    rects[0].w=1;
    f=(ADeltaFrame){2,ADELTA_DAMAGE,0};
    OK(adelta_encode(tx,&f,&v,rects,2,&pkt,&t));
    assert(t.mode==ADELTA_PATCH && t.rects==2 && pkt.bytes==112+40 && t.base==1);
    odd.bytes=pkt.bytes;
    for (unsigned i=0;i<pkt.bytes;i++) {
        memcpy(buf+1,pkt.data,pkt.bytes);
        buf[i+1]^=64;
        assert(adelta_decode(rx,&odd,NULL,NULL)<0);
        compare(rx,&previous,W,H);
    }
    /* Well-checksummed but invalid streams, including a late invalid rectangle. */
    const uint32_t mutations[][2]={{112,W},{116,H},{120,0},{124,UINT32_MAX},{112,15},{32,INT32_MAX},
                                  {28,1},{28,UINT32_MAX},{32,INT32_MIN},{24,0},{44,1},{128+4,W}};
    for(unsigned i=0;i<sizeof mutations/sizeof *mutations;i++) {
        memcpy(buf+1,pkt.data,pkt.bytes);
        word(buf+1+mutations[i][0],mutations[i][1]);
        if(i==4) word(buf+1+120,2);
        reseal(buf+1,pkt.bytes);
        assert(adelta_decode(rx,&odd,NULL,NULL)==ADELTA_FORMAT);
        compare(rx,&previous,W,H);
    }
    memcpy(buf+1,pkt.data,pkt.bytes);memcpy(buf+1+132,buf+1+112,16);reseal(buf+1,pkt.bytes);
    assert(adelta_decode(rx,&odd,NULL,NULL)==ADELTA_FORMAT);
    for(unsigned offset=48;offset<=80;offset+=8) {
        memcpy(buf+1,pkt.data,pkt.bytes);buf[1+offset]^=16;reseal(buf+1,pkt.bytes);
        if (offset==72) continue; /* Higher sequence numbers may skip a rejected packet. */
        assert(adelta_decode(rx,&odd,NULL,NULL)==ADELTA_STALE);
    }
    odd.bytes=111;assert(adelta_decode(rx,&odd,NULL,NULL)==ADELTA_BOUNDS);
    odd.bytes=pkt.bytes-1;assert(adelta_decode(rx,&odd,NULL,NULL)==ADELTA_FORMAT);
    OK(adelta_stats(rx,&r));assert(r.sequence==1);
    OK(adelta_finish(tx,2,0)); /* dropped frame */
    assert(adelta_encode(tx,&f,&v,rects,2,&pkt,NULL)==ADELTA_STALE);
    f=(ADeltaFrame){3,0,0};
    OK(adelta_encode(tx,&f,&v,NULL,0,&pkt,&t));assert(t.base==1);
    OK(adelta_decode(rx,&pkt,NULL,NULL));
    OK(adelta_finish(tx,3,0)); /* lost ACK: RX ahead */
    f.sequence=4;
    OK(adelta_encode(tx,&f,&v,NULL,0,&pkt,NULL));
    assert(adelta_decode(rx,&pkt,NULL,NULL)==ADELTA_STALE);
    OK(adelta_finish(tx,4,0));
    t=send_frame(tx,rx,&v,(ADeltaFrame){5,ADELTA_KEY,0},NULL,0,W,H);
    assert(t.mode==ADELTA_FULL && !t.base);
    t=send_frame(tx,rx,&v,(ADeltaFrame){6,ADELTA_DAMAGE,0},NULL,0,W,H);
    assert(t.mode==ADELTA_REPEAT && t.copied_bytes==0 && t.compared_bytes==0);
    free(buf);adelta_drop(tx);adelta_drop(rx);
}
static void shared_frames(ADeltaConfig c,ADeltaView v) {
    for(int ref=0;ref<2;ref++) {
        ADelta *tx,*rx;
        if(ref) c.caps|=ADELTA_ONLY_SHARED;
        pair(c,&tx,&rx);
        ADeltaFrame f={1,ADELTA_SHARED,0};
        ADeltaPacket pkt;
        ADeltaView mapped=v,out;
        ADeltaStats s;
        OK(adelta_encode(tx,&f,&v,NULL,0,&pkt,&s));
        assert(pkt.bytes==112 && !s.compared_bytes && !s.copied_bytes && s.mode==ADELTA_REF);
        assert(adelta_decode(rx,&pkt,NULL,NULL)==ADELTA_BOUNDS);
        mapped.generation++;
        assert(adelta_decode(rx,&pkt,&mapped,NULL)==ADELTA_STALE);
        mapped=v;mapped.resource++;
        assert(adelta_decode(rx,&pkt,&mapped,NULL)==ADELTA_STALE);
        OK(adelta_decode(rx,&pkt,&v,&s));
        OK(adelta_view(rx,&out));assert(out.pixels==v.pixels && out.pitch==P);
        assert(!s.copies && !s.raw_bytes && !s.compared_bytes);
        OK(adelta_release_shared(rx));
        assert(adelta_view(rx,&out)==ADELTA_STATE && adelta_release_shared(rx)==ADELTA_STATE);
        assert(adelta_decode(rx,&pkt,&v,NULL)==ADELTA_STALE);
        OK(adelta_finish(tx,1,1));
        f=(ADeltaFrame){2,0,0};
        if(ref) assert(adelta_encode(tx,&f,&v,NULL,0,&pkt,NULL)==ADELTA_UNAVAILABLE);
        else assert(send_frame(tx,rx,&v,f,NULL,0,W,H).mode==ADELTA_FULL);
        adelta_drop(tx);adelta_drop(rx);
    }
}

static void random_frames(ADeltaConfig c,ADeltaView v,uint32_t *p) {
    ADelta *tx,*rx;pair(c,&tx,&rx);
    send_frame(tx,rx,&v,(ADeltaFrame){1,0,0},NULL,0,W,H);
    for(unsigned i=2;i<=512;i++) {
        ADeltaFrame f={i,0,0};
        ADeltaRect damage[7];
        unsigned n=0;
        int shift=0;
        if (i==2 || i==3 || i%11==0) {
            shift=(i%2?-1:1)*(int)(1+next()%24);
            if(i>3) f.scroll_y=shift;
            unsigned lines=abs(shift);
            if(shift>0) memmove(p,p+P*lines,((H-lines-1)*P+W)*4);
            else memmove(p+P*lines,p,((H-lines-1)*P+W)*4);
            for(unsigned y=0;y<lines;y++)
                for(unsigned x=0;x<W;x++) p[(y+(shift>0?H-lines:0))*P+x]=next();
        } else if(i%7) {
            f.flags=i%2?ADELTA_DAMAGE:0;
            for(unsigned j=0;j<1+i%7;j++) {
                unsigned x=next()%W,y=next()%H,w=1+next()%(W-x),h=1+next()%(H-y);
                for(unsigned row=y;row<y+h;row++)
                    for(unsigned col=x;col<x+w;col++) p[row*P+col]=next();
                if(f.flags) damage[n++]=(ADeltaRect){x,y,w,h};
            }
        }
        ADeltaStats s=send_frame(tx,rx,&v,f,damage,n,W,H);
        if(i<=3) assert(s.scroll_y==shift && s.mode==ADELTA_PATCH && s.rects==0);
        if(i%7==0 && !shift) assert(s.mode==ADELTA_REPEAT);
    }
    adelta_drop(tx);adelta_drop(rx);
}
static void codec_check(ADeltaConfig c,ADeltaView v,uint32_t *p) {
    for(unsigned codec=1;codec<=2;codec++) {
        c.caps=1u<<codec;
        if (!(adelta_capabilities()&c.caps)) continue;
        ADelta *tx,*rx,*plain;
        c.scene=ADELTA_REMOTE;
        pair(c,&tx,&rx);
        c.caps=0;c.role=ADELTA_RX;OK(adelta_new(&c,&plain));
        for(unsigned y=0;y<H;y++) memset(p+y*P,0x55,W*4);
        ADeltaPacket pkt;ADeltaStats s;
        ADeltaFrame f={1,0,0};
        OK(adelta_encode(tx,&f,&v,NULL,0,&pkt,&s));
        assert(s.codec==codec && s.attempted_codec==codec && s.raw_bytes>s.wire_bytes);
        assert(adelta_decode(plain,&pkt,NULL,NULL)==ADELTA_UNAVAILABLE);
        uint8_t *buf=calloc(1,pkt.bytes);assert(buf);
        memcpy(buf,pkt.data,112);reseal(buf,pkt.bytes);
        ADeltaPacket corrupted={buf,pkt.bytes};
        assert(adelta_decode(rx,&corrupted,NULL,NULL)==ADELTA_CORRUPT);
        OK(adelta_decode(rx,&pkt,NULL,NULL));OK(adelta_finish(tx,1,1));
        compare(rx,&v,W,H);
        for(unsigned y=0;y<12;y++) memset(p+y*P,0xff,W*4);
        s=send_frame(tx,rx,&v,(ADeltaFrame){2,0,0},NULL,0,W,H);
        assert(s.mode==ADELTA_PATCH && s.codec==codec);
        s=send_frame(tx,rx,&v,(ADeltaFrame){3,ADELTA_KEY|ADELTA_PLAIN,0},NULL,0,W,H);
        assert(!s.codec && !s.attempted_codec);
        for(unsigned y=0;y<H;y++) for(unsigned x=0;x<W;x++) p[y*P+x]=next();
        s=send_frame(tx,rx,&v,(ADeltaFrame){4,ADELTA_KEY,0},NULL,0,W,H);
        assert(!s.codec && s.attempted_codec==codec);
        s=send_frame(tx,rx,&v,(ADeltaFrame){5,ADELTA_KEY,0},NULL,0,W,H);
        assert(!s.codec && !s.attempted_codec);
        free(buf);adelta_drop(tx);adelta_drop(rx);adelta_drop(plain);
    }
}
int main(void) {
    ADeltaConfig c={0x100000001ull,0x200000002ull,0x300000003ull,MIB,W,H,16,ADELTA_BROWSER,0,
                    ADELTA_SHARE,ADELTA_TX,1};
    uint32_t pixels[P*H+O]={0}, *p=pixels+O;
    for(unsigned y=0;y<H;y++) for(unsigned x=0;x<W;x++) p[y*P+x]=next();
    ADeltaView v={pixels,O+(H-1)*P+W,0x400000004ull,0x500000005ull,O,P};
    policy_check(c);
    rejection(c,v,p);
    shared_frames(c,v);
    random_frames(c,v,p);
    codec_check(c,v,p);
    for(unsigned y=0;y<H;y++) for(unsigned x=W;x<P;x++) assert(!p[y*P+x]);
    for(unsigned i=0;i<O;i++) assert(!pixels[i]);
    printf("abi=1 caps=%u random_frames=512 verified=1\n",adelta_capabilities());
    return 0;
}
