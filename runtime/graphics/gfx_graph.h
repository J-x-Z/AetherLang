#ifndef AETHER_GFX_GRAPH_H
#define AETHER_GFX_GRAPH_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* IDs start at 1. Plan positions start at 0. Mutations and refcounts
 * require host serialization. Each compile result owns a reference. */
typedef struct AGGraph AGGraph;
typedef struct AGPlan AGPlan;
enum { AG_R_BUFFER=1, AG_R_TEXTURE=2, AG_R_IMAGE=3, AG_R_SAMPLER=4 };
enum { AG_R_IMPORT=1, AG_R_EXPORT=2, AG_R_HISTORY=4, AG_R_DEDICATED=8 };
enum { AG_PASS_RENDER=1, AG_PASS_COMPUTE=2, AG_PASS_COPY=3, AG_PASS_CPU=4 };
enum { AG_P_ELEMENTWISE=1, AG_P_SIDE_EFFECT=2, AG_P_GEOMETRY=4 };
enum { AG_READ=1, AG_WRITE=2, AG_PARTIAL=4 };
enum { AG_THROUGHPUT=0, AG_FUSE=1, AG_NO_ALIAS=2, AG_MEMORY=4, AG_POWER=8, AG_LATENCY=16 };
enum { AG_RAW=1, AG_WAR=2, AG_WAW=4, AG_EXPLICIT=8, AG_QUEUE=16,
       AG_EFFECT=32, AG_SERIAL=64 };
enum { AG_BARRIER=1, AG_FENCE=2, AG_SEMAPHORE=3, AG_TIMELINE=4 };
enum { AG_INVALID=-1, AG_FULL=-2, AG_OOM=-3, AG_CYCLE=-4, AG_UNINITIALIZED=-5,
       AG_OVERFLOW=-6, AG_BUDGET=-7, AG_BOUNDS=-8, AG_DISABLED=-9 };
#define AG_NO_OFFSET UINT64_MAX
#define AG_UNUSED UINT32_MAX

/* Stable snapshots for encoders. A view inherits its root's layout.
 * start and limit are byte quantities. descriptor=AG_UNUSED means unbound. */
typedef struct AGGraphInfo {
    uint64_t start, bytes, limit, stride;
    uint32_t root, kind, flags, alignment, subresource, format, layout,
             precision, color, alpha, device, space, owner, eliminated;
} AGGraphInfo;
typedef struct AGGraphCommand {
    uint32_t kind, flags, pipeline, stages, command_buffer, surface, swapchain, bindings;
} AGGraphCommand;
typedef struct AGGraphBinding { uint32_t resource, mode, descriptor; } AGGraphBinding;

AGGraph *ag_graph_new(uint32_t max_resources, uint32_t max_passes, uint32_t max_accesses);
void ag_graph_drop(AGGraph *graph);
int32_t ag_graph_error(AGGraph *graph);
int32_t ag_graph_resource(AGGraph *, uint32_t kind, uint32_t flags, uint64_t bytes, uint32_t alignment);
int32_t ag_graph_view(AGGraph *, uint32_t resource, uint64_t offset, uint64_t bytes, uint32_t subresource);
int32_t ag_graph_layout(AGGraph *, uint32_t resource, uint32_t format, uint32_t layout,
                        uint64_t stride, uint32_t precision, uint32_t color, uint32_t alpha);
int32_t ag_graph_location(AGGraph *, uint32_t resource, uint32_t device, uint32_t space, uint32_t owner);
int32_t ag_graph_bound(AGGraph *, uint32_t resource, uint64_t max_bytes);
int32_t ag_graph_resize(AGGraph *, uint32_t resource, uint64_t bytes);
int32_t ag_graph_pass(AGGraph *, uint32_t kind, uint32_t queue, uint32_t flags, uint64_t tag);
int32_t ag_graph_pipeline(AGGraph *, uint32_t pass, uint32_t pipeline, uint32_t stages,
                          uint32_t command_buffer, uint32_t surface, uint32_t swapchain);
int32_t ag_graph_enable(AGGraph *, uint32_t pass, uint32_t enabled);
int32_t ag_graph_frame(AGGraph *, uint64_t frame);
int32_t ag_graph_tag(AGGraph *, uint32_t pass, uint64_t tag);
int32_t ag_graph_bind(AGGraph *, uint32_t pass, uint32_t resource, uint32_t mode, uint32_t descriptor);
int32_t ag_graph_use(AGGraph *, uint32_t pass, uint32_t resource, uint32_t mode);
int32_t ag_graph_edge(AGGraph *, uint32_t before, uint32_t after);
int32_t ag_graph_sync(AGGraph *, uint32_t before, uint32_t after, uint32_t kind, uint64_t value);
AGPlan *ag_graph_compile(AGGraph *, uint32_t options, uint64_t budget); /* 0 = unlimited */
uint64_t ag_graph_hits(AGGraph *);
void ag_plan_drop(AGPlan *);
uint64_t ag_plan_frame(AGPlan *);
int32_t ag_plan_info(AGPlan *, uint32_t resource, AGGraphInfo *);
int32_t ag_plan_command(AGPlan *, uint32_t index, AGGraphCommand *);
int32_t ag_plan_binding(AGPlan *, uint32_t index, uint32_t ordinal, AGGraphBinding *);
uint32_t ag_plan_count(AGPlan *);
uint32_t ag_plan_groups(AGPlan *);
uint32_t ag_plan_pass(AGPlan *, uint32_t index);
uint32_t ag_plan_group(AGPlan *, uint32_t index);
uint64_t ag_plan_tag(AGPlan *, uint32_t index);
uint32_t ag_plan_queue(AGPlan *, uint32_t index);
uint32_t ag_plan_wave(AGPlan *, uint32_t index);
uint32_t ag_plan_dependency(AGPlan *, uint32_t before, uint32_t after); /* pass IDs */
uint32_t ag_plan_wait(AGPlan *, uint32_t before, uint32_t after);
uint64_t ag_plan_signal(AGPlan *, uint32_t before, uint32_t after);
uint32_t ag_plan_history(AGPlan *, uint32_t resource);
uint32_t ag_plan_first(AGPlan *, uint32_t resource);
uint32_t ag_plan_last(AGPlan *, uint32_t resource);
uint64_t ag_plan_offset(AGPlan *, uint32_t resource);
uint64_t ag_plan_size(AGPlan *, uint32_t resource);
uint64_t ag_plan_bytes(AGPlan *);
uint64_t ag_plan_unaliased(AGPlan *);
uint32_t ag_plan_alignment(AGPlan *);
uint64_t ag_graph_dump(AGGraph *, char *buffer, uint64_t capacity);
uint64_t ag_plan_dump(AGPlan *, char *buffer, uint64_t capacity);

/* Synchronous, serial fallback. A nonzero result stops dispatch immediately.
 * A fused group must be executed together, without materializing its internals. */
typedef int32_t (*AGDispatch)(void *ctx, AGPlan *plan, uint32_t first, uint32_t count);
static inline int32_t ag_plan_execute(AGPlan *plan, AGDispatch dispatch, void *ctx) {
    if (!plan || !dispatch) return AG_INVALID;
    uint32_t count = ag_plan_count(plan);
    for (uint32_t i = 0; i < count;) {
        uint32_t group = ag_plan_group(plan, i), end = i + 1;
        while (end < count && ag_plan_group(plan, end) == group) ++end;
        int32_t status = dispatch(ctx, plan, i, end - i);
        if (status) return status;
        i = end;
    }
    return 0;
}
#ifdef __cplusplus
}
#endif
#endif
