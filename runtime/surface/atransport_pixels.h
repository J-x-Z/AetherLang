#ifndef AETHER_SURFACE_TRANSPORT_PIXELS_H
#define AETHER_SURFACE_TRANSPORT_PIXELS_H
#include "atransport.h"
#include "gfx_transfer.h"
#ifdef __cplusplus
extern "C" {
#endif
/* Actual local CPU damage transfer with the Graphics SDK. Strides in u32
 * pixels. No submission, automatic format inference or color conversion. */
typedef struct { uint32_t width,height,x,y,w,h,src_stride,dst_stride,src_format,dst_format; } ATransportRect;
int32_t atr_pixels(ATransport *, const ATransportView *src, const ATransportView *dst,
                   const ATransportRect *, AGTransferPlan *out);
#ifdef __cplusplus
}
#endif
#endif
