// Use an anonymous shared mapping as backing. The second process owns its own
// mapping table and receives only a relative offset. No guest pointer is cast.
#ifndef _WIN32
#define _GNU_SOURCE
#include <unistd.h>
#include <sys/mman.h>
#include <sys/wait.h>
#endif
#include "asys_region.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <inttypes.h>

enum { BYTES=65536, PAGE=16384 };
static void exchange(uint8_t *shared, uint64_t offset, uint64_t bytes) {
    assert(bytes==4096 && offset<=BYTES-bytes);
    uint8_t *q=shared+offset;
    for(uint32_t i=0;i<bytes;i++){assert(q[i]==(uint8_t)(i*17)); q[i]^=0xa5;}
}

int main(void) {
#ifndef _WIN32
    void *memory=mmap(NULL,BYTES+PAGE,PROT_READ|PROT_WRITE,MAP_SHARED|MAP_ANON,-1,0);
    assert(memory!=MAP_FAILED);
    int pair=1;
#else
    void *memory=calloc(1,BYTES+PAGE);
    assert(memory);
    int pair=0;
#endif
    uint8_t *backing=(uint8_t *)(((uintptr_t)memory+PAGE-1)&~(uintptr_t)(PAGE-1));
    void *pool=ag_pool_new(backing,BYTES,BYTES,4,27);
    uint64_t spare=0,h=0;
    assert(pool && !ag_pool_alloc(pool,6,PAGE,1,&spare));
    assert(!ag_pool_alloc(pool,8192,PAGE,2,&h));
    assert(!ag_pool_submit(pool,h,0,1));
    ASMapping m={77,9,BYTES,0x40000000,0x80000000,0x100000000ull,
                 AS_RIGHTS(AS_HOST,AS_READ_WRITE)|AS_RIGHTS(AS_GUEST,AS_READ_WRITE)|
                 AS_RIGHTS(AS_GPU,AS_READ),0};
    ASRegion *p=NULL,*second=NULL;
    assert(asys_region_open(pool,h,&m,AS_HOST,&p)==AS_BUSY && !p);
    assert(!ag_pool_complete(pool,0,1));
    assert(!asys_region_open(pool,h,&m,AS_HOST,&p));
    assert(asys_region_open(pool,h,&m,AS_HOST,&second)==AS_BUSY && !second);
    ASView prev,x;
    assert(asys_acquire(p,AS_HOST,AS_WRITE,4096,4096,4096,0,&x)==AS_SYNC);
    assert(asys_acquire(p,AS_HOST,AS_WRITE,4096,4097,4096,AS_ACQUIRED,&x)==AS_RANGE);
    assert(asys_acquire(p,AS_HOST,AS_WRITE,1,4096,4096,AS_ACQUIRED,&x)==AS_ALIGN);
    assert(!asys_acquire(p,AS_HOST,AS_WRITE,4096,4096,4096,AS_ACQUIRED,&x));
    assert(x.offset==PAGE+4096 && x.host==backing+x.offset && x.address==0);
    for(unsigned i=0;i<4096;i++) x.host[i]=(uint8_t)(i*17);
    // This coherent fixture exercises explicit acknowledgement requirements.
    assert(asys_release(p,&x,AS_GUEST,0)==AS_SYNC);
    assert(!asys_release(p,&x,AS_GUEST,AS_FLUSHED));
    prev=x;
    assert(asys_acquire(p,AS_HOST,AS_WRITE,0,1,1,AS_ACQUIRED,&x)==AS_PERMISSION);
    assert(!asys_acquire(p,AS_GUEST,AS_READ_WRITE,4096,4096,4096,AS_ACQUIRED,&x));
    assert(!x.host && x.address==m.guest+PAGE+4096 && x.generation==9);
    assert(asys_release(p,&prev,AS_HOST,AS_COMPLETED|AS_FLUSHED)==AS_STALE);
    assert(asys_region_close(p)==AS_BUSY);
#ifndef _WIN32
    pid_t child=fork();assert(child>=0);
    if(child==0) {exchange(backing,x.address-m.guest,x.bytes);_exit(0);}
    int status=0;
    assert(waitpid(child,&status,0)==child && WIFEXITED(status) && WEXITSTATUS(status)==0);
#else
    exchange(backing,x.address-m.guest,x.bytes);
#endif
    assert(asys_release(p,&x,AS_GPU,AS_FLUSHED)==AS_SYNC);
    assert(!asys_release(p,&x,AS_GPU,AS_COMPLETED|AS_FLUSHED));
    assert(asys_acquire(p,AS_GPU,AS_WRITE,4096,4096,1,AS_ACQUIRED,&x)==AS_PERMISSION);
    assert(!asys_acquire(p,AS_GPU,AS_READ,4096,4096,4096,AS_ACQUIRED,&x));
    assert(!x.host && x.address==m.gpu+PAGE+4096);
    // No GPU submission here. A real host finishes its GPU work before release.
    assert(!asys_release(p,&x,AS_HOST,AS_COMPLETED));
    assert(!asys_acquire(p,AS_HOST,AS_READ,4096,4096,4096,AS_ACQUIRED,&x));
    for(unsigned i=0;i<4096;i++) assert(x.host[i]==(uint8_t)((i*17)^0xa5));
    assert(!ag_pool_retire(pool,h) && ag_pool_stat(pool,AG_POOL_DEFERRED)==1);
    assert(!asys_release(p,&x,AS_HOST,0));
    ASRegionStats stats;
    assert(!asys_region_stats(p,&stats));
    assert(stats.owner_changes==3 && stats.acquisitions==4 && stats.bytes_viewed==16384);
    assert(!asys_region_close(p) && ag_pool_stat(pool,AG_POOL_DEFERRED)==0);
    assert(asys_region_open(pool,h,&m,AS_HOST,&p)==AS_STALE);
    assert(!ag_pool_retire(pool,spare));
    assert(!ag_pool_destroy(pool));
#ifndef _WIN32
    assert(!munmap(memory,BYTES+PAGE));
#else
    free(memory);
#endif
    printf("{\"two_processes\":%d,\"bytes\":4096,\"transfers\":3,\"rejected\":%" PRIu64 "}\n",
           pair,stats.rejections);
}
