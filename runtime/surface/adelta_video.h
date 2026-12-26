#ifndef AETHER_SURFACE_ADELTA_VIDEO_H
#define AETHER_SURFACE_ADELTA_VIDEO_H
#include "adelta.h"
#ifdef __cplusplus
extern "C" {
#endif

/* Optional macOS VideoToolbox adapter, separate from libaether_delta.a.
 * Opaque BGRA8 only. H.264 is lossy. Use ADL1 for alpha or exact results.
 * One serialized owner per context. Authenticate the transport separately.
 * Compile delta_video.c and link VideoToolbox, CoreMedia, CoreVideo and
 * CoreFoundation only in clients which opt in to this adapter. */
typedef struct ADeltaVideo ADeltaVideo;
enum { ADELTA_VIDEO_AUTO, ADELTA_VIDEO_REQUIRE_HW, ADELTA_VIDEO_SOFTWARE };
enum { ADELTA_VIDEO_HW_NO, ADELTA_VIDEO_HW_YES, ADELTA_VIDEO_HW_UNKNOWN };
typedef struct {
    uint32_t fps, bitrate, key_interval, mode; /* bits/s, key interval in frames */
} ADeltaVideoOptions;
typedef struct {
    uint64_t sequence, base, packet_bytes, copied_bytes;
    uint32_t hardware, key;
    int32_t native_status;
    uint32_t reserved;
} ADeltaVideoStats;

uint32_t adelta_video_abi(void);
/* Select ADELTA_TX or ADELTA_RX. RX opens the decoder on the first key.
 * The per-context budget covers explicit host staging, not VT internals.
 * Even dimensions, minimum 16x16, maximum 4096 per side and 4096x2160 pixels. */
int32_t adelta_video_new(const ADeltaConfig *, const ADeltaVideoOptions *, ADeltaVideo **);
void adelta_video_drop(ADeltaVideo *);
/* ADeltaVideoEncode callback. Sequence increases strictly. ADELTA_KEY
 * forces a sync frame, other flags unsupported. Packet borrowed until the
 * next encode/drop. Request a key after loss, mode changes or rejection. */
int32_t adelta_video_encode(void *, const ADeltaConfig *, const ADeltaFrame *,
                            const ADeltaView *, ADeltaPacket *);
/* Decoded BGRA is borrowed until next successful decode/drop. Failures
 * preserve the last output. ADV1 and ADL1 have separate frame histories. */
int32_t adelta_video_decode(ADeltaVideo *, const ADeltaPacket *, ADeltaView *);
int32_t adelta_video_stats(const ADeltaVideo *, ADeltaVideoStats *);

#ifdef __cplusplus
}
#endif
#endif
