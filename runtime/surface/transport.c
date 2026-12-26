/* Process-local owners and native resources. The portable compiler and
 * lifetime checks live in sys_transport.aeth. No thread or device is opened. */
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif
#include "transport_internal.h"
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <time.h>
#include <sys/mman.h>
#include <unistd.h>
#endif

_Static_assert(sizeof(ATLease)==72 && sizeof(ATransportView)==48, "64-bit transport ABI");
_Static_assert(sizeof(ATransportRoute)==72 && sizeof(ATransportPlan)==256, "cost ABI");

uint64_t atr_internal_now(void) {
#ifdef _WIN32
    LARGE_INTEGER f, n;
    if (!QueryPerformanceFrequency(&f) || !QueryPerformanceCounter(&n)) return 0;
    return n.QuadPart/f.QuadPart*UINT64_C(1000000000)
         + n.QuadPart%f.QuadPart*UINT64_C(1000000000)/f.QuadPart;
#else
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return 0;
    return t.tv_sec*UINT64_C(1000000000)+t.tv_nsec;
#endif
}
static ATEntry *find(ATransport *c,uint64_t id) {
    uint32_t index=(uint32_t)((id^(id>>32))%c->slots);
    for (uint32_t i=0;i<c->slots;i++) {
        ATEntry *e=&c->table[index];
        uint64_t key=e->lease.desc.ref.id;
        if (!key || key==id) return e;
        if (++index==c->slots) index=0;
    }
    return NULL;
}
/* Retain the highest successfully installed generation for every ID.
 * Failed imports never consume a slot or change the high-water mark. */
