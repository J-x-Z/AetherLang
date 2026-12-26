#ifndef AETHER_SURFACE_PLAN_H
#define AETHER_SURFACE_PLAN_H
#include "asurface.h"
#if ASURF_ABI != 1 || ASURF_RECTS != 8
#error Unsupported Surface ABI
#endif
#ifdef __cplusplus
extern "C" {
#endif

#define ASURF_PLAN_ABI 1u
typedef struct ASurfacePlan ASurfacePlan;
enum { ASPLAN_FALLBACK=-20, ASPLAN_NOMEM=-21 };
enum { ASPLAN_RGBA8=1, ASPLAN_BGRA8=2 };
enum { ASPLAN_MAP=1, ASPLAN_NEAREST=2, ASPLAN_AFFINE=3 };
enum { ASPLAN_DRAW=1, ASPLAN_KEEP=2, ASPLAN_HIDE=3, ASPLAN_CONTROL=4 };
enum { ASPLAN_FULL=1, ASPLAN_REUSED=2, ASPLAN_JOINED=4, ASPLAN_ATTACHED=8 };

typedef struct {
    uint32_t logical_width, logical_height, physical_width, physical_height;
    uint32_t buffer_scale, fractional_scale, transform, pixel_format, color_space, alpha_mode;
} ASurfacePlanLayout;
typedef struct {
    ASurfaceRef surface;
    ASurfacePlanLayout layout;
    uint32_t stride, width, height, source_format, target_format, target_color_space;
} ASurfacePlanConfig;
typedef struct {
    ASurfaceRef texture;
    uint64_t epoch, base_ticket; /* zero base means no preserved contents */
} ASurfacePlanTarget;
typedef struct {
    uint32_t sw,sh,stride,dw,dh,source_format,target_format,alpha_mode,mode;
    int32_t xx,xy,tx,yx,yy,ty; /* exact destination -> source Q16.16 */
    uint32_t reserved;
} ASurfacePlanKernel;
typedef struct {
    ASurfaceRef surface,buffer;
    ASurfacePlanTarget target;
    uint64_t ticket,transaction,serial,pixels;
    uint32_t action,flags,callback_count,count;
    ASurfacePlanKernel kernel;
    ASurfaceRect clips[ASURF_RECTS];
} ASurfacePlanStep;
typedef struct {
    ASurfaceRef surface,buffer;
    uint64_t ticket,transaction;
    uint32_t phase,flags,ready,complete,callback_count,extension_kind;
    ASurfacePlanLayout layout;
    ASurfaceRegion damage;
} ASurfacePlanInput;
typedef struct {
    ASurfacePlan *plan;
    ASurfacePlanTarget target;
    ASurfacePlanStep step;
} ASurfacePlanMember;

uint32_t asurf_plan_abi(void);
int32_t asurf_plan_new(const ASurfacePlanConfig *config, ASurfacePlan **out);
int32_t asurf_plan_drop(ASurfacePlan *plan);
/* Aether-only core. Each instance serializes one surface generation. */
int32_t asurf_plan_stage(ASurfacePlan *plan, const ASurfacePlanInput *input,
                         const ASurfacePlanTarget *target, ASurfacePlanStep *out);
int32_t asurf_plan_check(const ASurfacePlan *plan, const ASurfacePlanStep *step);
/* Before any writes use unstage. Once any work might have touched the
   destination use abort, which forces rematerialization on the next attach. */
int32_t asurf_plan_unstage(ASurfacePlan *plan, const ASurfacePlanStep *step);
int32_t asurf_plan_abort(ASurfacePlan *plan, const ASurfacePlanStep *step);
int32_t asurf_plan_ack(ASurfacePlan *plan, const ASurfacePlanStep *step,
                       const ASurfacePlanInput *completed);

/* These bridges need no duplicate Aether exports. State-owned flags and callbacks
   always come from the real runtime, never from a GPU ticket. */
static inline ASurfacePlanLayout asurf_plan_layout(const ASurfaceState *s) {
    ASurfacePlanLayout l={s->logical_width,s->logical_height,s->physical_width,s->physical_height,
        s->buffer_scale,s->fractional_scale,s->transform,s->pixel_format,s->color_space,s->alpha_mode};
    return l;
}
static inline ASurfacePlanInput asurf_plan_input(const ASurfaceFrame *f) {
    ASurfacePlanInput in={f->surface,f->buffer,f->ticket,f->transaction,f->phase,f->flags,
        f->ready,f->complete,f->callback_count,f->state.extension_kind,asurf_plan_layout(&f->state),f->damage};
    return in;
}
static inline int32_t asurf_plan_prepare(ASurfacePlan *plan, const ASurfaceFrame *f,
                                         const ASurfacePlanTarget *target, ASurfacePlanStep *out) {
    if (!f) return ASURF_INVALID;
    ASurfacePlanInput in=asurf_plan_input(f);
    return asurf_plan_stage(plan,&in,target,out);
}
/* Members must be in asurf_batch order. No member is dispatched on preflight
   failure. Rollback preserves prior pixels and epochs because encoding has
   not yet started. */
static inline int32_t asurf_plan_batch(ASurfaceRuntime *runtime, uint64_t transaction,
        ASurfacePlanMember *members, uint64_t *tickets, uint32_t capacity, uint32_t *count) {
    if (!members || !capacity || !tickets || !count) return ASURF_INVALID;
    int32_t rc=asurf_batch(runtime,transaction,tickets,capacity,count);
    if (rc) return rc;
    for (uint32_t i=0;i<*count;i++) {
        ASurfaceFrame f;
        rc=asurf_frame(runtime,tickets[i],&f);
        if (!rc) rc=asurf_plan_prepare(members[i].plan,&f,&members[i].target,&members[i].step);
        if (rc) {
            while (i) {
                --i;
                asurf_plan_unstage(members[i].plan,&members[i].step);
            }
            return rc;
        }
    }
    return ASURF_OK;
}
/* Call after asurf_present/asurf_discard and asurf_complete, before release.
   This only updates reuse state. The host still drains callbacks and releases. */
static inline int32_t asurf_plan_finish(ASurfaceRuntime *runtime, ASurfacePlan *plan,
                                       const ASurfacePlanStep *step) {
    if (!step) return ASURF_INVALID;
    ASurfaceFrame f;
    int32_t rc=asurf_frame(runtime,step->ticket,&f);
    if (rc) return rc;
    ASurfacePlanInput in=asurf_plan_input(&f);
    return asurf_plan_ack(plan,step,&in);
}

#ifdef __cplusplus
}
#endif
#endif
