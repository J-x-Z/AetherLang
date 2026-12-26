#ifndef AETHER_SURFACE_ADELTA_H
#define AETHER_SURFACE_ADELTA_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

typedef struct ADelta ADelta;
enum { ADELTA_OK=0, ADELTA_INVALID=-1, ADELTA_BOUNDS=-2, ADELTA_BUDGET=-3,
       ADELTA_NOMEM=-4, ADELTA_STATE=-5, ADELTA_STALE=-6, ADELTA_FORMAT=-7,
       ADELTA_UNAVAILABLE=-8, ADELTA_CORRUPT=-9 };
enum { ADELTA_TX=1, ADELTA_RX=2 };
enum { ADELTA_DESKTOP, ADELTA_EDITOR, ADELTA_TERMINAL, ADELTA_BROWSER,
       ADELTA_VIDEO, ADELTA_GAME, ADELTA_WINDOWS, ADELTA_HIDPI, ADELTA_REMOTE };
/* Negotiated capabilities. ONLY_SHARED requires SHARE and reserves no frame storage. */
enum { ADELTA_SHARE=1, ADELTA_LZ4=2, ADELTA_ZSTD=4, ADELTA_ONLY_SHARED=8,
       ADELTA_BATCH=16 }; /* opt in only when supported by both peers */
enum { ADELTA_KEY=1, ADELTA_SHARED=2, ADELTA_DAMAGE=4, ADELTA_PLAIN=8 };
enum { ADELTA_FULL=1, ADELTA_PATCH=2, ADELTA_REPEAT=3, ADELTA_REF=4 };
enum { ADELTA_RAW=0, ADELTA_CODEC_LZ4=1, ADELTA_CODEC_ZSTD=2 };
enum { ADELTA_HEADER=112, ADELTA_MAX_DAMAGE=256 };

typedef struct {
    uint64_t session, object, generation, budget; /* nonzero, budget in bytes per context */
    uint32_t width, height, tile, scene, mbps, caps, role, scale; /* physical pixels, scale 1/2 */
} ADeltaConfig;
typedef struct {
    uint32_t tile, scroll_limit, dense_percent, compression_floor, mbps, preferred;
} ADeltaPolicy;
/* Pixel addresses scoped to the calling process. offset, pitch and words in u32 units. */
typedef struct {
    const uint32_t *pixels;
    uint64_t words, resource, generation;
    uint32_t offset, pitch;
} ADeltaView;
typedef struct { uint64_t sequence; uint32_t flags; int32_t scroll_y; } ADeltaFrame;
typedef struct { uint32_t x,y,w,h; } ADeltaRect;
typedef struct { const uint8_t *data; uint64_t bytes; } ADeltaPacket;
typedef struct {
    uint64_t sequence, base, raw_bytes, wire_bytes, copied_bytes, compared_bytes, resident_bytes;
    uint32_t mode, codec, rects, copies;
    int32_t scroll_y;
    uint32_t attempted_codec;
} ADeltaStats;

uint32_t adelta_abi(void);
uint32_t adelta_capabilities(void);
int32_t adelta_policy(const ADeltaConfig *, ADeltaPolicy *);
uint64_t adelta_required(const ADeltaConfig *); /* zero on invalid configuration */
int32_t adelta_new(const ADeltaConfig *, ADelta **);
void adelta_drop(ADelta *);
/* DAMAGE promises complete coverage. SHARED requires a retained, ready mapping.
 * One in flight. Packet is borrowed until finish. Stats pointers are optional. */
int32_t adelta_encode(ADelta *, const ADeltaFrame *, const ADeltaView *,
                      const ADeltaRect *, uint32_t count, ADeltaPacket *, ADeltaStats *);
int32_t adelta_finish(ADelta *, uint64_t sequence, uint32_t accepted);
int32_t adelta_decode(ADelta *, const ADeltaPacket *, const ADeltaView *shared, ADeltaStats *);
int32_t adelta_view(const ADelta *, ADeltaView *); /* RX, borrowed until successful decode/drop */
int32_t adelta_stats(const ADelta *, ADeltaStats *); /* last committed frame incl. ACK copies */
int32_t adelta_release_shared(ADelta *); /* detach RX mapping, keep replay watermark */

/* Optional external work, never invoked implicitly. Costs include queue and readback time.
 * A GPU result is a complete damage list for the last acknowledged CPU image.
 * A video packet travels on a separately negotiated channel, outside ADL1. */
enum { ADELTA_ROUTE_CPU, ADELTA_ROUTE_SHARED, ADELTA_ROUTE_GPU, ADELTA_ROUTE_VIDEO };
enum { ADELTA_READY=1, ADELTA_GPU_DIFF=2, ADELTA_HW_VIDEO=4 };
typedef struct {
    uint32_t available, changed_permille;
    uint64_t cpu_us, gpu_us, video_us, video_bytes;
} ADeltaOffer;
int32_t adelta_route(const ADeltaConfig *, const ADeltaOffer *); /* route or negative error */
typedef int32_t (*ADeltaGpuDiff)(void *, const ADeltaConfig *, const ADeltaView *previous,
                                const ADeltaView *current, ADeltaRect *, uint32_t capacity, uint32_t *count);
typedef int32_t (*ADeltaVideoEncode)(void *, const ADeltaConfig *, const ADeltaFrame *,
                                    const ADeltaView *, ADeltaPacket *);
#ifdef __cplusplus
}
#endif
#endif
