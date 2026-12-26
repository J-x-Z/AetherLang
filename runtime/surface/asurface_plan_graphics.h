#ifndef AETHER_SURFACE_PLAN_GRAPHICS_H
#define AETHER_SURFACE_PLAN_GRAPHICS_H
/* Optional host glue. Include with the companion Graphics SDK. No Metal object
   is held in the independent surface plan or owned by this bridge. */
#include "asurface_plan.h"
#include "gfx_present.h"
#include <string.h>
#if AG_PRESENT_ABI != 1 || AG_GRAPHICS_ABI != 1
#error Unsupported Graphics ABI
#endif
#ifdef __cplusplus
extern "C" {
#endif

/* Initialize both types to zero before first use. One serial encoding owner. */
typedef struct {
    AGImage *image;
    AGImageDesc desc;
    ASurfacePlanKernel kernel;
    uint64_t compiles, draws;
} ASurfacePlanGraphics;
typedef struct {
    ASurfaceRef buffer, texture;
    uint64_t epoch;
    AGPresentView source;
    void *target;
} ASurfacePlanViews;
typedef struct {
    AGPresentTicket *tickets[ASURF_RECTS];
    uint64_t pixels;
    uint32_t count,format;
} ASurfacePlanSubmission;

static inline void asurf_plan_graphics_drop(ASurfacePlanGraphics *g) {
    if (!g) return;
    if (g->image) ag_image_drop(g->image);
    memset(g,0,sizeof(*g));
}
static inline void asurf_plan_submission_drop(ASurfacePlanSubmission *sub) {
    if (!sub) return;
    for (uint32_t i=0;i<sub->count;i++) ag_present_release(sub->tickets[i]);
    memset(sub,0,sizeof(*sub));
}
static inline void asurf_plan_clip(AGImageDesc *d, const ASurfaceRect *r) {
    d->x=(uint32_t)r->x;d->y=(uint32_t)r->y;d->width=r->width;d->height=r->height;
}
/* Creates a single fused AGImage lazily. Dynamic changes to clips need no new
   AGImage. The returned descriptor covers the full destination. */
static inline int32_t asurf_plan_materialize(ASurfacePlanGraphics *g,
        const ASurfacePlan *plan, const ASurfacePlanStep *step) {
    if (!g || asurf_plan_check(plan,step)) return AG_INVALID;
    if (step->action!=ASPLAN_DRAW) return AG_PRESENT_IDLE;
    const ASurfacePlanKernel *k=&step->kernel;
    if (g->image && !memcmp(k,&g->kernel,sizeof(*k))) return 0;
    if (ag_graphics_abi()!=AG_GRAPHICS_ABI) return AG_UNAVAILABLE;
    AGImageDesc d;
    int32_t rc=ag_image_init(&d,k->sw,k->sh,k->dw,k->dh);
    if (rc) return rc;
    d.src_stride=k->stride;
    if (k->mode==ASPLAN_AFFINE) {
        d.ops=AG_AFFINE;
        d.xx=k->xx;d.xy=k->xy;d.tx=k->tx;
        d.yx=k->yx;d.yy=k->yy;d.ty=k->ty;
    }
    if (k->source_format==ASPLAN_BGRA8) d.ops|=AG_READ_BGRA;
    if (k->target_format==ASPLAN_BGRA8) d.ops|=AG_STORE_BGRA;
    if (k->alpha_mode==ASURF_ALPHA_OPAQUE) d.ops|=AG_OPAQUE_INPUT;
    if (k->alpha_mode==ASURF_ALPHA_STRAIGHT) d.ops|=AG_PREMULTIPLY;
    AGImage *next=NULL;
    rc=ag_image_compile(&d,AG_FUSED,0,&next);
    if (rc) return rc;
    if (ag_image_steps(next)!=1 || ag_image_bytes(next)) {
        ag_image_drop(next);return AG_UNAVAILABLE;
    }
    if (g->image) ag_image_drop(g->image);
    g->image=next;g->kernel=*k;g->desc=d;++g->compiles;
    return 0;
}
static inline int32_t asurf_plan_views(const ASurfacePlanStep *s,const ASurfacePlanViews *v) {
    return v && v->target && v->source.buffer && s->buffer.id==v->buffer.id &&
        s->buffer.generation==v->buffer.generation &&
        s->target.texture.id==v->texture.id && s->target.texture.generation==v->texture.generation &&
        s->target.epoch==v->epoch ? 0 : AG_INVALID;
}
/* Optional synchronous specialization for the first clip. Subsequent draws
   with other widths may use the guarded generic shader. */
static inline int32_t asurf_plan_warm(ASurfacePlanGraphics *g,const ASurfacePlan *plan,
        const ASurfacePlanStep *step,AGPresent *pass,const ASurfacePlanViews *v) {
    int32_t rc=asurf_plan_materialize(g,plan,step);
    if (rc) return rc;
    if (!pass || ag_present_abi()!=AG_PRESENT_ABI || asurf_plan_views(step,v)) return AG_INVALID;
    AGImageDesc d=g->desc;
    asurf_plan_clip(&d,&step->clips[0]);
    return ag_present_warm(pass,g->image,&d,v->target);
}
/* Encodes zero to eight scissors into ONE borrowed command. Only pass
   AG_PRESENT_BETWEEN_ENCODERS if true. On any negative result abandon the
   unsubmitted command and drop all its submissions, including this one. */
static inline int32_t asurf_plan_encode(ASurfacePlanGraphics *g,const ASurfacePlan *plan,
        const ASurfacePlanStep *step,AGPresent *pass,void *command,const ASurfacePlanViews *v,
        uint32_t flags,ASurfacePlanSubmission *sub) {
    if (!sub || sub->count || !g || asurf_plan_check(plan,step)) return AG_INVALID;
    if (step->action!=ASPLAN_DRAW) return AG_PRESENT_IDLE;
    if (!pass || !command || flags!=AG_PRESENT_BETWEEN_ENCODERS ||
        ag_present_abi()!=AG_PRESENT_ABI || asurf_plan_views(step,v)) return AG_INVALID;
    if (step->count>1) {
        AGPresentCaps caps;
        int32_t rc=ag_present_caps(pass,&caps);
        if (rc) return rc;
        if (step->count>caps.capacity) return AG_UNAVAILABLE;
        if (step->count>caps.capacity-caps.in_flight) return AG_FULL;
    }
    int32_t rc=asurf_plan_materialize(g,plan,step);
    if (rc) return rc;
    sub->format=step->kernel.target_format==ASPLAN_BGRA8?AG_PRESENT_BGRA8:AG_PRESENT_RGBA8;
    sub->pixels=step->pixels;
    AGImageDesc d=g->desc;
    AGPresentView none={NULL,0,0};
    for (uint32_t i=0;i<step->count;i++) {
        asurf_plan_clip(&d,&step->clips[i]);
        rc=ag_present_encode(pass,command,v->target,g->image,&d,v->source,none,flags,&sub->tickets[i]);
        if (rc) return rc==AG_PRESENT_IDLE?AG_INVALID:rc;
        ++sub->count;++g->draws;
    }
    return 0;
}
/* Check every ticket from a successful encode before accepting a result.
   A negative result after completion invalidates the entire target. */
static inline int32_t asurf_plan_poll(const ASurfacePlanSubmission *sub) {
    if (!sub) return AG_INVALID;
    if (!sub->count) return AG_PRESENT_IDLE;
    uint64_t pixels=0;
    int32_t error=0;
    for (uint32_t i=0;i<sub->count;i++) {
        AGPresentResult r;
        int32_t rc=ag_present_poll(sub->tickets[i],&r);
        if (rc==AG_PRESENT_PENDING) return rc;
        if (rc) {error=rc;continue;}
        if (r.format!=sub->format) error=AG_FORMAT;
        pixels+=r.pixels;
    }
    if (error) return error;
    return pixels==sub->pixels?0:AG_FAULT;
}
#ifdef __cplusplus
}
#endif
#endif
