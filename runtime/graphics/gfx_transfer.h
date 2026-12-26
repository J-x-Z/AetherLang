#ifndef AETHER_GFX_TRANSFER_H
#define AETHER_GFX_TRANSFER_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* Packed RGBA8/BGRA8, no color-space or alpha changes. All endpoints
   describe validated views, never a foreign pointer, FD or opaque handle.
   The caller holds both leases and serializes access through completion. */
enum { AG_X_CPU_PRIVATE=1, AG_X_GPU_PRIVATE, AG_X_SHARED, AG_X_HOST_GUEST, AG_X_EXTERNAL };
enum { AG_X_RGBA=1, AG_X_BGRA=2, AG_X_READ=1, AG_X_WRITE=2, AG_X_READ_WRITE=3 };
enum {
    AG_X_MAPPED=1, AG_X_GPU_BOUND=2, AG_X_IMPORTED=4, AG_X_EXPORTED=8,
    AG_X_COHERENT=16, AG_X_CACHE_READY=32, AG_X_EXPLICIT=64,
    AG_X_VERIFIED=128, AG_X_ACQUIRED=256
};
/* Capabilities of this operation. BORROW allows a read-only consumer to
   keep the same storage. FLUSH requires a real host post-write cache hook. */
enum { AG_X_BORROW=1, AG_X_CAN_GPU_COPY=2, AG_X_CAN_GPU_FORMAT=4,
       AG_X_CAN_CPU=8, AG_X_CAN_FLUSH=16 };
enum { AG_X_FLUSH_DST=1, AG_X_RELEASE_SRC=2, AG_X_RELEASE_DST=4 };
enum { AG_X_IDLE=0, AG_X_REUSE, AG_X_IMPORT, AG_X_MAP, AG_X_GPU_COPY,
       AG_X_GPU_FORMAT, AG_X_CPU_STAGE, AG_X_CPU_FORMAT };
enum { AG_X_OK=0, AG_X_INVALID=-1, AG_X_BOUNDS=-2, AG_X_STALE=-3,
       AG_X_DENIED=-4, AG_X_WAIT=-5, AG_X_ALIAS=-6, AG_X_UNAVAILABLE=-7,
       AG_X_OVERFLOW=-8 };

/* object identifies physical storage across aliases, generation its current
   lease. bytes covers the entire referenced allocation. offset and alignment
   are bytes, stride is u32 pixels. mapped points to byte zero, if CPU visible.
   owner is the producer domain, acquired_by the confirmed receiving domain.
   required/completed are a single ordered fence timeline per endpoint. */
typedef struct {
    uint64_t object, generation, bytes, offset, valid_through, required, completed;
    uint32_t kind, format, stride, alignment, access, state, owner, acquired_by, device;
    uint32_t *mapped;
} AGTransferEndpoint;
typedef struct {
    uint64_t frame, src_generation, dst_generation;
    uint32_t owner, device, gpu_alignment, caps;
    uint32_t width, height, x, y, w, h;
} AGTransferRequest;
typedef struct {
    uint64_t full_bytes, copied_bytes, avoided_bytes;
    uint32_t path, obligations, copies, spans;
    uint32_t src_word, src_words, dst_word, dst_words, pixels;
    uint32_t params[32]; /* gfx_image input, base may equal input */
} AGTransferPlan;
typedef struct {
    uint64_t completed[8], copies[8], bytes[8], avoided[8], failed;
} AGTransferStats;

/* Errors leave output and destination unchanged. A GPU plan needs the host
   to bind the corresponding validated buffers and actually dispatch.
   CPU re-plans before writing. For an unsubmitted CPU fallback clear GPU caps.
   Account once per chosen operation after completion and required cache work. */
int32_t ag_transfer_plan(const AGTransferEndpoint *source, const AGTransferEndpoint *target,
                         const AGTransferRequest *request, AGTransferPlan *out);
int32_t ag_transfer_cpu(const AGTransferEndpoint *source, const AGTransferEndpoint *target,
                        const AGTransferRequest *request, AGTransferPlan *out);
int32_t ag_transfer_account(AGTransferStats *stats, const AGTransferPlan *plan, int32_t status);

#ifdef __cplusplus
}
#endif
#endif
