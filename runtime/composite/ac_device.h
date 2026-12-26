#ifndef AETHER_COMPOSITE_DEVICE_H
#define AETHER_COMPOSITE_DEVICE_H

#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* ABI 1. One queue, at most one submitted kernel, 64-bit host.
 * Provider and ADK1 images must come from trusted sources. All host
 * pointers are borrowed only for the duration of the call. */
enum { ACD_METAL=1, ACD_VULKAN=2 };
enum { ACD_F32=1, ACD_U32=2 };
enum { ACD_MAX_BUFFERS=16, ACD_MAX_KERNELS=5, ACD_MAX_COUNT=4194240 };
enum { ACD_OK=0, ACD_ARGUMENT=-1, ACD_DTYPE=-2, ACD_SHAPE=-3,
       ACD_OVERFLOW=-4, ACD_BOUNDS=-5, ACD_BUDGET=-6, ACD_ALLOCATION=-7,
       ACD_CLOSED=-8, ACD_BUSY=-9, ACD_DEVICE=-10, ACD_EXECUTION=-11,
       ACD_ALIAS=-12, ACD_IMAGE=-30, ACD_STALE=-31, ACD_PLACEMENT=-32,
       ACD_UNINITIALIZED=-33 };

typedef struct {
    uint64_t device_id, used_bytes, peak_bytes, uploaded_bytes, downloaded_bytes;
    uint64_t passes, waits, transfer_submits, transfer_bytes;
    uint32_t buffers, kernels, pending;
    int32_t failure; /* First terminal error, or 0. */
} ACDStats;

uint32_t acd_abi(void);
/* On success kernel 0 owns the initial ADK. On failure return NULL and
 * write a negative status to err if provided. Budget is in bytes. */
void *acd_open(int32_t backend, const char *provider, uint64_t budget,
               const void *adk, uint64_t len, int32_t *err);
/* Nonnegative kernel index or buffer handle on success. Numbers are
 * opaque, local to the owning session and never recycled in it. */
int32_t acd_load(void *, const void *adk, uint64_t len);
int32_t acd_unload(void *, int32_t kernel); /* Only additional kernels. */
int32_t acd_alloc(void *, uint32_t type, uint32_t count);
int32_t acd_free(void *, int32_t slot);
/* Count is in elements. Copies start at offset zero. */
int32_t acd_upload(void *, int32_t slot, const void *src, uint32_t count);
int32_t acd_read(void *, int32_t slot, void *dst, uint32_t count);
/* Distinct x,y,out, exact lengths n. Inputs must be fully initialized.
 * One wait per successful submit, including submissions with a fault.
 * Upload, read, allocation, release and another submit are busy until wait. */
int32_t acd_submit(void *, int32_t kernel, int32_t x, int32_t y, int32_t out, uint32_t n);
int32_t acd_wait(void *);
int32_t acd_stats(void *, ACDStats *out);
/* Join all callers before close. Pending work is drained, errors discarded. */
void acd_close(void *);

#ifdef __cplusplus
}
#endif
#endif
