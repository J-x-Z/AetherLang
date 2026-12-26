#define _GNU_SOURCE 1
#define _DARWIN_C_SOURCE 1
#include "asurface.h"
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

/* Separate producer process, six actual shared images and two generations
   of frames in flight. Only the damaged tiles are written and read. */
enum { WINDOWS=24, GROUPS=3, EDGE=8, SAMPLE=64 };
static const uint32_t width[GROUPS]={1920,2560,3840}, height[GROUPS]={1080,1440,2160};
static uint32_t *images[2][GROUPS];
static ASurfaceRuntime *runtime;
static ASurfaceRef windows[WINDOWS];
static ASurfaceReceipt pending[2][WINDOWS];
static uint64_t created, retired, checked_pixels;
#define REQUIRE(expr) do { if (!(expr)) { \
    fprintf(stderr,"%s:%d: %s\n",__FILE__,__LINE__,#expr); exit(1); } } while (0)
#define OK(expr) REQUIRE((expr)==0)

static uint64_t ns(clockid_t clock) {
    struct timespec t;
    OK(clock_gettime(clock,&t));
    return (uint64_t)t.tv_sec*1000000000u+(uint64_t)t.tv_nsec;
}
static uint64_t now(void) {
#ifdef CLOCK_MONOTONIC_RAW
    return ns(CLOCK_MONOTONIC_RAW);
#else
    return ns(CLOCK_MONOTONIC);
#endif
}
static uint64_t peak(void) {
    struct rusage u;
    OK(getrusage(RUSAGE_SELF,&u));
#ifdef __APPLE__
    return (uint64_t)u.ru_maxrss;
#else
    return (uint64_t)u.ru_maxrss*1024;
#endif
}
static uint64_t image_bytes(unsigned g) {return (uint64_t)width[g]*height[g]*4;}
static ASurfaceRef buffer(uint64_t turn,unsigned g) {
    return (ASurfaceRef){10+g,1+(turn&1)};
}
static ASurfaceRect tile(uint64_t turn,unsigned i) {
    return (ASurfaceRect){(int32_t)((i/GROUPS)*16),(int32_t)((turn/2)%64)*EDGE,EDGE,EDGE};
}
static void send_token(int fd,uint64_t t) {
    ssize_t written;
    do {written=write(fd,&t,sizeof t);} while(written<0 && errno==EINTR);
    REQUIRE(written==(ssize_t)sizeof t);
}
static uint64_t receive(int fd) {
    uint64_t t;
    ssize_t n;
    do {n=read(fd,&t,sizeof t);} while(n<0 && errno==EINTR);
    REQUIRE(n==(ssize_t)sizeof t);
    return t;
}
static uint32_t pattern(uint64_t turn,unsigned i) {
    return (uint32_t)(turn*31337u+i*4099u+7u);
}
static void produce(int input,int ack) {
    for (;;) {
        uint64_t turn=receive(input);
        if (turn==UINT64_MAX) _exit(0);
        for (unsigned i=0;i<WINDOWS;i++) {
            unsigned g=i%GROUPS;
            ASurfaceRect q=tile(turn,i);
            uint32_t *base=images[turn&1][g];
            for (unsigned y=0;y<EDGE;y++) {
                uint32_t *row=base+(q.y+y)*width[g]+q.x;
                for (unsigned x=0;x<EDGE;x++) row[x]=pattern(turn,i)+y*EDGE+x;
            }
        }
        send_token(ack,turn+1);
    }
}
static void open_window(unsigned i) {
    const unsigned g=i%GROUPS, scale=1+(i&1);
    const uint32_t roles[]={ASURF_TOPLEVEL,ASURF_WINDOWS,ASURF_MACOS,ASURF_REMOTE};
    OK(asurf_create(runtime,1+(uint64_t)i*WINDOWS,roles[i%4],NULL,0,&windows[i]));
    ASurfaceState s;
    OK(asurf_get_state(runtime,&windows[i],ASURF_PENDING,&s));
    s.logical_width=width[g]/scale; s.logical_height=height[g]/scale;
    s.physical_width=width[g]; s.physical_height=height[g];
    s.geometry=(ASurfaceRect){(int32_t)i*20,(int32_t)i*25,s.logical_width,s.logical_height};
    s.buffer_scale=scale; s.fractional_scale=scale*120;
    s.pixel_format=0x34325241; s.alpha_mode=ASURF_ALPHA_OPAQUE;
    OK(asurf_state(runtime,&windows[i],&s));
    created++;
}
static void drain(uint64_t turn) {
    for (unsigned i=0;i<WINDOWS;i++) {
        uint64_t t=pending[turn&1][i].ticket;
        ASurfaceRelease release;
        OK(asurf_complete(runtime,t)); OK(asurf_release(runtime,t,&release));
        REQUIRE(release.buffer.id==10+i%GROUPS && release.buffer.generation==1+(turn&1));
        REQUIRE(release.remaining==(WINDOWS-1-i)/GROUPS && release.emit==(i>=WINDOWS-GROUPS));
        ASurfaceCallbacks cb;
        int rc=asurf_callbacks(runtime,t,&cb);
        if (rc==ASURF_STALE) {
            ASurfaceFrame abandoned;
            OK(asurf_frame(runtime,t,&abandoned));
            REQUIRE(abandoned.flags&ASURF_ORPHAN);
            REQUIRE(abandoned.surface.generation!=windows[i].generation);
        } else {
            REQUIRE(!rc && cb.count==1 && cb.ids[0]==turn*WINDOWS+i+1);
            REQUIRE(cb.surface.id==windows[i].id && cb.surface.generation==windows[i].generation);
        }
        OK(asurf_retire(runtime,t)); retired++;
    }
}
static uint64_t cycle(uint64_t turn,int request,int response) {
    if (turn>=2) drain(turn-2);
    if (turn && turn%7==0) {
        unsigned i=(unsigned)((turn/7)%WINDOWS);
        ASurfaceRef old=windows[i];
        OK(asurf_destroy(runtime,&old));
        open_window(i);
        REQUIRE(old.generation!=windows[i].generation && asurf_detach(runtime,&old)==ASURF_STALE);
    }
    send_token(request,turn);
    uint64_t latency=0;
    for (unsigned i=0;i<WINDOWS;i++) {
        ASurfaceRef b=buffer(turn,i%GROUPS);
        ASurfaceRect q=tile(turn,i);
        OK(asurf_attach(runtime,&windows[i],&b,turn+1));
        OK(asurf_damage(runtime,&windows[i],&q,ASURF_PHYSICAL));
        OK(asurf_request_frame(runtime,&windows[i],turn*WINDOWS+i+1));
        int sampled=turn%SAMPLE==0 && i==(turn/SAMPLE)%WINDOWS;
        uint64_t start=sampled?now():0;
        OK(asurf_commit(runtime,&windows[i],&pending[turn&1][i]));
        if(sampled) latency=now()-start;
    }
    uint64_t token=receive(response);
    REQUIRE(token==turn+1);
    uint64_t timestamp=now();
    for (unsigned i=0;i<WINDOWS;i++) {
        ASurfaceReceipt tx=pending[turn&1][i];
        OK(asurf_acquire(runtime,tx.ticket,token));
        ASurfaceFrame f;
        OK(asurf_frame(runtime,tx.ticket,&f));
        unsigned g=i%GROUPS;
        REQUIRE(f.ready && f.damage.count==1 && f.buffer.generation==1+(turn&1));
        ASurfaceRect q=f.damage.rects[0];
        REQUIRE(q.width==EDGE && q.height==EDGE && q.x>=0 && q.y>=0);
        REQUIRE(q.x+q.width<=width[g] && q.y+q.height<=height[g]);
        uint32_t *base=images[turn&1][g];
        for(unsigned y=0;y<EDGE;y++) {
            const uint32_t *row=base+(q.y+y)*width[g]+q.x;
            for(unsigned x=0;x<EDGE;x++) REQUIRE(row[x]==pattern(turn,i)+y*EDGE+x);
        }
        checked_pixels+=EDGE*EDGE;
        OK(asurf_present(runtime,tx.transaction,timestamp));
    }
    return latency;
}
int main(int argc,char **argv) {
    REQUIRE(argc==3);
    unsigned seconds=(unsigned)strtoul(argv[1],NULL,10);
    REQUIRE(seconds<=3600);
    uint64_t mapped=0;
    for(unsigned slot=0;slot<2;slot++) for(unsigned g=0;g<GROUPS;g++) {
        size_t n=(size_t)image_bytes(g);
        images[slot][g]=mmap(NULL,n,PROT_READ|PROT_WRITE,MAP_ANON|MAP_SHARED,-1,0);
        REQUIRE(images[slot][g]!=MAP_FAILED); mapped+=n;
    }
    int cmd[2],ack[2];
    OK(pipe(cmd)); OK(pipe(ack));
    pid_t producer=fork(); REQUIRE(producer>=0);
    if (!producer) { close(cmd[1]); close(ack[0]); produce(cmd[0],ack[1]); }
    close(cmd[0]); close(ack[1]);
    runtime=asurf_new(WINDOWS,WINDOWS*2,GROUPS*2);
    REQUIRE(runtime);
    for(unsigned i=0;i<WINDOWS;i++) open_window(i);
    FILE *csv=fopen(argv[2],"w"); REQUIRE(csv);
    fputs("rounds,elapsed_ns,host_cpu_ns,host_peak_rss_bytes,sampled_commit_ns,created\n",csv);
    uint64_t turns=0, wall=now(), cpu=ns(CLOCK_PROCESS_CPUTIME_ID), first_peak=0, elapsed=0;
    do {
        uint64_t latency=cycle(turns++,cmd[1],ack[0]);
        for(unsigned i=1;i<SAMPLE;i++) cycle(turns++,cmd[1],ack[0]);
        elapsed=now()-wall;
        uint64_t host=ns(CLOCK_PROCESS_CPUTIME_ID)-cpu;
        uint64_t rss=peak();
        if(turns==SAMPLE*4) first_peak=rss;
        fprintf(csv,"%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
                turns,elapsed,host,rss,latency,created);
    } while(turns<SAMPLE*8 || elapsed<(uint64_t)seconds*1000000000u);
    drain(turns-2); drain(turns-1);
    send_token(cmd[1],UINT64_MAX); close(cmd[1]); close(ack[0]);
    int status; REQUIRE(waitpid(producer,&status,0)==producer && WIFEXITED(status) && WEXITSTATUS(status)==0);
    struct rusage child; OK(getrusage(RUSAGE_CHILDREN,&child));
    uint64_t producer_us=(uint64_t)(child.ru_utime.tv_sec+child.ru_stime.tv_sec)*1000000u+
                       (uint64_t)(child.ru_utime.tv_usec+child.ru_stime.tv_usec);
    uint64_t host=ns(CLOCK_PROCESS_CPUTIME_ID)-cpu;
    elapsed=now()-wall;
    OK(fclose(csv));
    for(unsigned i=0;i<WINDOWS;i++) OK(asurf_destroy(runtime,&windows[i]));
    ASurfaceStats s;
    OK(asurf_stats(runtime,&s));
    REQUIRE(s.commits==turns*WINDOWS && s.presented==s.commits && s.released==s.commits);
    REQUIRE(s.callbacks+s.cancelled==s.commits && s.cancelled==created-WINDOWS);
    REQUIRE(s.buffer_releases==turns*GROUPS && s.peak_frames==WINDOWS*2);
    REQUIRE(!s.buffers && !s.frames && !s.surfaces && s.commits==retired);
    OK(asurf_drop(runtime));
    for(unsigned slot=0;slot<2;slot++) for(unsigned g=0;g<GROUPS;g++)
        OK(munmap(images[slot][g],(size_t)image_bytes(g)));
    printf("{\"windows\":%u,\"rounds\":%" PRIu64 ",\"created\":%" PRIu64
           ",\"commits\":%" PRIu64 ",\"elapsed_ns\":%" PRIu64 ",\"host_cpu_ns\":%" PRIu64
           ",\"producer_cpu_us\":%" PRIu64 ",\"reserved_bytes\":%" PRIu64
           ",\"mapped_bytes\":%" PRIu64 ",\"bytes_checked\":%" PRIu64
           ",\"buffer_releases\":%" PRIu64 ",\"callbacks\":%" PRIu64
           ",\"cancelled\":%" PRIu64 ",\"unchanged\":%" PRIu64
           ",\"warm_peak_rss_bytes\":%" PRIu64 ",\"peak_rss_bytes\":%" PRIu64
           ",\"peak_frames\":%u,\"live_after_drain\":%u}\n",WINDOWS,turns,created,
           s.commits,elapsed,host,producer_us,s.reserved_bytes,mapped,checked_pixels*4,s.buffer_releases,
           s.callbacks,s.cancelled,s.unchanged,first_peak,peak(),s.peak_frames,s.buffers+s.frames+s.surfaces);
}
