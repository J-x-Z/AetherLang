/* One producer and a separate verifier. Only the local authority supplies
 * the expected extent and access. No mapping exists at fork time. */
#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#include "atransport.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#ifdef NDEBUG
#error Run this example with assertions enabled
#endif

enum { CAP=256, SIZE=262144 };
static uint64_t ns(void) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_MONOTONIC,&t));
    return t.tv_sec*UINT64_C(1000000000)+t.tv_nsec;
}
static uint64_t cpu_us(const struct rusage *u) {
    return (u->ru_utime.tv_sec+u->ru_stime.tv_sec)*UINT64_C(1000000)
           +u->ru_utime.tv_usec+u->ru_stime.tv_usec;
}
static int order(const void *x,const void *y) {
    uint64_t a=*(const uint64_t *)x,b=*(const uint64_t *)y;
    return (a>b)-(a<b);
}
static ATransportDesc desc(unsigned i,uint32_t rights,uint32_t domain) {
    return (ATransportDesc){{UINT64_C(0x100000003),i},SIZE,0,ATR_BUFFER,rights,domain,0};
}
static void consume(int s,int report,unsigned rounds) {
    ATransport *t=NULL;
    assert(!atr_open(1,&t));
    for (unsigned i=1;i<=rounds;i++) {
        ATransportDesc d=desc(i,ATR_READ,2);
        assert(!atr_receive_fd(t,s,&d));
        ATransportView v;
        assert(atr_acquire(t,d.ref,2,ATR_WRITE,&v)==ATR_DENIED);
        assert(!atr_acquire(t,d.ref,2,ATR_READ,&v) && v.bytes==SIZE);
        assert(atr_revoke(t,d.ref)==ATR_DEFERRED);
        assert(atr_lookup(t,d.ref,&d)==ATR_STALE && atr_close(t)==ATR_BUSY);
        /* The pin survives revocation, and a new borrow is forbidden. */
        ATransportView rejected;
        assert(atr_acquire(t,d.ref,2,ATR_READ,&rejected)==ATR_STALE);
        for (unsigned j=0;j<SIZE;j++) assert(v.data[j]==(uint8_t)(j*7+i));
        assert(!atr_release(t,&v,2,0));
        assert(atr_release(t,&v,2,0)==ATR_STALE);
        uint8_t ack[ATR_REF_BYTES];
        assert(!atr_ref_write(d.ref,ack,sizeof ack) && send(s,ack,sizeof ack,0)==sizeof ack);
    }
    ATransportStats stats;
    assert(!atr_stats(t,&stats) && !stats.live && !stats.pinned && !stats.mapped_bytes);
    assert(stats.imported==rounds && stats.reclaimed==rounds && !stats.copied_bytes);
    assert(stats.wire_bytes==rounds*ATR_REF_BYTES && stats.waits==rounds && !atr_close(t));
    assert(write(report,&stats,sizeof stats)==sizeof stats);
}
static void free_local(void *p) { free(p); }

