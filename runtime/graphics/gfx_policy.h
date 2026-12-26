#ifndef AETHER_GFX_POLICY_H
#define AETHER_GFX_POLICY_H
#include "gfx_render.h"
#ifdef __cplusplus
extern "C" {
#endif

/* Serial owner. Measure only candidates that passed equivalence checks.
   One profile describes a single guarded workload and up to 24 recipes. */
typedef struct AGTuner AGTuner;
typedef struct { const uint8_t *data; uint64_t bytes; } AGKeyPart;
/* Seven nonempty length-delimited parts, in order: checked IR, compiler
   and flags, device, capabilities, backend and driver, precision, layout.
   Include shape, ROI class, resource residency and semantics in the key. */
int32_t ag_tune_key(const AGKeyPart parts[7], uint8_t key[32]);
enum { AG_PATH_NORMAL=0, AG_PATH_SPECIAL=1, AG_PATH_TILE=2, AG_PATH_REFERENCE=3 };
typedef struct {
    uint32_t id, backend, fusion, group, path, vector, layout, buffers, batch, depth;
    uint64_t bytes, traffic;  /* working set and logical bytes per frame */
} AGRecipe;
enum { AG_GOAL_LATENCY=0, AG_GOAL_THROUGHPUT, AG_GOAL_MEMORY,
       AG_GOAL_TRAFFIC, AG_GOAL_ENERGY, AG_GOAL_STABILITY, AG_GOAL_MEDIAN };
typedef struct {
    uint32_t goal, devices, max_depth, min_samples; /* bit (1u << backend) */
    uint64_t max_bytes, deadline_ns; /* zero disables a constraint */
} AGRequest;
typedef struct {
    AGRecipe recipe;
    uint32_t samples, eligible;
    uint64_t p50, p95, p99, mean_interval, mean_uj, score;
} AGChoice;
AGTuner *ag_tune_new(const uint8_t key[32]);
void ag_tune_drop(AGTuner *);
int32_t ag_tune_add(AGTuner *, const AGRecipe *);
/* O(1) bounded write after lookup. 128 recent completed frames per recipe.
   Pass the inter-completion interval, or the latency when running serially.
   Zero energy means not measured. Reject quarantines a faulty candidate. */
int32_t ag_tune_record(AGTuner *, uint32_t id, uint64_t latency_ns, uint64_t interval_ns, uint64_t energy_uj);
int32_t ag_tune_reject(AGTuner *, uint32_t id);
int32_t ag_tune_choose(AGTuner *, const AGRequest *, AGChoice *);
/* AGT1 contains measurements only. Register the exact same trusted recipes
   first. Restore is transactional and never resurrects a rejected candidate.
   Pass NULL,0 to query size. No automatic disk IO or code loading. */
uint64_t ag_tune_save(AGTuner *, uint8_t *data, uint64_t capacity);
int32_t ag_tune_load(AGTuner *, const uint8_t *data, uint64_t bytes);

/* Optional cold-start model. Supply only usable, resident or transferable
   candidates. Rates come from the caller's calibration, never a device name.
   One operation-pixel is one simple scalar pixel stage. A live-stage limit
   of zero disables the spill penalty. Set group=0 for CPU. */
typedef struct {
    uint32_t backend, group, max_group, simd, shared_bytes, live_stages;
    uint32_t bytes_per_us, op_pixels_per_us, dispatch_ns, sync_ns;
    uint64_t staging_bytes;
} AGHardware;
typedef struct {
    uint32_t candidate, backend, group, fusion, path, steps;
    uint64_t scratch, traffic, io_ns, compute_ns, predicted_ns;
} AGGuide;
/* Chooses a legal split, fused or cooperative implementation. Returns an
   owned plan. Estimates exclude presentation and are not timing samples. */
int32_t ag_image_guide(const AGImageDesc *, const AGHardware *, uint32_t count,
                       uint64_t scratch_budget, AGGuide *, AGImage **out);

#ifdef __cplusplus
}
#endif
#endif
