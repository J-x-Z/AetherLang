/* In-memory packet handoff. Frame generation and exact checks are outside
 * timed regions. The baseline is one local full-frame memcpy, no transport. */
#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#include <libproc.h>
#include <unistd.h>
#endif
#include "adelta.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#define MIB (1024ull*1024)
#define OK(x) do { int rc=(x);if(rc) {fprintf(stderr,"%d: %s -> %d\n",__LINE__,#x,rc);abort();} } while(0)
static uint64_t now(clockid_t id) {
#ifdef __APPLE__
    if(id==CLOCK_MONOTONIC) return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#endif
    struct timespec ts;
    assert(!clock_gettime(id,&ts));
    return (uint64_t)ts.tv_sec*1000000000+ts.tv_nsec;
}
static uint64_t peak(void) {
    struct rusage r;
    assert(!getrusage(RUSAGE_SELF,&r));
#ifdef __APPLE__
    return r.ru_maxrss;
#else
    return (uint64_t)r.ru_maxrss*1024;
#endif
}
static int64_t wakeups(void) {
#ifdef __APPLE__
    struct rusage_info_v2 info;
    if (!proc_pid_rusage(getpid(),RUSAGE_INFO_V2,(rusage_info_t *)&info))
        return (int64_t)info.ri_interrupt_wkups;
#endif
    return -1;
}

typedef struct {
    ADeltaConfig c;
    ADelta *tx,*rx;
    ADeltaView view;
    uint32_t *pixels,*snapshot;
    uint64_t bytes,storage;
} Window;
typedef struct {
    uint64_t encode,decode,finish,cpu,baseline,full,raw,wire,compared,copied,resident;
    uint32_t copies,rects,fulls,patches,repeats,refs,scrolls,lz4,zstd,attempts;
} Sample;

static void open_window(Window *w) {
    w->c.role=ADELTA_TX;
    w->storage=adelta_required(&w->c);
    OK(adelta_new(&w->c,&w->tx));
    w->c.role=ADELTA_RX;
    w->storage+=adelta_required(&w->c);
    OK(adelta_new(&w->c,&w->rx));
}
static void close_window(Window *w) {
    adelta_drop(w->tx);
    adelta_drop(w->rx);
}

