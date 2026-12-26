/* Platform bridge for immutable plans. All pixel semantics and grouping
 * decisions come from the Aether compiler. One owner encodes an entire frame. */
#include "gfx_render.h"
#include <stdlib.h>
#include <string.h>
#ifdef AG_WITH_METAL
#include "gfx_metal.h"
#endif
#ifdef AG_WITH_VULKAN
#include "gfx_vulkan.h"
#endif

uint32_t ag_graphics_backends(void) {
    uint32_t bits=1u<<AG_CPU;
#ifdef AG_WITH_METAL
    bits|=1u<<AG_METAL;
#endif
#ifdef AG_WITH_VULKAN
    bits|=1u<<AG_VULKAN;
#endif
    return bits;
}
#define CACHE 16
typedef struct {
    uint32_t ops, span, replica, calls;
    uint64_t touched;
    int ready;
    void *pipeline;
} Variant;
struct AGRenderer {
    void *context, *source, *generic, *tile;
    uint64_t bytes;
    uint32_t backend, mode, hot;
    Variant entries[CACHE];
    AGRenderStats stats;
};

static void release(AGRenderer *r, void *p) {
    (void)r;
    if (!p) return;
#ifdef AG_WITH_METAL
    if (r->backend == AG_METAL) ag_metal_release(p);
#endif
#ifdef AG_WITH_VULKAN
    if (r->backend == AG_VULKAN) ag_vk_release(p);
#endif
}
void ag_renderer_drop(AGRenderer *r) {
    if (!r) return;
    for (unsigned i=0;i<CACHE;i++) release(r,r->entries[i].pipeline);
    release(r,r->generic);
    release(r,r->tile);
    free(r->source);
    free(r);
}
int32_t ag_renderer_stats(const AGRenderer *r, AGRenderStats *out) {
    if (!r || !out) return AG_INVALID;
    *out=r->stats;
    return 0;
}
static int prepare(AGRenderer *r,const uint32_t *values,int async,void **out) {
    uint32_t n=values ? 3 : 0;
    (void)n;
    *out=NULL;
    int status=AG_UNAVAILABLE;
#ifdef AG_WITH_METAL
    if (r->backend==AG_METAL) {
        ag_metal_pipeline *k=NULL;
        status=ag_metal_specialize(r->context,r->source,r->bytes,
                                   async ? AG_METAL_ASYNC : 0,values,n,&k);
        *out=k;
    }
#else
    (void)async;
#endif
#ifdef AG_WITH_VULKAN
    if (r->backend==AG_VULKAN) {
        ag_vk_pipeline *k=NULL;
        status=ag_vk_specialize(r->context,r->source,r->bytes,values,n,&k);
        *out=k;
    }
#endif
    r->stats.native_status=status;
    return status;
}
int32_t ag_renderer_new(uint32_t backend,void *context,const void *shader,uint64_t bytes,
                        uint32_t mode,uint32_t group,uint32_t hot,AGRenderer **out) {
    if (!out) return AG_INVALID;
    *out=NULL;
    if (!shader || !bytes || bytes>16777216 || !context || mode>AG_ADAPTIVE ||
        (mode==AG_ADAPTIVE && (!hot || hot>4096))) return AG_INVALID;
    switch (backend) {
#ifdef AG_WITH_METAL
        case AG_METAL:
            if (group && group!=32 && group!=64 && group!=128 && group!=256) return AG_INVALID;
            break;
#endif
#ifdef AG_WITH_VULKAN
        case AG_VULKAN:
            if (group && group!=64) return AG_INVALID;
            group=64;
            break;
#endif
        default: return AG_UNAVAILABLE;
    }
    AGRenderer *r=calloc(1,sizeof *r);
    if (!r) return AG_OOM;
    r->source=malloc(bytes);
    if (!r->source) {free(r);return AG_OOM;}
    memcpy(r->source,shader,bytes);
    r->bytes=bytes;
    r->context=context;
    r->backend=backend;
    r->mode=mode;
    r->hot=hot;
    if (prepare(r,NULL,0,&r->generic)) {ag_renderer_drop(r);return AG_NATIVE;}
#ifdef AG_WITH_METAL
    if (backend==AG_METAL) {
        ag_metal_pipeline_info info;
        if (ag_metal_pipeline_wait(r->generic,&info)) {ag_renderer_drop(r);return AG_NATIVE;}
        if (!group) {
            group=32;
            while ((group<info.execution_width || group<64) && group<256 && group*2<=info.max_group)
                group*=2;
        }
        if (group>info.max_group) {ag_renderer_drop(r);return AG_UNAVAILABLE;}
    }
#endif
    r->stats.group=group;
    *out=r;
    return 0;
}

