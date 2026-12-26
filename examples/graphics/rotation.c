/* Headless Metal replay. One shared payload buffer, two logical windows,
 * four targets. GPU callbacks only publish results to a host event owner. */
#define _DARWIN_C_SOURCE
#include "gfx_pool.h"
#include "gfx_metal.h"
#include <inttypes.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#define CHECK(e) do {if (!(e)) {fprintf(stderr,"rotation:%d: %s\n",__LINE__,#e);exit(1);}} while (0)
#define OK(e) CHECK((e)==0)
#define METAL(e) do {int rc_=(e);if (rc_) {fprintf(stderr,"rotation:%d: %s: %s\n",__LINE__,#e,ag_metal_strerror(rc_));exit(1);}} while (0)
enum { W=1920,H=1080,ROWS=64,DEPTH=3,GRANULE=16384,MIB=1048576,COMMAND=8*MIB };
static const unsigned lengths[]={8306688,147456,MIB,COMMAND,262144,
    GRANULE,GRANULE,8306688,8306688,8306688,8306688};
static uint64_t ns(void) {return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);}
static uint64_t cpu(clockid_t clock) {
    struct timespec t;
    OK(clock_gettime(clock,&t));
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
struct sample {
    uint64_t input,start,enqueue,returned,callback,ack,cpu,offset,used,ticket;
    unsigned target,y,rows;
    int request;
    ag_metal_timing timing;
};
struct replay {
    void *pool,*pace;
    ag_metal_context *ctx;
    ag_metal_pipeline *pipeline;
    ag_metal_buffer *buffer;
    struct sample *samples;
    unsigned head,waits,pending,rotations,stalls,overlaps,pinned_until,depth,unseen;
    uint64_t id[11],old,align,wait_ns,pixels;
};
static pthread_mutex_t lock=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t event=PTHREAD_COND_INITIALIZER;
static void completed(void *user,const ag_metal_timing *timing) {
    struct sample *s=user;
    uint64_t end=ns();
    OK(pthread_mutex_lock(&lock));
    s->timing=*timing;s->callback=end;
    OK(pthread_cond_signal(&event));
    OK(pthread_mutex_unlock(&lock));
}
/* A callback for k+1 may be observed before k. Advance only the contiguous
 * prefix on this queue. There is no polling loop or per-frame GPU wait. */
static void advance(struct replay *r) {
    struct sample *s=&r->samples[r->head];
    OK(pthread_mutex_lock(&lock));
    if (!s->callback) {
        uint64_t t=ns();r->waits++;
        while (!s->callback) OK(pthread_cond_wait(&event,&lock));
        r->wait_ns+=ns()-t;
    }
    OK(pthread_mutex_unlock(&lock));
    METAL(s->timing.status);
    CHECK(!s->timing.fault && s->callback>=s->enqueue);
    s->ack=ns();
    OK(ag_pool_complete(r->pool,0,r->head));
    OK(ag_pace_finish(r->pace,s->ticket,s->callback,0));
    r->head++;
}
static ag_metal_view view(struct replay *r,uint64_t h) {
    uint64_t off=ag_pool_offset(r->pool,h),bytes=ag_pool_size(r->pool,h);
    CHECK(off!=UINT64_MAX && !(off%4) && !(bytes%4) && bytes>=4*W*H);
    CHECK(off+bytes<=ag_metal_length(r->buffer));
    return (ag_metal_view){r->buffer,(uint32_t)(off/4),(uint32_t)(bytes/4)};
}
static int dispatch(struct replay *r,ag_metal_frame *f,unsigned op,uint64_t src,
                    uint64_t dst,unsigned y,unsigned rows) {
    uint32_t p[AG_METAL_PARAMS]={op,W,H,W,W,H,W,W,0,y,W,rows,255};
    ag_metal_view in=view(r,src);
    int status=ag_metal_dispatch(f,r->pipeline,p,in,in,view(r,dst),W*rows,64);
    if (!status) r->pixels+=(uint64_t)W*rows;
    return status;
}
static void release_old(struct replay *r) {
    OK(ag_pool_release(r->pool,r->old));
    CHECK(ag_pool_offset(r->pool,r->old)==UINT64_MAX);
    r->old=0;
}
static void rotate(struct replay *r,unsigned f,unsigned mb) {
    CHECK(!r->old);
    uint64_t next=0,old_offset=ag_pool_offset(r->pool,r->id[3]);
    r->rotations++;r->old=r->id[3];
    OK(ag_pool_retire(r->pool,r->old));
    CHECK(ag_pool_waiting(r->pool,0)==f-1);
    OK(pthread_mutex_lock(&lock));
    if (!r->samples[f-1].callback) r->unseen++;
    OK(pthread_mutex_unlock(&lock));
    int status=ag_pool_alloc(r->pool,COMMAND,r->align,f,&next);
    r->samples[f].request=status;
    if (mb==50) {
        CHECK(status==AG_POOL_AGAIN && !next);
        r->stalls++;
        while (r->head<f) advance(r);
        CHECK(!ag_pool_waiting(r->pool,0));
        CHECK(ag_pool_offset(r->pool,r->old)==old_offset);
        release_old(r);
        OK(ag_pool_alloc(r->pool,COMMAND,r->align,f,&next));
        CHECK(ag_pool_offset(r->pool,next)==old_offset);
    } else {
        CHECK(!status && ag_pool_offset(r->pool,next)!=old_offset);
        CHECK(ag_pool_stat(r->pool,AG_POOL_DEFERRED_BYTES)==COMMAND);
        r->pinned_until=f+DEPTH;r->overlaps++;
    }
    OK(ag_pool_retain(r->pool,next));
    r->id[3]=next;
}
static void render(struct replay *r,unsigned f,unsigned mb) {
    uint64_t begin_cpu=cpu(CLOCK_THREAD_CPUTIME_ID);
    struct sample *s=&r->samples[f];
    s->target=((f-1)/2)%4;
    unsigned w=s->target%2;
    s->input=ns();
    /* A pair of input notifications is drained as one event. The host
     * retains the payload here as a deterministic damage coordinate. */
    OK(ag_pace_input(r->pace,w,s->input));
    OK(ag_pace_input(r->pace,w,ns()));
    OK(ag_pace_offer(r->pace,w,f,s->input,0,1));
    unsigned input=0;
    for (;;) {
        uint64_t e[6];
        s->start=ns();
        int action=ag_pace_poll(r->pace,s->start,e);
        if (action==AG_PACE_INPUT) {
            CHECK(e[0]==w && e[5]==s->input);
            input++;
            s->rows=f%2?H:ROWS;
            s->y=f%2?0:(f*37u)%(H-ROWS+1);
        } else if (action==AG_PACE_BLOCKED) {
            CHECK(r->head<f);advance(r);
        } else {
            CHECK(action==AG_PACE_SUBMIT && e[0]==w && e[1]==f && input==1 && e[5]==s->input);
            s->ticket=e[4];break;
        }
    }
    if (r->old && f>=r->pinned_until) release_old(r);
    unsigned refresh=(f-1)%493==0;
    if (refresh && f>1) rotate(r,f,mb);
    s->offset=ag_pool_offset(r->pool,r->id[3]);
    s->used=ag_pool_stat(r->pool,AG_POOL_USED);
    uint64_t target=r->id[7+s->target],batch[]={r->id[3],target,r->id[0]},ticket=0;
    OK(ag_pool_prepare(r->pool,batch,2+refresh,0,f,&ticket));
    ag_metal_frame *frame=NULL;
    int status=ag_metal_begin(r->ctx,&frame);
    /* The GPU itself populates the new generation. No CPU reads or writes
     * of the shared buffer are allowed during this interval. */
    if (!status && refresh) status=dispatch(r,frame,1,r->id[0],r->id[3],0,H);
    if (!status) status=dispatch(r,frame,f%2?1:32,r->id[3],target,s->y,s->rows);
    s->enqueue=ns();
    if (!status) status=ag_metal_submit(frame,completed,s);
    s->returned=ns();
    if (status) {
        OK(ag_pool_rollback(r->pool,ticket));
        OK(ag_pace_finish(r->pace,s->ticket,s->returned,status));
        if (frame) ag_metal_release(frame);
        METAL(status);
    }
    OK(ag_pool_commit(r->pool,ticket));
    int progress=ag_metal_poll(frame,NULL);
    if (progress==AG_METAL_PENDING) r->pending++;
    else METAL(progress);
    ag_metal_release(frame);
    unsigned active=f+1-r->head;
    if (active>r->depth) r->depth=active;
    CHECK(active<=DEPTH);
    s->cpu=cpu(CLOCK_THREAD_CPUTIME_ID)-begin_cpu;
}
static uint32_t pixel(unsigned i) {return 0xff000000u|((i*0x1193u+0x503070u)&0xffffffu);}
static uint32_t swizzle(uint32_t v) {return (v&0xff00ff00u)|((v&255u)<<16)|((v>>16)&255u);}
static void initialize(struct replay *r,unsigned mb) {
    METAL(ag_metal_alloc(r->ctx,mb*MIB,&r->buffer));
    uint8_t *base=ag_metal_contents(r->buffer);
    CHECK(base && ag_metal_length(r->buffer)==mb*MIB);
    r->align=GRANULE;
    while ((uintptr_t)base%r->align) r->align/=2;
    CHECK(r->align>=4);
    /* The guest has a 64 MiB address window. Only the prefix backed by
     * the 50/58 MiB MTLBuffer is addressable through a view. */
    r->pool=ag_pool_new(base,64*MIB,mb*MIB,24,1);
    r->pace=ag_pace_new(2,DEPTH);
    CHECK(r->pool && r->pace);
    for (unsigned w=0;w<2;w++)
        OK(ag_pace_window(r->pace,w,AG_PACE_THROUGHPUT,1,16666667,0));
    for (unsigned i=0;i<11;i++) {
        OK(ag_pool_alloc(r->pool,lengths[i],r->align,0,&r->id[i]));
        uint32_t *p=(uint32_t *)ag_pool_map(r->pool,r->id[i]);
        CHECK(p);
        memset(p,0x6b,lengths[i]);
        if (!i) for (unsigned j=0;j<W*H;j++) p[j]=pixel(j);
        OK(ag_pool_unmap(r->pool,r->id[i]));
    }
    CHECK(ag_pool_stat(r->pool,AG_POOL_USED)==51412992);
    OK(ag_pool_retain(r->pool,r->id[3]));
}
static uint64_t verify(struct replay *r,unsigned frames) {
    uint64_t checksum=0;
    for (unsigned t=0;t<4;t++) {
        unsigned f=frames;
        while (r->samples[f].target!=t) f--;
        unsigned y=r->samples[f].y,rows=r->samples[f].rows;
        uint32_t *p=(uint32_t *)ag_pool_map(r->pool,r->id[7+t]);
        CHECK(p);
        for (unsigned i=0;i<W*H;i++) {
            uint32_t v=pixel(i);
            if (rows!=H && i/W>=y && i/W<y+rows) v=swizzle(v);
            CHECK(p[i]==v);
            checksum=checksum*31+p[i];
        }
        for (unsigned i=W*H;i<lengths[7+t]/4;i++) CHECK(p[i]==0x6b6b6b6b);
        OK(ag_pool_unmap(r->pool,r->id[7+t]));
    }
    return checksum;
}
static void trace(FILE *out,const struct sample *a,unsigned frames) {
    fprintf(out,"frame,target,y,rows,request,offset,used,dispatches,input_ns,start_ns,enqueue_ns,return_ns,"
                "callback_ns,ack_ns,cpu_ns,elapsed_ns,gpu_ns,queue_ns\n");
    for (unsigned f=1;f<=frames;f++) {
        const struct sample *s=&a[f];
        fprintf(out,"%u,%u,%u,%u,%d,%" PRIu64 ",%" PRIu64 ",%u,%" PRIu64 ",%" PRIu64 ",%" PRIu64
                ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
                f,s->target,s->y,s->rows,s->request,s->offset,s->used,s->timing.dispatches,
                s->input,s->start,s->enqueue,s->returned,s->callback,s->ack,s->cpu,s->timing.elapsed_ns,
                s->timing.gpu_ns,s->timing.queue_ns);
    }
    OK(fclose(out));
}
#define FIELD(name,value) printf(",\"" #name "\":%" PRIu64,(uint64_t)(value))
int main(int argc,char **argv) {
    if (argc<2 || argc>5) {
        fprintf(stderr,"usage: rotation gfx_image.metal [50|58 [FRAMES [NEW_TRACE.csv]]]\n");
        return 2;
    }
    unsigned mb=argc>=3?(unsigned)strtoul(argv[2],NULL,10):50;
    unsigned frames=argc>=4?(unsigned)strtoul(argv[3],NULL,10):3000;
    CHECK((mb==50 || mb==58) && frames>=494 && frames<=100000);
    FILE *file=fopen(argv[1],"rb"),*csv=argc==5?fopen(argv[4],"wx"):NULL;
    CHECK(file && (argc<5 || csv));
    OK(fseek(file,0,SEEK_END));
    long len=ftell(file);CHECK(len>0 && len<16*MIB);
    rewind(file);
    char *msl=malloc(len);
    CHECK(msl && fread(msl,1,len,file)==(size_t)len);
    OK(fclose(file));
    struct replay r={.head=1,.samples=calloc(frames+1,sizeof(struct sample))};
    CHECK(r.samples && ag_metal_abi()==AG_METAL_ABI);
    METAL(ag_metal_open(NULL,NULL,2,DEPTH,&r.ctx));
    METAL(ag_metal_prepare(r.ctx,msl,len,0,&r.pipeline));
    free(msl);
    initialize(&r,mb);
    uint64_t start=ns(),proc=cpu(CLOCK_PROCESS_CPUTIME_ID);
    for (unsigned f=1;f<=frames;f++) render(&r,f,mb);
    while (r.head<=frames) advance(&r);
    uint64_t wall=ns()-start,total=cpu(CLOCK_PROCESS_CPUTIME_ID)-proc;
    if (r.old) release_old(&r);
    ag_metal_caps caps;
    ag_metal_stats m;
    METAL(ag_metal_get_caps(r.ctx,&caps));
    METAL(ag_metal_get_stats(r.ctx,&m));
    CHECK(m.submissions==frames && m.completions==frames && !m.in_flight && !m.failures);
    CHECK(m.dispatches==frames+1+r.rotations && m.allocations==1 && m.peak_bytes==mb*MIB);
    CHECK(ag_pace_stat(r.pace,AG_PACE_COMPLETIONS)==frames && ag_pace_stat(r.pace,AG_PACE_INPUTS)==frames);
    uint64_t checksum=verify(&r,frames);
    OK(ag_pool_release(r.pool,r.id[3]));
    for (unsigned i=0;i<11;i++) OK(ag_pool_retire(r.pool,r.id[i]));
    CHECK(!ag_pool_stat(r.pool,AG_POOL_USED));
    struct rusage usage;
    OK(getrusage(RUSAGE_SELF,&usage));
    printf("{\"device\":\"%s\",\"fingerprint\":\"%s\"",caps.name,caps.fingerprint);
    FIELD(frames,frames);FIELD(wall_ns,wall);FIELD(process_cpu_ns,total);
    FIELD(rss_peak_bytes,usage.ru_maxrss);FIELD(checksum,checksum);FIELD(verified_pixels,4*W*H);
    FIELD(physical_payload_bytes,m.peak_bytes);FIELD(window_bytes,ag_pool_stat(r.pool,AG_POOL_WINDOW));
    FIELD(pool_peak,ag_pool_stat(r.pool,AG_POOL_PEAK));FIELD(pool_peak_end,ag_pool_stat(r.pool,AG_POOL_PEAK_END));
    FIELD(pool_allocations,ag_pool_stat(r.pool,AG_POOL_ALLOCATIONS));
    FIELD(pool_reclaimed,ag_pool_stat(r.pool,AG_POOL_RECLAIMED));
    FIELD(pool_stalls,ag_pool_stat(r.pool,AG_POOL_STALLS));FIELD(alignment,r.align);
    FIELD(rotations_before_previous_callback,r.unseen);
    FIELD(rotations,r.rotations);FIELD(stalls,r.stalls);FIELD(overlaps,r.overlaps);
    FIELD(pace_blocked,ag_pace_stat(r.pace,AG_PACE_BACKPRESSURE));
    FIELD(input_batches,ag_pace_stat(r.pace,AG_PACE_INPUTS));FIELD(input_events,2*frames);
    FIELD(peak_unacknowledged,r.depth);FIELD(nonblocking_pending,r.pending);
    FIELD(event_waits,r.waits);FIELD(event_wait_ns,r.wait_ns);
    FIELD(gpu_logical_pixel_bytes,r.pixels*8);FIELD(initial_host_stores,51412992+4*W*H);
    FIELD(host_payload_copies,m.reads+m.writes+ag_pool_stat(r.pool,AG_POOL_COPIES));
    FIELD(host_payload_copy_bytes,m.read_bytes+m.write_bytes+ag_pool_stat(r.pool,AG_POOL_COPIED_BYTES));
#define STAT(key) FIELD(key,m.key)
    STAT(compile_ns);STAT(cache_hits);STAT(cache_misses);STAT(allocations);STAT(metadata_allocations);
    STAT(dispatches);STAT(submissions);STAT(completions);STAT(peak_frames);STAT(parameter_bytes);
    STAT(metadata_bytes);STAT(backpressure);STAT(gpu_ns);STAT(queue_ns);STAT(failures);
    puts("}");
    if (csv) trace(csv,r.samples,frames);
    OK(ag_pace_destroy(r.pace));OK(ag_pool_destroy(r.pool));
    ag_metal_release(r.buffer);ag_metal_release(r.pipeline);ag_metal_release(r.ctx);
    free(r.samples);
    return 0;
}
