/* Darwin-only capability transport. The host establishes private endpoints.
 * An IOSurface send right and the two-word reference travel atomically. */
#ifdef __APPLE__
#include "transport_internal.h"
#include <CoreFoundation/CoreFoundation.h>
#include <IOSurface/IOSurface.h>
#include <mach/mach.h>
#include <string.h>

typedef struct {
    mach_msg_header_t head;
    mach_msg_body_t body;
    mach_msg_port_descriptor_t surface;
    uint8_t reference[ATR_REF_BYTES];
} ATRMessage;
enum { ATR_MSG_ID=0x41545231 };

static int32_t surface_lock(ATEntry *e,uint32_t rights) {
    IOSurfaceRef s=e->user;
    IOSurfaceLockOptions mode=rights&ATR_WRITE?0:kIOSurfaceLockReadOnly;
    if (IOSurfaceLock(s,mode,NULL)!=KERN_SUCCESS) return ATR_IO;
    e->base=IOSurfaceGetBaseAddress(s);
    if (!e->base) {IOSurfaceUnlock(s,mode,NULL);return ATR_UNAVAILABLE;}
    return 0;
}
static int32_t surface_unlock(ATEntry *e) {
    IOSurfaceLockOptions mode=e->lease.borrowed&ATR_WRITE?0:kIOSurfaceLockReadOnly;
    if (IOSurfaceUnlock(e->user,mode,NULL)!=KERN_SUCCESS) return ATR_IO;
    e->base=NULL;
    return 0;
}
static void drop_surface(void *s) { CFRelease(s); }

int32_t atr_import_surface(ATransport *c,const ATransportDesc *d,void *surface) {
    ATEntry *e=NULL;
    int rc=atr_internal_admit(c,d,&e);
    if (rc) return rc;
    if (!surface || d->kind!=ATR_IOSURFACE || CFGetTypeID(surface)!=IOSurfaceGetTypeID()) return ATR_INVALID;
    if (IOSurfaceGetPlaneCount(surface)) return ATR_UNAVAILABLE;
    if (d->bytes>IOSurfaceGetAllocSize(surface)) return ATR_BOUNDS;
    uint64_t identity=IOSurfaceGetID(surface);
    for (uint32_t i=0;i<c->slots;i++) {
        if (c->table[i].type==AT_SURFACE && c->table[i].inode==identity) return ATR_ALIAS;
    }
    e->user=(void *)CFRetain(surface);
    e->retire=drop_surface;
    e->inode=identity; /* local alias check only */
    e->lock=surface_lock;e->unlock=surface_unlock;
    atr_internal_install(c,e,d,AT_SURFACE,1);
    return 0;
}

int32_t atr_send_surface(ATransport *c,uint32_t port,ATransportRef r,uint32_t timeout_ms) {
    if (!MACH_PORT_VALID(port)) return ATR_INVALID;
    ATEntry *e;
    int rc=atr_internal_export(c,r,AT_SURFACE,&e);
    if (rc) return rc;
    ATRMessage m={0};
    if (atr_ref_write(r,m.reference,sizeof m.reference)) return ATR_INVALID;
    mach_port_t send=IOSurfaceCreateMachPort(e->user);
    if (!MACH_PORT_VALID(send)) return ATR_IO;
    m.head.msgh_id=ATR_MSG_ID;
    m.head.msgh_bits=MACH_MSGH_BITS_COMPLEX|MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0);
    m.head.msgh_remote_port=port;
    m.body.msgh_descriptor_count=1;
    m.surface.name=send;
    m.surface.disposition=MACH_MSG_TYPE_COPY_SEND;
    m.surface.type=MACH_MSG_PORT_DESCRIPTOR;
    mach_msg_return_t kr=mach_msg(&m.head,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof m,0,
                                 MACH_PORT_NULL,timeout_ms,MACH_PORT_NULL);
    mach_port_deallocate(mach_task_self(),send);
    if (kr!=MACH_MSG_SUCCESS) return kr==MACH_SEND_TIMED_OUT?ATR_AGAIN:ATR_IO;
    c->stats.exported++;c->stats.sent++;c->stats.wire_bytes+=ATR_REF_BYTES;
    return 0;
}
int32_t atr_receive_surface(ATransport *c,uint32_t port,const ATransportDesc *d,uint32_t timeout_ms) {
    if (!c || !d || !MACH_PORT_VALID(port)) return ATR_INVALID;
    struct { ATRMessage m; mach_msg_max_trailer_t trailer; } packet={0};
    ATRMessage *m=&packet.m;
    uint64_t start=atr_internal_now();
    mach_msg_return_t kr=mach_msg(&m->head,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof packet,
                                 port,timeout_ms,MACH_PORT_NULL);
    c->stats.waits++;c->stats.wait_ns+=atr_internal_now()-start;
    if (kr!=MACH_MSG_SUCCESS) return kr==MACH_RCV_TIMED_OUT?ATR_AGAIN:ATR_IO;
    int32_t rc=ATR_FORMAT;
    if (m->head.msgh_id==ATR_MSG_ID && m->head.msgh_size==sizeof *m &&
        (m->head.msgh_bits&MACH_MSGH_BITS_COMPLEX) && !m->head.msgh_remote_port &&
        m->body.msgh_descriptor_count==1 && m->surface.type==MACH_MSG_PORT_DESCRIPTOR &&
        m->surface.disposition==MACH_MSG_TYPE_PORT_SEND && MACH_PORT_VALID(m->surface.name)) {
        ATransportRef key;
        rc=atr_ref_read(m->reference,sizeof m->reference,&key);
        if (!rc && (key.id!=d->ref.id || key.generation!=d->ref.generation)) rc=ATR_STALE;
        if (!rc) {
            IOSurfaceRef s=IOSurfaceLookupFromMachPort(m->surface.name);
            rc=s?atr_import_surface(c,d,s):ATR_FORMAT;
            if (s) CFRelease(s);
        }
    }
    /* Lookup retains the surface, not the received right. Destroy on all
     * successful receives, including stale references and unexpected types. */
    mach_msg_destroy(&m->head);
    if (!rc) {c->stats.received++;c->stats.wire_bytes+=ATR_REF_BYTES;}
    return rc;
}
#endif