int32_t atr_internal_admit(ATransport *c,const ATransportDesc *d,ATEntry **out) {
    if (!c) return ATR_INVALID;
    int rc=atr_internal_desc(d);
    if (rc) return rc;
    ATEntry *e=find(c,d->ref.id);
    if (!e) return ATR_LIMIT;
    if (e->lease.desc.ref.generation>=d->ref.generation) return ATR_STALE;
    if (e->type) return ATR_BUSY;
    *out=e;
    return 0;
}
void atr_internal_install(ATransport *c,ATEntry *e,const ATransportDesc *d,unsigned type,int imported) {
    e->lease=(ATLease){.desc=*d};
    e->type=type;
    if (imported) c->stats.imported++; else c->stats.created++;
    c->stats.live++;
    if (e->base) {
        c->stats.mapped_bytes+=d->bytes;
        if (c->stats.mapped_bytes>c->stats.peak_mapped) c->stats.peak_mapped=c->stats.mapped_bytes;
    }
}
static ATEntry *match(ATransport *c,ATransportRef r) {
    ATEntry *e=find(c,r.id);
    return e && e->type && e->lease.desc.ref.generation==r.generation?e:NULL;
}
static void reclaim(ATransport *c,ATEntry *e) {
    ATransportRef last=e->lease.desc.ref;
    if (e->base) c->stats.mapped_bytes-=e->lease.desc.bytes;
#ifndef _WIN32
    if (e->type==AT_FILE) {
        munmap(e->base,(size_t)e->lease.desc.bytes);
        close(e->fd);
    }
#endif
    if (e->retire) e->retire(e->user);
    memset(e,0,sizeof *e);
    e->lease.desc.ref=last;
    c->stats.live--;
    c->stats.reclaimed++;
}
int32_t atr_open(uint32_t slots,ATransport **out) {
    if (!out) return ATR_INVALID;
    *out=NULL;
    if (!slots || slots>65536) return ATR_INVALID;
    ATransport *c=calloc(1,sizeof *c+slots*sizeof(ATEntry));
    if (!c) return ATR_MEMORY;
    c->slots=slots;
    *out=c;
    return 0;
}
int32_t atr_close(ATransport *c) {
    if (!c) return ATR_INVALID;
    if (c->sending) return ATR_BUSY;
    for (uint32_t i=0;i<c->slots;i++)
        if (c->table[i].type && atr_internal_pending(&c->table[i].lease)) return ATR_BUSY;
    for (uint32_t i=0;i<c->slots;i++) if (c->table[i].type) reclaim(c,&c->table[i]);
    free(c);
    return 0;
}
int32_t atr_stats(const ATransport *c,ATransportStats *out) {
    if (!c || !out) return ATR_INVALID;
    *out=c->stats;
    return 0;
}
int32_t atr_attach(ATransport *c,const ATransportDesc *d,void *p,ATransportRetire release,void *user) {
    ATEntry *e;
    int rc=atr_internal_admit(c,d,&e);
    if (rc) return rc;
    if (!p || !release || (d->rights&ATR_EXPORT)) return ATR_INVALID;
    if ((uintptr_t)p>UINTPTR_MAX-d->bytes) return ATR_BOUNDS;
    e->base=p;
    e->retire=release;
    e->user=user;
    atr_internal_install(c,e,d,AT_MAPPING,1);
    return 0;
}
int32_t atr_lookup(ATransport *c,ATransportRef r,ATransportDesc *out) {
    if (!c || !out) return ATR_INVALID;
    ATEntry *e=match(c,r);
    if (!e || e->lease.revoked) return ATR_STALE;
    *out=e->lease.desc;
    return 0;
}
int32_t atr_internal_export(ATransport *c,ATransportRef r,unsigned type,ATEntry **out) {
    if (!c) return ATR_INVALID;
    ATEntry *e=match(c,r);
    if (!e) return ATR_STALE;
    int rc=atr_internal_check(&e->lease,e->lease.desc.owner,ATR_EXPORT);
    if (rc) return rc;
    if (e->type!=type) return ATR_UNAVAILABLE;
    *out=e;
    return 0;
}
int32_t atr_acquire(ATransport *c,ATransportRef r,uint32_t owner,uint32_t rights,ATransportView *out) {
    if (!c || !out || !rights || rights>3) return ATR_INVALID;
    ATEntry *e=match(c,r);
    int rc=e?atr_internal_check(&e->lease,owner,rights):ATR_STALE;
    if (rc) { c->stats.rejected++; return rc; }
    if (e->lock) {
        uint64_t start=atr_internal_now();
        rc=e->lock(e,rights);
        c->stats.waits++;
        c->stats.wait_ns+=atr_internal_now()-start;
        if (rc) return rc;
        c->stats.mapped_bytes+=e->lease.desc.bytes;
        if (c->stats.mapped_bytes>c->stats.peak_mapped) c->stats.peak_mapped=c->stats.mapped_bytes;
    }
    e->lease.borrowed=rights;
    c->stats.pinned++;
    *out=(ATransportView){r,++e->lease.serial,e->base,e->lease.desc.bytes,rights,owner};
    return 0;
}
int32_t atr_internal_view(ATransport *c,const ATransportView *v,uint32_t rights,ATEntry **out) {
    if (!c || !v) return ATR_INVALID;
    ATEntry *e=match(c,v->ref);
    if (!e) return ATR_STALE;
    int rc=atr_internal_validate(&e->lease,v,e->base,0);
    if (rc) return rc;
    if ((v->rights&rights)!=rights) return ATR_DENIED;
    *out=e;
    return 0;
}
int32_t atr_release(ATransport *c,const ATransportView *v,uint32_t owner,uint64_t ready) {
    if (!c || !v || !owner) return ATR_INVALID;
    ATEntry *e=match(c,v->ref);
    if (!e) return ATR_STALE;
    int rc=atr_internal_validate(&e->lease,v,e->base,ready);
    if (rc) return rc;
    if (e->unlock) {
        if ((rc=e->unlock(e))) return rc;
        c->stats.mapped_bytes-=e->lease.desc.bytes;
    }
    e->lease.borrowed=0;
    e->lease.desc.owner=owner;
    e->lease.desc.ready=ready;
    c->stats.pinned--;
    if (e->lease.revoked && !atr_internal_pending(&e->lease)) reclaim(c,e);
    return 0;
}
int32_t atr_signal(ATransport *c,ATransportRef r,uint64_t completed) {
    if (!c) return ATR_INVALID;
    ATEntry *e=match(c,r);
    if (!e) return ATR_STALE;
    int rc=atr_internal_signal(&e->lease,completed);
    if (!rc && e->lease.revoked && !atr_internal_pending(&e->lease)) reclaim(c,e);
    return rc;
}
int32_t atr_revoke(ATransport *c,ATransportRef r) {
    if (!c) return ATR_INVALID;
    ATEntry *e=match(c,r);
    if (!e || e->lease.revoked) return ATR_STALE;
    e->lease.revoked=1;
    c->stats.revoked++;
    if (atr_internal_pending(&e->lease)) {c->stats.deferred++;return ATR_DEFERRED;}
    reclaim(c,e);
    return 0;
}
void atr_internal_copy_stats(ATransport *c,uint64_t copies,uint64_t bytes) {
    c->stats.copies+=copies;
    c->stats.copied_bytes+=bytes;
}
int32_t atr_copy(ATransport *c,const ATransportView *src,uint64_t from,
                 const ATransportView *dst,uint64_t to,uint64_t n) {
    ATEntry *a,*b;
    int rc=atr_internal_view(c,src,ATR_READ,&a);
    if (rc) return rc;
    rc=atr_internal_view(c,dst,ATR_WRITE,&b);
    if (rc) return rc;
    if (!n || n>src->bytes || from>src->bytes-n || n>dst->bytes || to>dst->bytes-n) return ATR_BOUNDS;
    if (a==b && from==to) return 0;
    if (a!=b && a->type==b->type &&
        ((a->type==AT_FILE && ((a->anonymous || b->anonymous) ||
          (a->inode==b->inode && a->device==b->device))) ||
         (a->type==AT_SURFACE && a->inode==b->inode))) {
        // Separate virtual addresses can name the same pages. In particular,
        // Darwin POSIX shared memory can report both st_dev and st_ino as 0.
        uint8_t *tmp=malloc((size_t)n);
        if (!tmp) return ATR_MEMORY;
        memcpy(tmp,src->data+from,(size_t)n);
        memcpy(dst->data+to,tmp,(size_t)n);
        free(tmp);
        atr_internal_copy_stats(c,2,2*n);
    } else {
        memmove(dst->data+to,src->data+from,(size_t)n);
        atr_internal_copy_stats(c,1,n);
    }
    return 0;
}

