#include "atransport_apr.h"
#include "transport_internal.h"
#include <string.h>

static int32_t status(int32_t rc) {
    if (rc==AP_OK) return 0;
    if (rc==AP_AGAIN) return ATR_AGAIN;
    if (rc==AP_BUSY) return ATR_BUSY;
    if (rc==AP_UNSUPPORTED) return ATR_UNAVAILABLE;
    if (rc==AP_BOUNDS) return ATR_BOUNDS;
    if (rc==AP_TRUNCATED || rc==AP_CLOSED || rc==AP_IO) return ATR_IO;
    return ATR_FORMAT;
}
static int32_t send_apr(void *user,uint32_t mode,const uint8_t *data,uint32_t n) {
    (void)mode;
    ATransportAPR *a=user;
    if (a->producer) {
        APFrame header;
        APSpan span;
        a->last=ap_inspect(data,n,&header);
        if (!a->last) a->last=ap_reserve(a->producer,&span);
        if (a->last) return status(a->last);
        if (n>span.capacity) {
            ap_release(a->producer,span.ticket);
            a->last=AP_BOUNDS;
            return ATR_BOUNDS;
        }
        memmove(span.data,data,n);
        atr_internal_copy_stats(a->owner,1,n);
        a->last=ap_publish(a->producer,span.ticket,n);
        if (a->last) ap_release(a->producer,span.ticket);
        return status(a->last);
    }
    if (a->pending && (a->pending!=data || a->bytes!=n)) return ATR_BUSY;
    if (a->last<0) return status(a->last);
    a->last=ap_send_frame(&a->stream,data,n,&a->progress);
    if (a->last==AP_AGAIN) {
        a->pending=data; a->bytes=n;
    } else if (!a->last) {
        a->pending=NULL; a->bytes=0; a->progress=0;
    }
    return status(a->last);
}
static int32_t bind_channel(ATransport *c,ATransportAPR *a,uint32_t path,
                            const APTransport *t,APRing *r) {
    if (!a || !c) return ATR_INVALID;
    if (a->pending || (a->owner && a->owner!=c)) return ATR_BUSY;
    for (unsigned i=0;i<11;i++) {
        if (i!=path-1 && c->channels[i].send==send_apr && c->channels[i].user==a) return ATR_BUSY;
    }
    ATransportChannel ch={path,ATR_BIT(ATR_STAGE)|ATR_BIT(ATR_METADATA),4095,
                          ATR_SAME_OBJECT,a,send_apr};
    int rc=atr_bind(c,&ch);
    if (!rc) {
        ATransportAPR fresh={.owner=c,.producer=r};
        if (t) fresh.stream=*t;
        *a=fresh;
    }
    return rc;
}
int32_t atr_bind_apr(ATransport *c,ATransportAPR *a,const APTransport *t) {
    if (!t || !t->send || !t->receive) return ATR_INVALID;
    uint32_t path;
    switch(t->kind) {
        case AP_TCP: path=ATR_TCP; break;
        case AP_UNIX: path=ATR_UNIX; break;
        case AP_VSOCK: path=ATR_VSOCK; break;
        case AP_QUIC: path=ATR_QUIC; break;
        default: return ATR_UNAVAILABLE;
    }
    return bind_channel(c,a,path,t,NULL);
}
int32_t atr_bind_ring(ATransport *c,ATransportAPR *a,APRing *producer) {
    if (!producer || !producer->base || producer->role!=AP_PRODUCER) return ATR_INVALID;
    return bind_channel(c,a,ATR_RING,NULL,producer);
}
int32_t atr_receive_apr(ATransport *c,const APTransport *t,APReader *r) {
    if (!c || !t || !r || r->status!=AP_MORE) return ATR_INVALID;
    uint64_t start=atr_internal_now();
    int rc=ap_receive_frame(t,r);
    c->stats.wait_ns+=atr_internal_now()-start;
    c->stats.waits++;
    if (!rc) {c->stats.received++;c->stats.wire_bytes+=r->used;}
    return status(rc);
}
