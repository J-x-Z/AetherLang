#ifndef AETHER_COMPOSITE_RUN_H
#define AETHER_COMPOSITE_RUN_H
#include "ac_plan.h"
#include "ac_host.h"
#include "ac_device.h"
#ifdef __cplusplus
extern "C" {
#endif

/* AC1, 64-bit hosts. Step numbers are dense after fusion. Use ACP_X or
 * ACP_Y for an external input. The final step writes the only output. */
typedef struct {
    uint32_t x,y,domain,features;
    int32_t kernel;
    uint32_t flags;  /* ACP_AVAILABLE | ACP_VERIFIED. */
    ACKernel cpu;   /* NULL iff domain is a device. */
} ACXStep;
typedef struct {
    uint64_t scratch_bytes, uploaded, downloaded, runs;
    uint32_t hosts, metal, vulkan, commands, calls, dispatches;
    int32_t error;
    uint32_t failed_command;
} ACXStats;
enum { ACX_INVALID=-101, ACX_FEATURE=-102, ACX_BUDGET=-103, ACX_MEMORY=-104,
       ACX_LIMIT=-105, ACX_ALIAS=-106, ACX_VERIFY=-107, ACX_DOMAIN=-108 };
typedef struct ACXSession ACXSession;
uint32_t acx_abi(void);
/* Steps are copied. Kernels and device sessions remain borrowed until close.
 * kind = ACD_F32 or ACD_U32. Budget covers all resident scratch buffers.
 * A session and its device queues have a single owner. Serialize all calls. */
ACXSession *acx_prepare(const ACXStep *, uint32_t count, uint32_t kind,
                        uint64_t n, uint64_t budget, void *metal, void *vulkan, int32_t *error);
/* Buffers are n*4 bytes, align 1. Output may exactly alias one or both inputs,
 * but partial overlap with an input is rejected. n=0 always skips work on a
 * valid session. A device error is sticky; rebuild or use the CPU fallback. */
int32_t acx_run(ACXSession *, const void *x, const void *y, void *out, uint64_t n);
int32_t acx_stats(ACXSession *, ACXStats *);
void acx_close(ACXSession *);
#ifdef __cplusplus
}
#endif
#endif
