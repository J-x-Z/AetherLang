#ifndef AETHER_COMPOSITE_BUNDLE_H
#define AETHER_COMPOSITE_BUNDLE_H
#include "ac_run.h"
#ifdef __cplusplus
extern "C" {
#endif

/* Generated tables in a trusted, statically linked object. No dynamic module
 * lookup, profile parsing, compiler or online model on the invocation path. */
typedef struct { const void *bytes; uint64_t size; } ACBImage;
typedef struct {
    uint64_t n;
    const ACXStep *steps;
    uint32_t count, metal_count, vulkan_count, reserved;
    const ACBImage *metal, *vulkan;
} ACBVariant;
typedef struct {
    uint32_t abi,kind,count,reserved;
    uint64_t host;
    const ACBVariant *variants;
    const ACBVariant *portable;
} ACBModel;
enum { ACB_PORTABLE=1, ACB_REQUIRE_MATCH=2, ACB_CPU_ONLY=4 };
enum { ACB_SHAPE=-201, ACB_HOST=-202, ACB_DISABLED=-203, ACB_POLICY=-204 };
typedef struct {
    uint64_t budget; /* upper bound on combined resident scratch buffers */
    uint32_t flags,reserved;
    const char *metal_provider,*vulkan_provider;
} ACBOptions;
typedef struct ACBSession ACBSession;
uint64_t acb_host(void);
ACBSession *acb_open(const ACBModel *, uint64_t n, const ACBOptions *, int32_t *error);
/* Positive = 1-based table index. Zero = portable plan, reason is the
 * rejection code or 0 for an explicit portable request. */
int32_t acb_selection(ACBSession *, int32_t *reason);
int32_t acb_run(ACBSession *, const void *x, const void *y, void *out, uint64_t n);
int32_t acb_repeat(ACBSession *, const void *x, const void *y, void *out, uint64_t n, uint32_t reps);
int32_t acb_stats(ACBSession *, ACXStats *);
void acb_close(ACBSession *);

#ifdef __cplusplus
}
#endif
#endif
