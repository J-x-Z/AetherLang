/* One resident workload. Pixel allocations, console output, test data and
 * result hashing are outside the timed interval. Timings include creation,
 * encoding and retirement of native frame objects through completion. */
#include "gfx_image.h"
#include "gfx_render.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#ifdef AG_WITH_METAL
#include "gfx_metal.h"
#endif
#ifdef AG_WITH_VULKAN
#include "gfx_vulkan.h"
#endif

#define CHECK(expr) do {int status=(expr); if(status) {fprintf(stderr,"%s:%u: %s returned %d\n",__FILE__,__LINE__,#expr,status);exit(1);}} while(0)
#define REQUIRE(x) do {if(!(x)){fprintf(stderr,"requirement failed: %s, line %u\n",#x,__LINE__);exit(1);}}while(0)
#define NS "%" PRIu64
enum { SRC, BASE, RESULT, TEMP, OTHER, MIDDLE, VIEWS };
enum { MANUAL, MAP, SPLIT, FUSE, FAST, TILED, HAND_METAL };
typedef struct {
    AGImageDesc d;
    AGImage *split,*fused;
    uint32_t backend,layers;
    size_t bytes;
    uint32_t *words[VIEWS],*expected;
    AGView view[VIEWS];
    void *context;
    void *kernel;
    const char *name;
} Scene;
typedef struct {
    int mode;
    const char *name;
    AGRenderer *renderer;
    uint32_t group;
    uint64_t cold,warm,checked;
} Candidate;
typedef struct {
    uint64_t ns,cpu,gpu,allocs,logical,scratch,payload,params,metadata;
    uint32_t dispatches,submits;
} Sample;
static uint64_t now(clockid_t which){
    struct timespec t;
#ifdef __APPLE__
    if(which==CLOCK_MONOTONIC) which=CLOCK_UPTIME_RAW;
#endif
    CHECK(clock_gettime(which,&t));
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static uint64_t rss(void){
    struct rusage r;
    CHECK(getrusage(RUSAGE_SELF,&r));
#ifdef __APPLE__
    return (uint64_t)r.ru_maxrss;
#else
    return (uint64_t)r.ru_maxrss*1024;
#endif
}
static uint32_t rng(uint32_t *s){
    uint32_t v=*s;
    v^=v<<13; v^=v>>17; v^=v<<5;
    return *s=v;
}
static void *read_shader(const char *file,uint64_t *size) {
    FILE *f=fopen(file,"rb"); REQUIRE(f);
    CHECK(fseek(f,0,SEEK_END));
    long len=ftell(f); REQUIRE(len>0 && len<=1<<24);
    rewind(f);
    void *s=malloc(len);
    REQUIRE(s && fread(s,1,len,f)==(size_t)len);
    CHECK(fclose(f));
    *size=len;
    return s;
}
static unsigned sat(unsigned x){return x>255?255:x;}
static unsigned byte_at(uint32_t v,int j) {return (v>>(8*j))&255;}
static inline unsigned rounded(unsigned v){return (v+127)/255;}
static inline uint32_t manual_pixel(uint32_t input,uint32_t bg,uint32_t f){
    unsigned a=input>>24;
    uint32_t res=0;
    for(int i=0;i<4;i++) {
        unsigned c=byte_at(input,(f&AG_READ_BGRA) && i<3 ? 2-i : i);
        if (i<3 && (f&AG_GAMMA2)) c=rounded(c*c);
        if (i<3 && (f&AG_PREMULTIPLY)) c=rounded(c*a);
        if (f&AG_OVER) c=sat(c+rounded(byte_at(bg,i)*(255-a)));
        res|=c<<(i*8);
    }
    return res;
}
static void reference(const AGImageDesc *d,const uint32_t *restrict in,
                      const uint32_t *restrict base,uint32_t *restrict dst){
    uint32_t f=d->ops;
    for(unsigned y=d->y;y<d->y+d->height;y++) {
        const uint32_t *row=in+((f&AG_SCALE)?y/2:y)*d->src_stride;
        uint32_t *to=dst+y*d->dst_stride;
        if (!f) {memcpy(to+d->x,row+d->x,d->width*4);continue;}
        for(unsigned x=d->x;x<d->x+d->width;x++){
            uint32_t q=row[(f&AG_SCALE)?x/2:x];
            if (f==AG_READ_BGRA) {
                to[x]=((q&0xff)<<16)|((q>>16)&0xff)|(q&0xff00ff00);
                continue;
            }
            if (f&AG_BOX3){
                unsigned s[4]={0};
                for(int j=-1;j<=1;j++)for(int i=-1;i<=1;i++){
                    unsigned xx=(x==0 && i<0) || x+i>=d->sw?x:x+i;
                    unsigned yy=(y==0 && j<0) || y+j>=d->sh?y:y+j;
                    uint32_t p=in[yy*d->src_stride+xx];
                    for(int k=0;k<4;k++) s[k]+=byte_at(p,k);
                }
                q=0;
                for(int k=0;k<4;k++) q|=((s[k]+4)/9)<<(k*8);
            }
            to[x]=manual_pixel(q,(f&AG_OVER)?base[y*d->base_stride+x]:0,f);
        }
    }
}
static void *make_frame(Scene *s) {
    (void)s;
#ifdef AG_WITH_METAL
    if(s->backend==AG_METAL){
        ag_metal_frame *f=NULL;
        CHECK(ag_metal_begin(s->context,&f));return f;
    }
#endif
#ifdef AG_WITH_VULKAN
    if(s->backend==AG_VULKAN){
        ag_vk_frame *f=NULL;
        CHECK(ag_vk_begin(s->context,&f));return f;
    }
#endif
    return NULL;
}
static void finish_frame(Scene *s,void *frame,Sample *stats) {
    (void)s;(void)frame;(void)stats;
#ifdef AG_WITH_METAL
    if(s->backend==AG_METAL){
        ag_metal_timing t;
        CHECK(ag_metal_submit(frame,NULL,NULL));
        CHECK(ag_metal_wait(frame,&t));
        stats->gpu=t.gpu_ns;stats->dispatches=t.dispatches;stats->submits=1;
        stats->params=t.parameter_bytes;stats->metadata=t.metadata_bytes;
        ag_metal_release(frame);
    }
#endif
#ifdef AG_WITH_VULKAN
    if(s->backend==AG_VULKAN){
        ag_vk_timing t;
        CHECK(ag_vk_submit(frame)); CHECK(ag_vk_wait(frame,&t));
        stats->gpu=t.gpu_ns;stats->dispatches=t.dispatches;stats->submits=1;
        stats->params=t.parameter_bytes;stats->metadata=t.metadata_bytes;
        ag_vk_release(frame);
    }
#endif
}
static void *allocate(Scene *s,unsigned i,size_t bytes) {
    if(!bytes) return NULL;
    s->view[i].count=bytes/4;
#ifdef AG_WITH_METAL
    if(s->backend==AG_METAL) {
        ag_metal_buffer *b=NULL;
        CHECK(ag_metal_alloc(s->context,bytes,&b));
        s->view[i].buffer=b;
        return ag_metal_contents(b);
    }
#endif
#ifdef AG_WITH_VULKAN
    if(s->backend==AG_VULKAN) {
        ag_vk_buffer *b=NULL;
        CHECK(ag_vk_alloc(s->context,bytes,&b));
        s->view[i].buffer=b;
        return ag_vk_contents(b);
    }
#endif
    return malloc(bytes);
}
static void release_buffer(Scene *s,unsigned i) {
    if(!s->words[i])return;
#ifdef AG_WITH_METAL
    if(s->backend==AG_METAL) {ag_metal_release(s->view[i].buffer);return;}
#endif
#ifdef AG_WITH_VULKAN
    if(s->backend==AG_VULKAN) {ag_vk_release(s->view[i].buffer);return;}
#endif
    free(s->words[i]);
}
static void encode(Scene *s,Candidate *c,void *frame,unsigned input,unsigned base,unsigned output) {
    if(c->mode==MANUAL){
        reference(&s->d,s->words[input],s->words[base],s->words[output]);return;
    }
    AGImage *im=c->mode==SPLIT?s->split:s->fused;
    if(s->backend==AG_CPU) {
        AGPixels v[]={{s->words[input],s->bytes},{s->words[base],s->bytes},
                      {s->words[output],s->bytes},{s->words[TEMP],ag_image_bytes(im)}};
        if(c->mode==MAP) CHECK(ag_image_cpu_reference(im,NULL,v));
        else CHECK(ag_image_cpu(im,NULL,v));
        return;
    }
#ifdef AG_WITH_METAL
    if(c->mode==HAND_METAL) {
        AGImageStep a;
        CHECK(ag_image_step(im,NULL,0,&a));
        ag_metal_view v[3]={{s->view[input].buffer,0,a.source_words},
                            {s->view[base].buffer,0,a.base_words},
                            {s->view[output].buffer,0,a.target_words}};
        CHECK(ag_metal_dispatch(frame,s->kernel,a.p,v[0],v[1],v[2],a.lanes,64));
        return;
    }
#endif
    AGView v[]={s->view[input],s->view[base],s->view[output],s->view[TEMP]};
    CHECK(ag_renderer_encode(c->renderer,frame,im,NULL,v));
}
static Sample run(Scene *s,Candidate *c){
    Sample sample={0};
    AGRenderStats pre={0}, post={0};
    if (c->renderer) CHECK(ag_renderer_stats(c->renderer,&pre));
    uint64_t cpu=now(CLOCK_PROCESS_CPUTIME_ID);
    uint64_t start=now(CLOCK_MONOTONIC);
    void *frame=make_frame(s);
    encode(s,c,frame,SRC,BASE,s->layers==2?MIDDLE:RESULT);
    if (s->layers==2) encode(s,c,frame,OTHER,MIDDLE,RESULT);
    finish_frame(s,frame,&sample);
    sample.ns=now(CLOCK_MONOTONIC)-start;
    sample.cpu=now(CLOCK_PROCESS_CPUTIME_ID)-cpu;
    sample.scratch=c->mode==SPLIT ? ag_image_bytes(s->split) : 0;
    // Minimum packed input/output views for this recipe, separate from the
    // larger common allocation used to give every variant identical buffers.
    uint64_t extra=((s->d.ops&AG_OVER)!=0)+(s->layers==2?2:0);
    sample.allocs=2+extra+(sample.scratch!=0);
    sample.payload=4ull*s->d.sw*s->d.sh+s->bytes*(1+extra)+sample.scratch;
    if (c->renderer) {
        CHECK(ag_renderer_stats(c->renderer,&post));
        sample.logical=post.logical_io_bytes-pre.logical_io_bytes;
        REQUIRE(sample.dispatches==post.dispatches-pre.dispatches);
        if (c->mode==FAST) REQUIRE(post.specialized==pre.specialized+sample.dispatches);
        if (c->mode==TILED) REQUIRE(post.tiled==pre.tiled+sample.dispatches);
    } else {
        uint32_t steps=c->mode==SPLIT?ag_image_steps(s->split):1;
        sample.logical=(uint64_t)s->d.width*s->d.height*4*s->layers*
              (steps*2+((s->d.ops&AG_OVER)!=0)+((s->d.ops&AG_BOX3)?8:0));
    }
    return sample;
}
static uint64_t digest(const uint32_t *data,size_t words){
    uint64_t h=14695981039346656037ull;
    for(size_t i=0;i<words;i++) h=(h^data[i])*1099511628211ull;
    return h;
}
static void verify(Scene *s,Candidate *c){
    if (memcmp(s->expected,s->words[RESULT],s->bytes)) {
        size_t i=0;
        while (s->expected[i]==s->words[RESULT][i])i++;
        fprintf(stderr,"%s/%s word %zu expected %08x got %08x\n",
                s->name,c->name,i,s->expected[i],s->words[RESULT][i]);
        exit(2);
    }
}
static uint64_t compile(Scene *s,AGImage **im,int f) {
    uint64_t start=now(CLOCK_MONOTONIC);
    CHECK(ag_image_compile(&s->d,f,128u<<20,im));
    return now(CLOCK_MONOTONIC)-start;
}
// backend width height scenario repeats warmups shader tile handshader
int main(int argc,char **argv) {
    REQUIRE(argc==10);
    Scene s={0};
    s.backend=atoi(argv[1]);
    unsigned w=atoi(argv[2]),h=atoi(argv[3]),n=atoi(argv[5]),warm=atoi(argv[6]);
    s.name=argv[4];
    REQUIRE(w<=4096 && h<=3072 && w*h && !(w%2) && !(h%2) && n>0 && n<=4000 && warm<=64);
    uint32_t full=AG_SCALE|AG_READ_BGRA|AG_GAMMA2|AG_PREMULTIPLY|AG_OVER;
    int mask=-1;
    if(!strcmp(s.name,"copy")) mask=0;
    if(!strcmp(s.name,"bgra")) mask=AG_READ_BGRA;
    if(!strcmp(s.name,"scale")) mask=AG_SCALE;
    if(!strcmp(s.name,"alpha")) mask=AG_OVER;
    if(!strcmp(s.name,"layers")) mask=AG_PREMULTIPLY|AG_OVER;
    if(!strcmp(s.name,"damage") || !strcmp(s.name,"chain")) mask=(int)full;
    if(!strcmp(s.name,"blur")) mask=AG_BOX3|AG_READ_BGRA|AG_PREMULTIPLY|AG_OVER;
    REQUIRE(mask>=0);
    unsigned k=(mask&AG_SCALE)?2:1;
    CHECK(ag_image_init(&s.d,w/k,h/k,w,h));
    s.d.ops=(unsigned)mask;
    if(!strcmp(s.name,"damage")) {
        s.d.x=w/3+1;s.d.y=h/3+1;s.d.width=w/8;s.d.height=h/8;
    }
    s.layers=(!strcmp(s.name,"layers"))?2:1;
    uint64_t split_ns=compile(&s,&s.split,AG_SEPARATE);
    uint64_t fused_ns=compile(&s,&s.fused,AG_FUSED);
    REQUIRE(ag_image_steps(s.fused)==1);
    s.bytes=(size_t)w*h*4;
    uint64_t shader_size=0,tile_size=0;
    void *shader=NULL,*tile=NULL;
    if(s.backend!=AG_CPU){
        shader=read_shader(argv[7],&shader_size);
        if(mask&AG_BOX3) tile=read_shader(argv[8],&tile_size);
    }
    uint64_t device_start=now(CLOCK_MONOTONIC);
#ifdef AG_WITH_METAL
    if(s.backend==AG_METAL){
        ag_metal_context *c=NULL;
        CHECK(ag_metal_open(NULL,NULL,32,3,&c)); s.context=c;
    }
#endif
#ifdef AG_WITH_VULKAN
    if(s.backend==AG_VULKAN) {
        ag_vk_context *c=NULL;
        CHECK(ag_vk_open(NULL,3,16,&c)); s.context=c;
    }
#endif
    REQUIRE(s.context || s.backend==AG_CPU);
    uint64_t open_ns=now(CLOCK_MONOTONIC)-device_start;
    uint64_t resident=0,allocations=0;
    for(unsigned i=0;i<(s.layers==2?VIEWS:OTHER);i++){
        uint64_t bytes=(i==TEMP)?ag_image_bytes(s.split):s.bytes;
        if(bytes) {
            s.words[i]=allocate(&s,i,bytes);
            REQUIRE(s.words[i]);
            resident+=bytes;allocations++;
            memset(s.words[i],0x55,bytes);
        }
    }
    s.expected=malloc(s.bytes);REQUIRE(s.expected);
    memset(s.expected,0x55,s.bytes);
    uint32_t seed=211117;
    for(unsigned i=0;i<w*h;i++) {
        uint32_t px=rng(&seed);
        s.words[SRC][i]=(mask==AG_OVER)?manual_pixel(px,0,AG_PREMULTIPLY):px;
        s.words[BASE][i]=rng(&seed)|0xff000000;
        if(s.layers==2) s.words[OTHER][i]=rng(&seed);
    }
    if(s.layers==2){
        reference(&s.d,s.words[SRC],s.words[BASE],s.words[MIDDLE]);
        reference(&s.d,s.words[OTHER],s.words[MIDDLE],s.expected);
        memset(s.words[MIDDLE],0x55,s.bytes);
    } else reference(&s.d,s.words[SRC],s.words[BASE],s.expected);
    Candidate cases[12]={0};
    unsigned m=0;
#define ADD(mo,label,lanes) cases[m++]=(Candidate){.mode=mo,.name=label,.group=lanes}
    if (s.backend==AG_CPU) {
        ADD(MANUAL,"hand-c",0);
        ADD(MAP,"generated",0);
    }
    if(ag_image_steps(s.split)>1) {ADD(SPLIT,"separate",64);}
    ADD(FUSE,"fused",64);
    if(s.backend==AG_METAL){
        ADD(FAST,"spec32",32); ADD(FAST,"spec64",64);
        ADD(FAST,"spec128",128); ADD(FAST,"spec256",256);
    }
    if(s.backend==AG_VULKAN) {ADD(FAST,"spec64",64);}
    if(s.backend!=AG_CPU && (mask&AG_BOX3)) {ADD(TILED,"tile",64);}
    if(s.backend==AG_METAL && mask==(int)full) {ADD(HAND_METAL,"hand-metal",64);}
    const char *fixed=getenv("AG_BENCH_FIXED");
    if(fixed && *fixed){
        unsigned i=0;
        while(i<m && strcmp(cases[i].name,fixed)) i++;
        REQUIRE(i<m);
        cases[0]=cases[i];m=1;
    }
    if(s.backend!=AG_CPU) for(unsigned i=0;i<m;i++){
        Candidate *c=cases+i;
        uint64_t a=now(CLOCK_MONOTONIC);
#ifdef AG_WITH_METAL
        if(c->mode==HAND_METAL) {
            uint64_t len;
            void *src=read_shader(argv[9],&len);
            ag_metal_pipeline *p=NULL;
            a=now(CLOCK_MONOTONIC);
            CHECK(ag_metal_prepare(s.context,src,len,0,&p));
            c->cold=now(CLOCK_MONOTONIC)-a;
            s.kernel=p;
            free(src);continue;
        }
#endif
        CHECK(ag_renderer_new(s.backend,s.context,shader,shader_size,
                              c->mode==FAST?AG_SPECIALIZE:AG_GENERIC,c->group,0,&c->renderer));
        if(c->mode==TILED) CHECK(ag_renderer_tile(c->renderer,tile,tile_size));
        CHECK(ag_renderer_warm(c->renderer,s.fused,NULL));
        c->cold=now(CLOCK_MONOTONIC)-a;
        a=now(CLOCK_MONOTONIC);
        CHECK(ag_renderer_warm(c->renderer,s.fused,NULL));
        c->warm=now(CLOCK_MONOTONIC)-a;
    }
    Sample *rows=calloc(m*n,sizeof(Sample));REQUIRE(rows);
    // A wrong/missing store must be detected even if a preceding candidate
    // happened to leave the expected frame in the output.
    for(unsigned i=0;i<m;i++){
        memset(s.words[RESULT],0x55,s.bytes);
        if(s.layers==2) memset(s.words[MIDDLE],0xa5,s.bytes);
        if(s.words[TEMP]) memset(s.words[TEMP],0x5a,ag_image_bytes(s.split));
        run(&s,&cases[i]); verify(&s,&cases[i]);
        cases[i].checked=digest(s.words[RESULT],w*h);
    }
    for(unsigned j=0;j<warm+n;j++){
        for(unsigned o=0;o<m;o++){
            unsigned i=(o+j)%m;
            Sample sample=run(&s,&cases[i]);
            if (j>=warm) rows[(j-warm)*m+i]=sample;
        }
    }
    verify(&s,&cases[(warm+n+m-2)%m]);
    // Recheck all candidates after the interleaved sweep. Do not time the
    // poison pattern, validation frame, full comparison or digest.
    for(unsigned i=0;i<m;i++){
        memset(s.words[RESULT],0x55,s.bytes);
        if(s.layers==2) memset(s.words[MIDDLE],0x12,s.bytes);
        if(s.words[TEMP]) memset(s.words[TEMP],0xa5,ag_image_bytes(s.split));
        run(&s,&cases[i]); verify(&s,&cases[i]);
        REQUIRE(cases[i].checked==digest(s.words[RESULT],w*h));
    }
    uint64_t peak=rss();
    uint64_t provider_hits=0,builds=0,driver_ns=0,transfers=0,transfer_bytes=0;
    char fingerprint[192]="cpu";
#ifdef AG_WITH_METAL
    if(s.backend==AG_METAL) {
        ag_metal_caps caps;ag_metal_stats stats;
        CHECK(ag_metal_get_caps(s.context,&caps));CHECK(ag_metal_get_stats(s.context,&stats));
        REQUIRE(stats.allocations==allocations && stats.live_bytes==resident);
        snprintf(fingerprint,sizeof fingerprint,"%s-%u-%u-%u",caps.fingerprint,caps.unified,
                 caps.max_group,caps.max_group_memory);
        provider_hits=stats.cache_hits;builds=stats.cache_misses;driver_ns=stats.compile_ns;
        transfers=stats.writes+stats.reads;transfer_bytes=stats.write_bytes+stats.read_bytes;
    }
#endif
#ifdef AG_WITH_VULKAN
    if(s.backend==AG_VULKAN) {
        ag_vk_caps caps;ag_vk_stats stats;
        CHECK(ag_vk_get_caps(s.context,&caps));CHECK(ag_vk_get_stats(s.context,&stats));
        REQUIRE(stats.allocations==allocations && stats.live_bytes==resident);
        snprintf(fingerprint,sizeof fingerprint,"%u-%u-%u-%u-%u-%u-" NS "-" NS,
                 caps.vendor,caps.device,caps.driver,caps.api,caps.max_groups_x,caps.max_groups_y,
                 caps.alignment_bytes,caps.max_range_bytes);
        builds=stats.pipeline_builds;
        transfers=stats.writes+stats.reads;transfer_bytes=stats.write_bytes+stats.read_bytes;
    }
#endif
    AGRenderStats stats[12]={0};
    for(unsigned i=0;i<m;i++) if(cases[i].renderer) CHECK(ag_renderer_stats(cases[i].renderer,stats+i));
    for(unsigned j=0;j<n;j++)for(unsigned i=0;i<m;i++){
        Candidate *c=&cases[i];
        Sample t=rows[j*m+i];
        printf("%u,%u,%u,%s,%s,%u,%u,%u," NS "," NS "," NS ",%u,%u," NS "," NS "," NS "," NS "," NS "," NS "," NS "," NS "," NS "," NS "," NS "," NS ",%016" PRIx64,
               s.backend,w,h,s.name,c->name,j,s.d.width,s.d.height,t.ns,t.cpu,t.gpu,t.dispatches,t.submits,
               t.allocs,t.payload,t.scratch,t.logical,t.params,t.metadata,peak,open_ns,split_ns,fused_ns,c->cold,c->warm,c->checked);
        printf("," NS "," NS "," NS "," NS "," NS "," NS "," NS "," NS "," NS ",%s\n",
               resident,allocations,transfers,transfer_bytes,stats[i].hits,stats[i].lookups,
               provider_hits,builds,driver_ns,fingerprint);
    }
    free(rows);free(tile);free(shader);free(s.expected);
    for(unsigned i=0;i<m;i++) ag_renderer_drop(cases[i].renderer);
    for(unsigned i=0;i<VIEWS;i++) release_buffer(&s,i);
#ifdef AG_WITH_METAL
    if(s.backend==AG_METAL) {ag_metal_release(s.kernel);ag_metal_release(s.context);}
#endif
#ifdef AG_WITH_VULKAN
    if(s.backend==AG_VULKAN) ag_vk_release(s.context);
#endif
    ag_image_drop(s.fused);ag_image_drop(s.split);
    return 0;
}
