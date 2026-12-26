#include "atransport_region.h"
#include <stddef.h>

static void release_region(void *user) {
    ATransportRegion *b=user;
    b->release_status=asys_release(b->region,&b->view,AS_HOST,0);
    if (!b->release_status) {
        b->region=NULL;
        b->view=(ASView){0};
    }
}
int32_t atr_attach_region(ATransport *c,const ATransportDesc *d,ATransportRegion *token,
                          ASRegion *region,uint64_t offset,uint32_t align,uint32_t sync) {
    if (!c || !d || !region || !token || d->kind!=ATR_GUEST_REGION) return ATR_INVALID;
    if (d->rights!=ATR_READ || d->ready) return ATR_DENIED;
    if (token->region) return ATR_BUSY;
    ASView v;
    int rc=asys_acquire(region,AS_HOST,AS_READ,offset,d->bytes,align,sync,&v);
    if (rc) {
        if (rc==AS_SYNC) return ATR_WAIT;
        if (rc==AS_PERMISSION) return ATR_DENIED;
        if (rc==AS_BUSY) return ATR_BUSY;
        if (rc==AS_STALE) return ATR_STALE;
        return ATR_BOUNDS;
    }
    *token=(ATransportRegion){region,v,0};
    rc=(v.object==d->ref.id && v.generation==d->ref.generation && v.host)
        ?atr_attach(c,d,v.host,release_region,token):ATR_STALE;
    if (rc) release_region(token);
    return token->release_status?ATR_IO:rc;
}