int32_t ag_renderer_tile(AGRenderer *r,const void *shader,uint64_t bytes) {
    if (!r || (!bytes)!=(!shader) || bytes>16777216) return AG_INVALID;
    void *k=NULL;
    if (shader) {
        int rc=AG_UNAVAILABLE;
#ifdef AG_WITH_METAL
        if (r->backend==AG_METAL) {
            ag_metal_pipeline *m=NULL;
            rc=ag_metal_prepare(r->context,shader,bytes,AG_METAL_GROUP64,&m);
            k=m;
        }
#endif
#ifdef AG_WITH_VULKAN
        if (r->backend==AG_VULKAN) {
            ag_vk_pipeline *v=NULL;
            rc=ag_vk_prepare(r->context,shader,bytes,&v);
            k=v;
        }
#endif
        if (rc) {
            r->stats.native_status=rc;
            release(r,k);
            return AG_NATIVE;
        }
    }
    release(r,r->tile);
    r->tile=k;
    return 0;
}
static int tiled(const AGRenderer *r,const AGImageStep *s) {
    const uint32_t supported=AG_BOX3|AG_READ_BGRA|AG_PREMULTIPLY|AG_OVER;
    return r->tile && (s->p[0]&AG_BOX3) && !(s->p[0]&~supported);
}
// The context and immutable shader identify device, driver, precision,
// instruction stream and binding layout. Each entry further guards three
// specialized arguments. A pending entry never replaces a usable program.
static void *select_program(AGRenderer *r,const AGImageStep *s,int warm) {
    if (r->mode==AG_GENERIC) return r->generic;
    const uint32_t *p=s->p;
    const uint32_t replica=(p[0]&AG_SCALE) && 2*p[1]==p[4] && 2*p[2]==p[5] ? 2 : 0;
    const uint32_t constants[]={p[0],p[10],replica};
    Variant *v=NULL,*victim=NULL;
    r->stats.lookups++;
    for (unsigned i=0;i<CACHE;i++) {
        Variant *q=r->entries+i;
        if (q->touched && q->ops==constants[0] && q->span==constants[1] && q->replica==replica) {
            v=q;r->stats.hits++;break;
        }
        if ((!q->pipeline || q->ready) && (!victim || victim->touched>q->touched)) victim=q;
    }
    if (!v) {
#ifdef AG_WITH_METAL
        // A region can be hot and then disappear. Retire completed jobs on
        // misses even when the old region will never be encoded again.
        if (r->backend==AG_METAL && (!victim || victim->touched)) {
            for (unsigned i=0;i<CACHE;i++) {
                Variant *q=r->entries+i;
                if (!q->pipeline || q->ready) continue;
                int status=ag_metal_pipeline_poll(q->pipeline,NULL);
                if (status==AG_METAL_PENDING) continue;
                if (status) {
                    r->stats.native_status=status;
                    r->stats.compile_failures++;
                    release(r,q->pipeline);
                    q->pipeline=NULL;q->ready=-1;
                } else {
                    q->ready=1;r->stats.promoted++;
                }
                if (!victim || victim->touched>q->touched) victim=q;
            }
        }
#endif
        if (!victim) return r->generic;
        if (victim->touched) r->stats.evicted++;
        release(r,victim->pipeline);
        *victim=(Variant){.ops=constants[0],.span=constants[1],.replica=replica};
        v=victim;
    }
    v->touched=r->stats.lookups;
    if (v->ready>0) return v->pipeline;
    if (v->ready<0) return r->generic;
    if (!v->pipeline) {
        int async=!warm && r->mode==AG_ADAPTIVE;
        if (async && (r->backend!=AG_METAL || ++v->calls<r->hot)) return r->generic;
        int status=prepare(r,constants,async,&v->pipeline);
#ifdef AG_WITH_METAL
        // A full compilation queue is transient, not a broken variant.
        if (r->backend==AG_METAL && status==AG_METAL_BUSY) {
            r->stats.pending++;
            return r->generic;
        }
#endif
        if (status) goto failed;
        if (!async) {
            v->ready=1;r->stats.promoted++;
            return v->pipeline;
        }
        r->stats.background++;
    }
#ifdef AG_WITH_METAL
    if (r->backend==AG_METAL) {
        int status=warm ? ag_metal_pipeline_wait(v->pipeline,NULL) : ag_metal_pipeline_poll(v->pipeline,NULL);
        if (status==AG_METAL_PENDING) {r->stats.pending++;return r->generic;}
        if (status) {r->stats.native_status=status;goto failed;}
        v->ready=1;r->stats.promoted++;
        return v->pipeline;
    }
#endif
failed:
    r->stats.compile_failures++;
    release(r,v->pipeline);
    v->pipeline=NULL;v->ready=-1;
    return r->generic;
}

