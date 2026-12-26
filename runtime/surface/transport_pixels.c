#include "atransport_pixels.h"
#include "transport_internal.h"

static AGTransferEndpoint endpoint(const ATransportView *v,uint32_t stride,uint32_t format) {
    return (AGTransferEndpoint){.object=v->ref.id,.generation=v->ref.generation,.bytes=v->bytes,
        .valid_through=1,.kind=AG_X_CPU_PRIVATE,.format=format,.stride=stride,.alignment=4,
        .access=v->rights,.owner=v->owner,.mapped=(uint32_t *)v->data};
}
int32_t atr_pixels(ATransport *c,const ATransportView *src,const ATransportView *dst,
                   const ATransportRect *area,AGTransferPlan *out) {
    if (!area || !out) return ATR_INVALID;
    ATEntry *a,*b;
    int rc=atr_internal_view(c,src,ATR_READ,&a);
    if (rc) return rc;
    rc=atr_internal_view(c,dst,ATR_WRITE,&b);
    if (rc) return rc;
    if (src->owner!=dst->owner) return ATR_DENIED;
    if (a==b || (a->type==AT_FILE && b->type==AT_FILE &&
        (a->anonymous || b->anonymous || (a->inode==b->inode && a->device==b->device)))) return ATR_ALIAS;
    AGTransferEndpoint from=endpoint(src,area->src_stride,area->src_format);
    AGTransferEndpoint to=endpoint(dst,area->dst_stride,area->dst_format);
    AGTransferRequest request={.frame=1,.src_generation=from.generation,.dst_generation=to.generation,
        .owner=src->owner,.caps=AG_X_CAN_CPU,.width=area->width,.height=area->height,
        .x=area->x,.y=area->y,.w=area->w,.h=area->h};
    rc=ag_transfer_cpu(&from,&to,&request,out);
    if (rc==AG_X_ALIAS) return ATR_ALIAS;
    if (rc==AG_X_BOUNDS) return ATR_BOUNDS;
    if (rc) return ATR_INVALID;
    atr_internal_copy_stats(c,out->copies,out->copied_bytes);
    return 0;
}
