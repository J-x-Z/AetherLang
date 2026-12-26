#ifndef AETHER_SYSTEMS_DX_H
#define AETHER_SYSTEMS_DX_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* D3D12-style compute command subset. This is a portable host description,
 * not a D3D object or bytecode ABI. Bind IDs index stable host-owned arrays.
 * All buffers are whole, non-aliasing uint views. b0 has 32 words. */
#define ADX_NONE UINT32_MAX
enum { ADX_OK=0, ADX_FALLBACK=1, ADX_INVALID=-1, ADX_BOUNDS=-2, ADX_STATE=-3,
       ADX_HAZARD=-4, ADX_MEMORY=-5, ADX_SPACE=-6 };
enum { ADX_COMMON=0, ADX_UAV=8, ADX_SRV=64 };
enum {
    ADX_PSO=1,        /* a=generic, b=1 or 2 SRVs, c=variant or ADX_NONE, d=word, e=value */
    ADX_CBV=2,        /* a=parameter block for b0 */
    ADX_READ=3,       /* a=register 0..1, b=view */
    ADX_WRITE=4,      /* a=register 0, b=view */
    ADX_TRANSITION=5, /* a=view, b=before, c=after */
    ADX_FENCE=6,      /* UAV barrier, a=view or ADX_NONE for all UAVs */
    ADX_DISPATCH=7,   /* a=ceil(b0[0]/64), b=1, c=1 */
    ADX_EXECUTE=8,    /* a=queue 0, b=1 only for locally mergeable boundaries */
    ADX_NATIVE=9      /* explicitly keep the original command list */
};
typedef struct { uint32_t words, state, pending_uav; } ADXResource;
typedef struct { uint32_t op, a, b, c, d, e; } ADXOp;
/* Same wire fields as AGCmd. Copy to AGCmd before ag_cmd_compile. */
typedef struct { uint32_t op, flags, a, b, c, d, e, f; } ADXPacket;
typedef struct {
    uint32_t at, packets, dispatches, binds, elided, barriers, variants, submits;
} ADXReport;
uint32_t adx_abi(void);
/* Lower one transaction. All unused fields must be zero. On success, resources
 * contain the projected final states. Use a private copy until GPU success.
 * Query the required packet count with NULL,0. Failures and queries leave
 * resources and packet storage untouched. report.at indexes the failing op.
 * Never replay the input automatically if submission has already started. */
int32_t adx_lower(ADXResource *resources, uint32_t resource_count,
                  const uint32_t (*blocks)[32], uint32_t block_count,
                  uint32_t pipeline_count, const ADXOp *ops, uint32_t count,
                  ADXPacket *out, uint32_t capacity, ADXReport *report);

/* Isolate the first complete list, returning its input length in span.
 * A fallback leaves state and output unchanged. Dispatch that span through
 * the original backend, wait, and refresh resource states before continuing.
 * A successful list ends with an observable submission boundary. */
int32_t adx_next(ADXResource *resources, uint32_t resource_count,
                 const uint32_t (*blocks)[32], uint32_t block_count,
                 uint32_t pipeline_count, const ADXOp *ops, uint32_t count,
                 ADXPacket *out, uint32_t capacity, ADXReport *report, uint32_t *span);

#ifdef __cplusplus
}
#endif
#endif