int32_t ag_renderer_warm(AGRenderer *r,const AGImage *im,const AGImageDesc *d) {
    if (!r || !im) return AG_INVALID;
    for (uint32_t i=0;i<ag_image_steps(im);i++) {
        AGImageStep s;
        int rc=ag_image_step(im,d,i,&s);
        if (rc) return rc;
        if (!s.lanes) break;
        if (tiled(r,&s)) continue;
        if (select_program(r,&s,1)==r->generic && r->mode!=AG_GENERIC) return AG_NATIVE;
    }
    return 0;
}
static uint64_t length(AGRenderer *r,void *b) {
    (void)r;(void)b;
#ifdef AG_WITH_METAL
    if (r->backend==AG_METAL) return ag_metal_length(b);
#endif
#ifdef AG_WITH_VULKAN
    if (r->backend==AG_VULKAN) return ag_vk_length(b);
#endif
    return 0;
}
static int bounds(AGRenderer *r,const AGView *v,uint64_t need[4]) {
    for (unsigned i=0;i<4;i++) {
        if (!need[i]) continue;
        uint64_t begin=v[i].offset,end=begin+need[i];
        if (!v[i].buffer || ag_view_range(length(r,v[i].buffer),v[i].offset,v[i].count,need[i]))
            return AG_BOUNDS;
        if (i>=2) for (unsigned j=0;j<i;j++) {
            if (need[j] && v[i].buffer==v[j].buffer && begin<v[j].offset+need[j] && v[j].offset<end)
                return AG_ALIAS;
        }
    }
    return 0;
}
static AGView slice(const AGView *v,unsigned external,uint64_t offset,uint32_t n) {
    AGView a=v[offset==AG_NO_OFFSET ? external : 3];
    if (offset!=AG_NO_OFFSET) a.offset+=(uint32_t)(offset/4);
    a.count=n;
    return a;
}
static int dispatch(AGRenderer *r,void *frame,void *k,AGImageStep *s,AGView src,AGView base,AGView dst) {
#if !defined(AG_WITH_METAL) && !defined(AG_WITH_VULKAN)
    (void)r;(void)frame;(void)k;(void)s;(void)src;(void)base;(void)dst;
#endif
#ifdef AG_WITH_METAL
#define M(x) (ag_metal_view){x.buffer,x.offset,x.count}
    if (r->backend==AG_METAL)
        return ag_metal_dispatch(frame,k,s->p,M(src),M(base),M(dst),s->lanes,
                                 k==r->tile ? 64 : r->stats.group);
#undef M
#endif
#ifdef AG_WITH_VULKAN
#define V(x) (ag_vk_view){x.buffer,x.offset,x.count}
    if (r->backend==AG_VULKAN)
        return ag_vk_dispatch(frame,k,s->p,V(src),V(base),V(dst),s->lanes);
#undef V
#endif
    return AG_UNAVAILABLE;
}
int32_t ag_renderer_encode(AGRenderer *r,void *frame,const AGImage *image,
                           const AGImageDesc *d,const AGView v[4]) {
    if (!r || !frame || !image || !v) return AG_INVALID;
    uint32_t count=ag_image_steps(image);
    if (!count || count>8) return AG_INVALID;
    AGImageStep steps[8];
    uint64_t scratch=ag_image_bytes(image);
    uint64_t need[]={0,0,0,scratch/4};
    for (uint32_t i=0;i<count;i++) {
        int rc=ag_image_step(image,d,i,steps+i);
        if (rc) {r->stats.guard_rejections++;return rc;}
        if (!steps[i].lanes) {r->stats.idle++;return 0;}
        if (steps[i].base_words) need[1]=steps[i].base_words;
    }
    need[0]=steps[0].source_words;need[2]=steps[count-1].target_words;
    int rc=bounds(r,v,need);
    if (rc) return rc;
    if (scratch>r->stats.scratch_peak) r->stats.scratch_peak=scratch;
    for (uint32_t i=0;i<count;i++) {
        AGImageStep *s=steps+i;
        AGView src=slice(v,0,s->source_offset,s->source_words);
        AGView base=s->base_words ? slice(v,1,AG_NO_OFFSET,s->base_words) : src;
        AGView dst=slice(v,2,s->target_offset,s->target_words);
        void *k;
        uint32_t pixels=s->lanes;
        if (tiled(r,s)) {
            k=r->tile;
            s->p[19]=(s->p[10]+5)/6;
            s->p[20]=(s->p[11]+5)/6;
            s->lanes=s->p[19]*s->p[20]*64;
        } else k=select_program(r,s,0);
        int status=dispatch(r,frame,k,s,src,base,dst);
        if (status) {r->stats.native_status=status;return AG_NATIVE;}
        if (k==r->tile) {
            r->stats.tiled++;
            r->stats.threadgroup_loads+=s->lanes;
            r->stats.logical_io_bytes+=(uint64_t)s->lanes*4;
            r->stats.logical_io_bytes+=(uint64_t)pixels*4*(1+(s->base_words!=0));
        } else {
            if (k==r->generic) r->stats.generic++; else r->stats.specialized++;
            r->stats.logical_io_bytes+=(uint64_t)pixels*4*(2+(s->base_words!=0)+((s->p[0]&AG_BOX3)?8:0));
        }
        s->lanes=pixels;
        r->stats.dispatches++;
        r->stats.parameter_bytes+=sizeof s->p;
    }
    r->stats.plans++;
    r->stats.input_pixels+=(uint64_t)steps[0].p[1]*steps[0].p[2];
    r->stats.output_pixels+=steps[0].lanes;
    return 0;
}
