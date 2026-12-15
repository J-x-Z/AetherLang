// Portable, deliberately simple interpreter of the workgroup execution model
// for generated C. One pthread per lane, one group at a time. Generated kernels
// cannot issue host calls. No runtime linkage to an accelerator is required.
#ifndef AETHER_DEVICE_CPU_H
#define AETHER_DEVICE_CPU_H
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <math.h>
typedef uint32_t uint;
typedef struct { atomic_uint fault; uint n[7]; } AdMeta;
_Static_assert(sizeof(AdMeta)==32, "metadata layout");
#define min(x,y) ((x)<(y)?(x):(y))
#define max(x,y) ((x)>(y)?(x):(y))
static void ad_body(uint,uint,uint,void **,AdMeta *);
static pthread_mutex_t ad_serial=PTHREAD_MUTEX_INITIALIZER,ad_mutex=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t ad_changed=PTHREAD_COND_INITIALIZER;
static uint ad_arrived,ad_round;
static int ad_start;
static void ad_sync(void) {
    pthread_mutex_lock(&ad_mutex);
    const uint r=ad_round;
    if (++ad_arrived==64) {
        ad_arrived=0;
        ++ad_round;
        pthread_cond_broadcast(&ad_changed);
    } else while (r==ad_round) pthread_cond_wait(&ad_changed,&ad_mutex);
    pthread_mutex_unlock(&ad_mutex);
}
typedef struct { uint lane,groups; void **args; AdMeta *meta; } AdWorker;
static void *ad_thread(void *raw) {
    AdWorker *w=raw;
    pthread_mutex_lock(&ad_mutex);
    while (!ad_start) pthread_cond_wait(&ad_changed,&ad_mutex);
    int started=ad_start;
    pthread_mutex_unlock(&ad_mutex);
    if (started>0) for (uint group=0;group<w->groups;group++) {
        ad_body(w->lane,group,group*64+w->lane,w->args,w->meta);
        ad_sync();
    }
    return NULL;
}
int aether_device_reference_v1(void **args, const uint *lengths, uint count, uint layout, uint groups) {
    if (!args || !lengths || count!=AD_COUNT || layout!=AD_LAYOUT || !groups || groups>65535) return 1;
    AdMeta meta={0};
    for (uint i=0;i<count;i++) {
        if (!args[i] || !lengths[i] || (uintptr_t)args[i]%4) return 1;
        for (uint j=0;j<i;j++) if (args[i]==args[j]) return 12;
        meta.n[i]=lengths[i];
    }
    pthread_mutex_lock(&ad_serial);
    AdWorker data[64];
    pthread_t threads[64];
    ad_start=0;
    uint i=0;
    for (;i<64;i++) {
        data[i]=(AdWorker){i,groups,args,&meta};
        if (pthread_create(&threads[i],NULL,ad_thread,&data[i])) break;
    }
    pthread_mutex_lock(&ad_mutex);
    ad_start=i==64?1:-1;
    pthread_cond_broadcast(&ad_changed);
    pthread_mutex_unlock(&ad_mutex);
    for (uint j=0;j<i;j++) pthread_join(threads[j],NULL);
    pthread_mutex_unlock(&ad_serial);
    return i!=64?7:atomic_load(&meta.fault)?5:0;
}
#endif