int main(int argc,char **argv) {
    unsigned n=argc==1?64:(unsigned)strtoul(argv[1],NULL,10);
    assert(n && n<=CAP && atr_abi()==ATR_ABI);
    int pair[2],report[2];
    assert(!socketpair(AF_UNIX,SOCK_DGRAM,0,pair) && !pipe(report));
    pid_t pid=fork();
    assert(pid>=0);
    alarm(20);
    if (!pid) {
        close(pair[0]); close(report[0]); consume(pair[1],report[1],n);
        close(pair[1]); close(report[1]); _exit(0);
    }
    close(pair[1]); close(report[1]);
    int s=pair[0];
    ATransport *t=NULL;
    assert(!atr_open(2,&t));
    ATransportDesc host={{1,1},SIZE,0,ATR_BUFFER,ATR_READ|ATR_WRITE,1,0};
    uint8_t *local=malloc(SIZE);
    assert(local && !atr_attach(t,&host,local,free_local,local));
    uint64_t sample[CAP],begin=ns();
    for (unsigned i=1;i<=n;i++) {
        ATransportDesc d=desc(i,ATR_READ|ATR_WRITE|ATR_EXPORT,1);
        ATransportView writer,source;
        assert(!atr_acquire(t,host.ref,1,ATR_READ|ATR_WRITE,&source));
        for (unsigned j=0;j<SIZE;j++) source.data[j]=(uint8_t)(j*7+i);
        uint64_t start=ns();
        assert(!atr_create(t,&d) && !atr_acquire(t,d.ref,1,ATR_WRITE,&writer));
        assert(!atr_copy(t,&source,0,&writer,0,SIZE));
        assert(!atr_release(t,&source,1,0) && !atr_release(t,&writer,1,0));
        assert(!atr_send_fd(t,s,d.ref));
        /* Pin until a verified remote completion. A queued descriptor is not
         * itself proof that the consumer has finished reading our content. */
        assert(!atr_acquire(t,d.ref,1,ATR_READ,&writer) && !atr_release(t,&writer,2,1));
        assert(atr_revoke(t,d.ref)==ATR_DEFERRED && atr_close(t)==ATR_BUSY);
        uint8_t ack[ATR_REF_BYTES];
        ATransportRef released;
        assert(recv(s,ack,sizeof ack,0)==sizeof ack && !atr_ref_read(ack,sizeof ack,&released));
        assert(released.id==d.ref.id && released.generation==i);
        assert(!atr_signal(t,released,1) && atr_create(t,&d)==ATR_STALE);
        sample[i-1]=ns()-start;
    }
    uint64_t elapsed=ns()-begin;
    ATransportStats a,b;
    assert(read(report[0],&b,sizeof b)==sizeof b && !atr_stats(t,&a));
    close(report[0]);
    assert(a.copies==n && a.copied_bytes==(uint64_t)n*SIZE && a.reclaimed==n && a.deferred==n);
    assert(a.exported==n && a.live==1 && a.mapped_bytes==SIZE && !atr_close(t));
    int status;
    assert(waitpid(pid,&status,0)==pid && WIFEXITED(status) && WEXITSTATUS(status)==0);
    close(s);
    qsort(sample,n,sizeof *sample,order);
    struct rusage self,child;
    assert(!getrusage(RUSAGE_SELF,&self) && !getrusage(RUSAGE_CHILDREN,&child));
#ifdef __APPLE__
    const uint64_t unit=1;
#else
    const uint64_t unit=1024;
#endif
    printf("{\"rounds\":%u,\"payload_bytes\":%u,\"producer_copies\":%" PRIu64
           ",\"producer_copy_bytes\":%" PRIu64 ",\"consumer_copy_bytes\":%" PRIu64
           ",\"maps\":%" PRIu64 ",\"map_ns\":%" PRIu64 ",\"receive_waits\":%" PRIu64
           ",\"receive_ns\":%" PRIu64 ",\"peak_producer_mapping\":%" PRIu64
           ",\"producer_rss_bytes\":%" PRIu64 ",\"consumer_rss_bytes\":%" PRIu64
           ",\"cpu_us\":%" PRIu64 ",\"elapsed_ns\":%" PRIu64
           ",\"p50_ns\":%" PRIu64 ",\"p95_ns\":%" PRIu64 ",\"p99_ns\":%" PRIu64 "}\n",
           n,SIZE,a.copies,a.copied_bytes,b.copied_bytes,a.maps+b.maps,a.map_ns+b.map_ns,
           b.waits,b.wait_ns,a.peak_mapped,unit*self.ru_maxrss,unit*child.ru_maxrss,
           cpu_us(&self)+cpu_us(&child),elapsed,sample[(n*50-1)/100],sample[(n*95-1)/100],sample[(n*99-1)/100]);
    return 0;
}
