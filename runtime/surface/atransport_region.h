#ifndef AETHER_SURFACE_TRANSPORT_REGION_H
#define AETHER_SURFACE_TRANSPORT_REGION_H
#include "atransport.h"
#include "asys_region.h"
#ifdef __cplusplus
extern "C" {
#endif
/* Borrow a validated AS_HOST view until final transport retirement. The host
 * keeps this token and the region alive through release. Start with {0}. */
typedef struct { ASRegion *region; ASView view; int32_t release_status; } ATransportRegion;
int32_t atr_attach_region(ATransport *, const ATransportDesc *, ATransportRegion *,
                          ASRegion *, uint64_t offset, uint32_t alignment, uint32_t sync);
#ifdef __cplusplus
}
#endif
#endif
