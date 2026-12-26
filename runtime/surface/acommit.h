#ifndef AETHER_COMMIT_H
#define AETHER_COMMIT_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* SurfaceCommitV1. One channel per direction and session, externally serialized.
 * This is a host record. Never cast the received byte stream to ASCCommit. */
#define ASC_ABI 1u
#define ASC_HEADER 72u
#define ASC_MAX_RECTS 64u
#define ASC_MAX_BYTES 1096u
enum { ASC_FULL=1, ASC_DETACH=2 };
enum { ASC_OK=0, ASC_INVALID=-1, ASC_RANGE=-2, ASC_STALE=-5,
       ASC_ORDER=-11, ASC_FORMAT=-14 };
typedef struct { int32_t x,y; uint32_t width,height; } ASCDamage;
typedef struct {
    uint64_t session,serial,surface_id,buffer_id;
    uint32_t generation,buffer_generation,logical_width,logical_height;
    uint32_t pixel_width,pixel_height,scale_120,transform,damage_count,flags;
    ASCDamage damage[ASC_MAX_RECTS];
} ASCCommit;
typedef struct { uint64_t session,last; } ASCChannel;

/* Failure leaves output and channel unchanged. Only damage[0..damage_count)
 * is meaningful. Encoding and decoding support overlapping src and dst.
 * written must not overlap the output bytes. */
uint32_t asc_abi(void);
int32_t asc_validate(const ASCCommit *commit);
int32_t asc_encode(const ASCCommit *commit, uint8_t *dst, uint32_t capacity, uint32_t *written);
int32_t asc_decode(const uint8_t *src, uint32_t bytes, ASCCommit *out);
/* Call check before authorizing a commit. Only advance on successful admission,
 * never after backpressure or a failed resource lookup. Initialize as {session,0}. */
int32_t asc_check(const ASCChannel *, const ASCCommit *);
int32_t asc_accept(ASCChannel *, const ASCCommit *);

#ifdef __cplusplus
}
#endif
#endif