static void stripe(Window *w,unsigned top,unsigned rows,unsigned i) {
    for(unsigned y=top;y<top+rows;y++)
        for(unsigned x=0;x<w->c.width;x++)
            w->pixels[y*w->c.width+x]=0xff000000u|((x/12+(y+17*i)*1253u)&0xffffffu);
}
static void paint(Window *w,ADeltaRect *r,unsigned i,unsigned id) {
    r->x=(17*i+31*id)%(w->c.width-r->w+1);
    r->y=(37*i+23*id)%(w->c.height-r->h+1);
    for(unsigned y=r->y;y<r->y+r->h;y++)
        for(unsigned x=r->x;x<r->x+r->w;x++)
            w->pixels[y*w->c.width+x]=0xff000000u|(i*9127u+id+((x+y)%3));
}
static void prepare(Window *w,unsigned i,ADeltaFrame *frame,ADeltaRect *rects,unsigned *n) {
    unsigned scale=w->c.scale,width=w->c.width,height=w->c.height;
    *frame=(ADeltaFrame){i+1,0,0};
    *n=0;
    if(w->c.caps&ADELTA_ONLY_SHARED) {
        frame->flags=ADELTA_SHARED;w->view.generation=i+1;
        if(i) {ADeltaRect r={0,0,64,64};paint(w,&r,i,0);}
        return;
    }
    if(i==0) return;
    switch(w->c.scene) {
    case ADELTA_DESKTOP:
        break; /* no hint, verify exact frame equality */
    case ADELTA_TERMINAL:
    case ADELTA_BROWSER: {
        unsigned lines=(w->c.scene==ADELTA_TERMINAL?16:37)*scale;
        unsigned skip=width*lines;
        int up=w->c.scene==ADELTA_TERMINAL || i%4;
        memmove(w->pixels+(up?0:skip),w->pixels+(up?skip:0),w->bytes-skip*4);
        stripe(w,up?height-lines:0,lines,i);
        if(w->c.scene==ADELTA_BROWSER) {
            ADeltaRect popup={0,0,100*scale,28*scale};paint(w,&popup,i,0);
        }
        break;
    }
    case ADELTA_VIDEO:
        stripe(w,0,height,i);
        break;
    case ADELTA_GAME:
        for(unsigned j=0;j<width*height;j++) w->pixels[j]=((j^i)*2654435761u)^(j>>5);
        break;
    default:
        frame->flags=ADELTA_DAMAGE;
        *n=w->c.scene==ADELTA_REMOTE?7:1;
        for(unsigned j=0;j<*n;j++) {
            unsigned size=w->c.scene==ADELTA_WINDOWS?96:w->c.scene==ADELTA_HIDPI?128:12;
            rects[j]=(ADeltaRect){0,0,size*scale,(size+4)*scale};
            paint(w,&rects[j],i,j);
        }
        break;
    }
}
static void baseline(Window *w,Sample *s) {
    uint64_t start=now(CLOCK_MONOTONIC);
    memcpy(w->snapshot,w->pixels,w->bytes);
    s->baseline+=now(CLOCK_MONOTONIC)-start;
    assert(!memcmp(w->snapshot,w->pixels,w->bytes));
}
static void step(Window *w,unsigned i,Sample *s) {
    ADeltaFrame frame;
    ADeltaRect rects[7];
    ADeltaPacket pkt;
    ADeltaStats tx,rx;
    ADeltaView out;
    unsigned n;
    prepare(w,i,&frame,rects,&n);
    if(i&1) baseline(w,s);
    uint64_t cpu=now(CLOCK_PROCESS_CPUTIME_ID),a=now(CLOCK_MONOTONIC);
    OK(adelta_encode(w->tx,&frame,&w->view,rects,n,&pkt,NULL));
    uint64_t b=now(CLOCK_MONOTONIC);
    OK(adelta_decode(w->rx,&pkt,&w->view,&rx));
    uint64_t c=now(CLOCK_MONOTONIC);
    OK(adelta_finish(w->tx,frame.sequence,1));
    uint64_t d=now(CLOCK_MONOTONIC);
    s->cpu+=now(CLOCK_PROCESS_CPUTIME_ID)-cpu;
    s->encode+=b-a;s->decode+=c-b;s->finish+=d-c;
    OK(adelta_stats(w->tx,&tx));
    OK(adelta_view(w->rx,&out));
    assert(out.pitch==w->c.width && out.offset==0);
    assert(!memcmp(w->pixels,out.pixels,w->bytes));
    if(!(i&1)) baseline(w,s);
    if(tx.mode==ADELTA_REF) {
        assert(out.pixels==w->pixels && !tx.copies && !rx.copies && !tx.compared_bytes);
        OK(adelta_release_shared(w->rx));
    }
    assert(tx.resident_bytes+rx.resident_bytes==w->storage);
    assert(tx.wire_bytes==rx.wire_bytes && rx.sequence==frame.sequence);
    s->full+=w->bytes;s->raw+=tx.raw_bytes;s->wire+=tx.wire_bytes;
    s->compared+=tx.compared_bytes;s->copied+=tx.copied_bytes+rx.copied_bytes;
    s->resident+=w->storage;s->copies+=tx.copies+rx.copies;s->rects+=tx.rects;
    s->fulls+=tx.mode==ADELTA_FULL;s->patches+=tx.mode==ADELTA_PATCH;
    s->repeats+=tx.mode==ADELTA_REPEAT;s->refs+=tx.mode==ADELTA_REF;
    s->scrolls+=tx.scroll_y!=0;s->lz4+=tx.codec==1;s->zstd+=tx.codec==2;
    s->attempts+=tx.attempted_codec!=0;
}
static const char *names[]={"desktop","editor","terminal","browser","video","game",
                            "windows","hidpi","remote","shared","soak"};
