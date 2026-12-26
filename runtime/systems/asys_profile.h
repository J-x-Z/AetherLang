#ifndef AETHER_SYSTEMS_PROFILE_H
#define AETHER_SYSTEMS_PROFILE_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define AVP_ABI 1u
#define AVP_MAX_TRIALS 64u
#define AVP_MAX_EVENTS 65536u
enum { AVP_OK=0, AVP_DROPPED=1, AVP_INVALID=-1, AVP_LIMIT=-2, AVP_FORMAT=-3,
       AVP_SEQUENCE=-4, AVP_MEMORY=-5, AVP_NO_MATCH=-6 };
enum { AVP_LOCAL=1, AVP_EXTERNAL=2, AVP_FIXTURE=3 };
enum { AVP_VM_EXIT=1, AVP_INTERRUPT=2, AVP_MMIO=3, AVP_TIMER=4, AVP_QUEUE_DEPTH=5,
       AVP_DEVICE_LATENCY=6, AVP_PRESSURE=7, AVP_CPU=8, AVP_GPU=9, AVP_WAKE=10,
       AVP_LOCK_WAIT=11, AVP_DEADLINE=12, AVP_NOTIFY=13, AVP_REQUEST=14, AVP_ACCESS=15 };
enum { AVP_MERGEABLE=1, AVP_WRITE=2, AVP_AVOIDABLE=4, AVP_BARRIER=8 };
enum { AVP_PARTIAL=1, AVP_COALESCE=2, AVP_BATCH=4, AVP_RECHECK_WAKE=8,
       AVP_RECHECK_WAIT=16, AVP_IMBALANCE=32, AVP_MISSED=64, AVP_MMIO_REPEAT=128 };
typedef struct AVPCollector AVPCollector;
typedef struct {
    uint64_t time_ns, key, value, duration_ns;
    uint32_t kind, source, flags, reserved;
} AVPEvent;
typedef struct {
    uint64_t counts[16], events, dropped, filtered, exported, batches, workload;
    uint32_t origin, period, capacity, queued;
} AVPStats;
typedef struct { uint64_t key, hits; uint32_t source, kind; } AVPHot;
typedef struct {
    AVPStats stats;
    AVPHot exit_path, device_register, memory_page;
    uint64_t sampled[16], first_ns, last_ns, untracked, repeats, coalescible, batchable,
             max_depth, max_pressure, device_ns, empty_wakes, wait_ns, avoidable_ns, missed;
    uint32_t cpu_bp, gpu_bp, hints, reserved;
} AVPReport;

uint32_t avp_abi(void);
const char *avp_error(int32_t status);
/* One serial owner per collector. Caller supplies a stable workload and
   environment key. No clock reads, locks or allocation in count or record. */
AVPCollector *avp_new(uint64_t workload, uint32_t origin, uint32_t period, uint32_t capacity);
void avp_drop(AVPCollector *);
int32_t avp_count(AVPCollector *, uint32_t kind, uint64_t by);
int32_t avp_record(AVPCollector *, const AVPEvent *);
int32_t avp_stats(const AVPCollector *, AVPStats *out);
/* AVP1 batches, little-endian 64-bit targets. NULL queries size. A successful
   write drains up to limit events. Append batches in order, beginning at 1. */
uint64_t avp_export(AVPCollector *, uint32_t limit, uint8_t *dst, uint64_t capacity);
int32_t avp_analyze(const uint8_t *data, uint64_t bytes, uint64_t window_ns, AVPReport *out);

enum { AVP_PERFORMANCE=1, AVP_LOW_LATENCY=2, AVP_BALANCED=3, AVP_ENERGY_SAVING=4,
       AVP_BACKGROUND=5, AVP_BATTERY_POWERED=6, AVP_HEADLESS=7 };
enum { AVP_MODEL=1, AVP_METER=2 };
enum { AVP_POLL=1, AVP_EVENT=2 };
enum { AVP_VERIFIED=1, AVP_DISPLAY=2 };
enum { AVP_CPU_NS=0, AVP_GPU_NS=1, AVP_BYTES=2, AVP_CACHE_MISSES=3, AVP_WAKEUPS=4,
       AVP_SUBMITS=5, AVP_IPC=6, AVP_VM_IPC=7, AVP_COMPILE_NS=8, AVP_IDLE_NS=9 };
typedef struct {
    uint32_t id, batch, threads, gpu_percent, fusion, depth, wait, merge, cache, flags;
} AVPRecipe;
typedef struct {
    AVPRecipe recipe;
    uint64_t workload;
    uint32_t origin, runs;
    uint64_t jobs, elapsed_ns, p50_ns, p95_ns, p99_ns, energy_nj;
    uint32_t known, reserved; /* bit i means cost[i] was observed or known to be zero */
    uint64_t cost[10]; /* totals over all jobs, energy_nj=0 means unavailable */
} AVPTrial;
typedef struct {
    uint64_t workload, max_p99_ns, weight[10]; /* illustrative cost points per unit */
    uint32_t goal, basis, origin, allow_gpu, max_threads, max_depth, min_runs, min_jobs;
} AVPRequest;
typedef struct {
    AVPTrial trial;
    uint64_t per_job_ns, model_points, measured_nj, score;
    uint32_t eligible, goal, basis, reserved;
} AVPPlan;
const char *avp_goal(uint32_t goal);
/* Evaluate measured candidates from one workload only. Model scores and
   metered energy are never compared with each other. No automatic execution. */
int32_t avp_select(const AVPRequest *, const AVPTrial *, uint32_t count, AVPPlan *);
uint64_t avp_trials_write(const AVPRequest *, const AVPTrial *, uint32_t count,
                          uint8_t *dst, uint64_t capacity);
int32_t avp_trials_read(const uint8_t *data, uint64_t bytes, AVPRequest *request,
                        AVPTrial *trials, uint32_t capacity, uint32_t *count);

#ifdef __cplusplus
}
#endif
#endif
