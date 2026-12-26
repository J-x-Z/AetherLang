/* Deterministic 256x256, tile-16 TX/RX workload. Recording and replay are
 * separate runs so hashing, file I/O and byte comparisons stay out of timing. */
#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#endif
#include "adelta.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { W=256,H=256,ROWS=16,N=W*H,BYTES=N*4,WARM=16,TRIALS=200 };
static uint32_t input[N];
static uint8_t wire[BYTES+113];
static ADelta *tx,*rx;
static ADeltaView view={input,N,0,0,0,W};
static ADeltaStats a,b;
static uint64_t now(void) {
    struct timespec t;
#ifdef __APPLE__
    assert(!clock_gettime(CLOCK_UPTIME_RAW,&t));
#else
    assert(!clock_gettime(CLOCK_MONOTONIC,&t));
#endif
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static void start(unsigned caps) {
    ADeltaConfig c={71,19,3,4*1024*1024,W,H,16,ADELTA_EDITOR,12,caps,ADELTA_TX,1};
    assert(!adelta_new(&c,&tx));c.role=ADELTA_RX;assert(!adelta_new(&c,&rx));
    for(unsigned i=0;i<N;i++) input[i]=0xff000000u|((i*2654435761u)&0xffffffu);
}
static void finish(void) {adelta_drop(tx);adelta_drop(rx);}
static void verify(void) {
    ADeltaView v;
    assert(!adelta_view(rx,&v) && v.pitch==W && !memcmp(v.pixels+v.offset,input,BYTES));
}
static void stats(uint64_t seq,unsigned mode) {
    assert(!adelta_stats(tx,&a) && !adelta_stats(rx,&b));
    assert(a.sequence==seq && b.sequence==seq && a.mode==mode && b.mode==mode);
    assert(a.wire_bytes==b.wire_bytes && a.codec==b.codec);
}
static void send_one(ADeltaFrame *f,ADeltaRect *r,unsigned n,int record) {
    ADeltaPacket p;
    assert(!adelta_encode(tx,f,&view,r,n,&p,NULL));
    if(record) {
        uint32_t len=(uint32_t)p.bytes;
        assert(fwrite(&len,4,1,stdout)==1 && fwrite(p.data,len,1,stdout)==1);
    }
    assert(!adelta_decode(rx,&p,(f->flags&ADELTA_SHARED)?&view:NULL,NULL));
    assert(!adelta_finish(tx,f->sequence,1));
}

/* Independent reference for legacy and negotiated transport checksums. */
static uint64_t mix(uint64_t a,uint64_t b) {return (a^b)*1099511628211ull;}
static uint64_t load64(const uint8_t *p) {uint64_t v;memcpy(&v,p,8);return v;}
static uint64_t hash(uint64_t seed,const uint8_t *p,size_t size) {
    while(size>=8) {seed=mix(seed,load64(p));size-=8;p+=8;}
    while(size--) seed=mix(seed,*p++);
    return seed;
}
static uint64_t checksum(const uint8_t *p,size_t len) {
    uint64_t sum=hash(1469598103934665603ull,p,104);
    unsigned parallel=p[44]&1;
    p+=112;len-=112;
    if(parallel) {
        uint64_t lanes[8];
        for(unsigned j=0;j<8;j++) lanes[j]=sum;
        while(len>=64) {
            for(unsigned j=0;j<8;j++) lanes[j]=mix(lanes[j],load64(p+j*8));
            p+=64;len-=64;
        }
        for(unsigned j=0;j<8;j++) sum=mix(sum,lanes[j]);
    }
    return hash(sum,p,len);
}
static ADeltaPacket load_packet(void) {
    uint32_t n;
    assert(fread(&n,4,1,stdin)==1 && n>=112 && n<=BYTES+112);
    assert(fread(wire+1,n,1,stdin)==1);
    assert(checksum(wire+1,n)==load64(wire+105));
    return (ADeltaPacket){wire+1,n}; /* exercise unaligned input */
}
static void replay_one(uint64_t seq) {
    ADeltaPacket p=load_packet();
    assert(!adelta_decode(rx,&p,NULL,&b) && b.sequence==seq);
}
static void scenario(unsigned mode,unsigned caps,char action) {
    const unsigned rows=mode==ADELTA_FULL?H:mode==ADELTA_PATCH?ROWS:0;
    const unsigned ops=mode==ADELTA_REPEAT?128:1;
    const char *name=rows==H?"full":rows?"dirty":"repeat";
    const unsigned sides=action=='t' && caps?2:1;
    ADelta *sender[2],*receiver[2];
    ADeltaFrame f={1,ADELTA_KEY|ADELTA_PLAIN,0};
    for(unsigned k=0;k<sides;k++) {
        start(sides==2 && !k?0:caps);
        sender[k]=tx;receiver[k]=rx;
        if(action=='r') replay_one(1);
        else send_one(&f,NULL,0,action=='w');
        verify();
    }
    for(unsigned i=0;i<WARM+TRIALS;i++) {
        unsigned y=rows==ROWS?i*ROWS%H:0;
        ADeltaRect band={0,y,W,rows};
        for(unsigned j=W*y;j<W*(y+rows);j++) input[j]^=0x0042af51u+i;
        f.flags=ADELTA_PLAIN|(rows==H?ADELTA_KEY:ADELTA_DAMAGE);
        for(unsigned side=0;side<sides;side++) {
            unsigned k=(side+i)%sides;
            tx=sender[k];rx=receiver[k];f.sequence=1+i*ops;
            uint64_t begin=now();
            for(unsigned j=0;j<ops;j++) {
                f.sequence++;
                if(action=='r') replay_one(f.sequence);
                else {
                    send_one(&f,&band,rows==ROWS,action=='w');
                    if(ops>1) stats(f.sequence,mode);
                }
            }
            uint64_t elapsed=now()-begin;
            if(action!='r' && ops==1) stats(f.sequence,mode);
            verify();
            if(action=='t' && i>=WARM) {
                uint64_t bytes=a.copied_bytes+b.copied_bytes;
                assert(bytes==3ull*W*rows*4);
                if(rows==ROWS) {
                    assert(a.wire_bytes==(k?16512u:16752u));
                    assert(a.copies+b.copies==(k?3u:768u));
                }
                printf("%u,%s,%u,%u,%"PRIu64",%"PRIu64",%u,%"PRIu64"\n",
                       k?caps:0,name,i-WARM+1,ops,elapsed,a.wire_bytes,a.copies+b.copies,bytes);
            }
        }
    }
    for(unsigned k=0;k<sides;k++) {tx=sender[k];rx=receiver[k];finish();}
}
static void guards(unsigned codec) {
    start(ADELTA_BATCH|codec);
    ADeltaFrame f={1,ADELTA_KEY|ADELTA_PLAIN,0};
    send_one(&f,NULL,0,0);
    uint32_t previous[N];
    memcpy(previous,input,BYTES);
    for(unsigned x=0;x<W*ROWS;x++) input[x]=codec?0xffeeeeeeu:input[x]^1;
    f=(ADeltaFrame){2,ADELTA_DAMAGE,0};
    ADeltaRect region={0,0,W,ROWS};
    ADeltaPacket packet;
    assert(!adelta_encode(tx,&f,&view,&region,1,&packet,&a));
    assert(a.rects==1 && a.mode==ADELTA_PATCH && (packet.data[44]&2));
    assert(!codec || a.codec==(codec==ADELTA_LZ4?1u:2u));
    ADeltaPacket bad={wire+1,packet.bytes};
    if(!codec) {
        const unsigned fields[]={28,32,44,112,116,120,124};
        for(unsigned j=0;j<sizeof fields/sizeof *fields;j++) {
            memcpy(wire+1,packet.data,packet.bytes);
            memset(wire+1+fields[j],0xff,4);
            uint64_t sum=checksum(wire+1,packet.bytes);
            memcpy(wire+105,&sum,8);
            assert(adelta_decode(rx,&bad,NULL,NULL)==ADELTA_FORMAT);
        }
    }
    for(unsigned j=112;j<packet.bytes;j+=17) {
        memcpy(wire+1,packet.data,packet.bytes);wire[j+1]^=1;
        assert(adelta_decode(rx,&bad,NULL,NULL)==ADELTA_CORRUPT);
    }
    ADeltaView v;
    assert(!adelta_view(rx,&v) && !memcmp(v.pixels,previous,BYTES));
    assert(!adelta_finish(tx,2,0));
    stats(1,ADELTA_FULL);
    for(unsigned i=0;i<3;i++) {
        ADeltaRect rects[16];
        for(unsigned j=0;j<16;j++) rects[j]=i==0?(ADeltaRect){0,j,W,1}:(ADeltaRect){16*j,0,16,ROWS};
        if(i) for(unsigned x=0;x<W*ROWS;x++) input[x]^=97;
        if(i==2) {ADeltaRect tmp=rects[0];rects[0]=rects[1];rects[1]=tmp;}
        f.sequence++;send_one(&f,rects,16,0);verify();stats(f.sequence,ADELTA_PATCH);
        assert(a.rects==(i==2?16u:1u));
        if(i!=2) assert(a.copies+b.copies==3);
    }
    /* No gap can be swallowed when two nonadjacent rows are dirty. */
    ADeltaRect rows[2]={{0,0,W,1},{0,2,W,1}};
    for(unsigned x=0;x<W;x++) {input[x]^=3;input[x+W*2]^=4;}
    f.sequence++;send_one(&f,rows,2,0);verify();stats(f.sequence,ADELTA_PATCH);
    assert(a.rects==16);
    // A padded source coalesces only the contiguous ACK and decode copies.
    uint32_t padded[(W+3)*H];
    memset(padded,0x91,sizeof padded);
    for(unsigned x=0;x<W*ROWS;x++) input[x]^=37;
    for(unsigned y=0;y<H;y++) memcpy(padded+y*(W+3),input+y*W,W*4);
    ADeltaView saved=view;
    view=(ADeltaView){padded,(W+3)*H,0,0,0,W+3};
    f.sequence++;send_one(&f,&region,1,0);verify();stats(f.sequence,ADELTA_PATCH);
    assert(a.rects==1 && a.copies+b.copies==ROWS+2);
    view=saved;
    finish();
}
int main(int argc,char **argv) {
    if(argc!=3) return 2;
    char action=argv[1][0];
    unsigned caps=atoi(argv[2]);
    if(action=='g') {
        start(ADELTA_BATCH|ADELTA_SHARE|ADELTA_ONLY_SHARED);
        view.resource=21;view.generation=1;
        ADeltaFrame shared={1,ADELTA_SHARED,0};
        send_one(&shared,NULL,0,0);stats(1,ADELTA_REF);verify();finish();
        view.resource=0;view.generation=0;
        guards(0);
        if(adelta_capabilities()&ADELTA_LZ4) guards(ADELTA_LZ4);
        if(adelta_capabilities()&ADELTA_ZSTD) guards(ADELTA_ZSTD);
        return 0;
    }
    if(action=='x') {
        start(0);ADeltaPacket pkt=load_packet();
        assert(adelta_decode(rx,&pkt,NULL,NULL)==ADELTA_FORMAT);
        assert(adelta_stats(rx,&a)==ADELTA_STATE);
        finish();return 0;
    }
    if(action!='r' && action!='w' && action!='t') return 2;
    scenario(ADELTA_FULL,caps,action);
    scenario(ADELTA_PATCH,caps,action);
    scenario(ADELTA_REPEAT,caps,action);
    if(action=='r') assert(getchar()==EOF);
    return 0;
}