static void run(unsigned width,unsigned height,unsigned scale,unsigned id,unsigned trials) {
    unsigned count=id==ADELTA_WINDOWS?4:1;
    unsigned div=count==4?2:1;
    unsigned scene=id==9?ADELTA_DESKTOP:id==10?ADELTA_EDITOR:id;
    unsigned caps=id==9?ADELTA_ONLY_SHARED|ADELTA_SHARE:(adelta_capabilities()&6);
    Window windows[4]={0};
    ADeltaPolicy policy;
    uint64_t allocation=0;
    for(unsigned k=0;k<count;k++) {
        Window *w=&windows[k];
        w->c=(ADeltaConfig){17,100+k,1,id==9?4096:128*MIB,width/div,height/div,0,
                            scene,0,caps,ADELTA_TX,scale};
        OK(adelta_policy(&w->c,&policy));
        open_window(w);
        w->bytes=w->c.width*w->c.height*4ull;
        allocation+=w->storage+2*w->bytes;
        assert(allocation<384*MIB);
        w->pixels=malloc(w->bytes);w->snapshot=malloc(w->bytes);
        assert(w->pixels && w->snapshot);
        stripe(w,0,w->c.height,k);
        w->view=(ADeltaView){w->pixels,w->bytes/4,400+k,1,0,w->c.width};
        Sample warmup={0};step(w,0,&warmup);
    }
    for(unsigned i=1;i<=trials;i++) {
        int64_t wake0=wakeups();
        Sample s={0};
        unsigned restart=id==10 && i%32==0;
        for(unsigned k=0;k<count;k++) {
            Window *w=&windows[k];
            if(restart) {
                close_window(w);
                w->c.generation++;
                open_window(w);
            }
            step(w,i,&s);
        }
        int64_t wake1=wakeups(),delta=wake0<0 || wake1<0?-1:wake1-wake0;
        uint64_t rss=peak();
        assert(rss<=512*MIB);
        assert(s.full==width*height*4ull);
        if(id==0) assert(s.repeats==1 && !s.copies);
        if(id==9) assert(s.refs==1 && s.wire==112 && !s.attempts);
        printf("%s,%u,%u,%u,%u,%u,%u,%u",names[id],width,height,scale,count,i,policy.mbps,restart);
        printf(",%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64,
               s.encode,s.decode,s.finish,s.encode+s.decode+s.finish,s.cpu,s.baseline);
        printf(",%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64",%"PRId64,
               s.full,s.raw,s.wire,s.compared,s.copied,s.resident,rss,delta);
        printf(",%u,%u,%u,%u,%u,%u,%u,%u,%u,%u\n",s.copies,s.rects,s.fulls,s.patches,s.repeats,
               s.refs,s.scrolls,s.lz4,s.zstd,s.attempts);
    }
    for(unsigned k=0;k<count;k++) {
        Window *w=&windows[k];
        close_window(w);free(w->pixels);free(w->snapshot);
    }
}
int main(int argc,char **argv) {
    if(argc!=5) return 2;
    unsigned size=atoi(argv[1]),scale=atoi(argv[2]),id=atoi(argv[3]),trials=atoi(argv[4]);
    if(size>2 || (scale!=1 && scale!=2) || id>10 || !trials || trials>100000) return 2;
    puts("scene,width,height,scale,windows,trial,mbps,restart,encode_ns,decode_ns,finish_ns,total_ns,"
         "cpu_ns,raw_memcpy_ns,full_bytes,raw_bytes,wire_bytes,compared_bytes,copied_bytes,context_bytes,"
         "peak_rss,interrupt_wakeups,copies,rects,fulls,patches,repeats,refs,scrolls,lz4,zstd,attempts");
    const unsigned dims[][2]={{1920,1080},{2560,1440},{3840,2160}};
    run(dims[size][0],dims[size][1],scale,id,trials);
    return 0;
}
