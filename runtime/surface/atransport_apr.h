#ifndef AETHER_SURFACE_TRANSPORT_APR_H
#define AETHER_SURFACE_TRANSPORT_APR_H
#include "atransport.h"
#include "asys_protocol.h"
#ifdef __cplusplus
extern "C" {
#endif
/* Optional libaether_protocol_io and libaether_protocol adapter. The caller
 * owns the binding, stream/ring and storage until unbound. Initialize to zero.
 * On ATR_AGAIN retry the same immutable APR1 frame before switching paths. */
typedef struct {
    ATransport *owner;
    APTransport stream;
    APRing *producer;
    const uint8_t *pending;
    uint32_t bytes, progress;
    int32_t last;
} ATransportAPR;
int32_t atr_bind_apr(ATransport *, ATransportAPR *, const APTransport *);
int32_t atr_bind_ring(ATransport *, ATransportAPR *, APRing *producer);
int32_t atr_receive_apr(ATransport *, const APTransport *, APReader *);
#ifdef __cplusplus
}
#endif
#endif