static _Atomic uint64_t next_epoch=1;
static uint64_t fresh_epoch(void) {
    uint64_t e=atomic_load_explicit(&next_epoch,memory_order_relaxed);
    while (e && !atomic_compare_exchange_weak_explicit(&next_epoch,&e,e+1,
            memory_order_relaxed,memory_order_relaxed)) {}
    return e;
}
int32_t atr_bind(ATransport *c,const ATransportChannel *channel) {
    if (!c || !channel || !channel->path || channel->path>11 || !channel->send ||
        !channel->modes || channel->modes>511 || !channel->kinds ||
        channel->kinds>4095 || channel->features>255) return ATR_INVALID;
    if (c->sending) return ATR_BUSY;
    uint64_t epoch=fresh_epoch();
    if (!epoch) return ATR_LIMIT;
    uint32_t i=channel->path-1;
    c->channels[i]=*channel;
    c->offers[i]=(ATransportOffer){ATR_BIT(channel->path),channel->modes,channel->kinds,channel->features};
    c->epoch=epoch;
    return 0;
}
int32_t atr_unbind(ATransport *c,uint32_t path) {
    if (!c || !path || path>11) return ATR_INVALID;
    if (c->sending) return ATR_BUSY;
    uint64_t epoch=fresh_epoch();
    if (!epoch) return ATR_LIMIT;
    c->channels[path-1]=(ATransportChannel){0};
    c->offers[path-1]=(ATransportOffer){0};
    c->epoch=epoch;
    return 0;
}
int32_t atr_select(ATransport *c,const ATransportOffer *a,const ATransportOffer *b,
                   const ATransportRequest *r,const ATransportRoute *routes,uint32_t n,
                   ATransportPlan *out) {
    if (!c) return ATR_INVALID;
    int rc=atr_internal_compile(a,b,r,routes,n,c->offers,out);
    if (!rc) out->epoch=c->epoch;
    return rc;
}
int32_t atr_send(ATransport *c,const ATransportPlan *p,const uint8_t *message,uint32_t size) {
    if (!c || !p || !message || !size || !p->path || p->path>11 || !p->mode || p->mode>9 ||
        p->count>ATR_MAX_ROUTES || p->index>=p->count || p->rejected[p->index]) return ATR_INVALID;
    if (c->sending) return ATR_BUSY;
    if (!p->epoch || p->epoch!=c->epoch) return ATR_STALE;
    const ATransportChannel *ch=&c->channels[p->path-1];
    if (!ch->send || !(ch->modes&ATR_BIT(p->mode))) return ATR_UNAVAILABLE;
    c->sending=1;
    int32_t rc=ch->send(ch->user,p->mode,message,size);
    c->sending=0;
    if (!rc) { c->stats.sent++; c->stats.wire_bytes+=size; }
    return rc;
}
