#ifndef AETHER_GFX_POOL_H
#define AETHER_GFX_POOL_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* One serialized event owner per object. Post callbacks to that owner.
 * All byte counts are unsigned, all times are monotonic nanoseconds.
 * No function waits on a queue, creates a device or frees caller storage. */
enum { AG_POOL_OK=0, AG_POOL_INVALID=-1, AG_POOL_STALE=-2, AG_POOL_BUSY=-3,
       AG_POOL_AGAIN=-4, AG_POOL_LIMIT=-5, AG_POOL_FRAGMENTED=-6,
       AG_POOL_EXHAUSTED=-7, AG_POOL_QUEUES=4 };
enum { AG_POOL_USED=0, AG_POOL_PEAK, AG_POOL_LIVE, AG_POOL_DEFERRED,
       AG_POOL_ALLOCATIONS, AG_POOL_RECLAIMED, AG_POOL_STALLS, AG_POOL_WRAPS,
       AG_POOL_MAPS, AG_POOL_REFS, AG_POOL_COPIES, AG_POOL_COPIED_BYTES,
       AG_POOL_SUBMISSIONS, AG_POOL_ROLLBACKS, AG_POOL_BUDGET, AG_POOL_WINDOW,
       AG_POOL_DEFERRED_BYTES, AG_POOL_PEAK_END, AG_POOL_PEAK_LIVE };
/* Use a fresh nonzero epoch per arena. Both the base and returned offsets
 * must satisfy alignment. Charge is bytes rounded up to alignment. */
void *ag_pool_new(uint8_t *base, uint64_t window, uint64_t budget,
                  uint32_t slots, uint32_t epoch);
int32_t ag_pool_destroy(void *pool);
int32_t ag_pool_plan(void *pool, uint64_t bytes, uint64_t align, uint64_t *offset);
int32_t ag_pool_alloc(void *pool, uint64_t bytes, uint64_t align,
                      uint64_t frame, uint64_t *handle);
uint64_t ag_pool_offset(void *pool, uint64_t handle); /* UINT64_MAX if stale */
uint64_t ag_pool_size(void *pool, uint64_t handle);
uint64_t ag_pool_frame(void *pool, uint64_t handle);
uint8_t *ag_pool_map(void *pool, uint64_t handle); /* exclusive CPU access */
int32_t ag_pool_unmap(void *pool, uint64_t handle);
/* External data must be readable. An arena source must belong entirely to
 * one current lease, with no prepared batch or incomplete device work. */
int32_t ag_pool_stage(void *pool, uint64_t handle, uint8_t *data, uint64_t bytes);
int32_t ag_pool_retain(void *pool, uint64_t handle); /* external lifetime pin */
int32_t ag_pool_release(void *pool, uint64_t handle);
int32_t ag_pool_retire(void *pool, uint64_t handle); /* logical owner finished */
/* One open batch. After prepare, record an accepted enqueue with commit,
 * or a definitely unsubmitted batch with rollback. Retire separately.
 * Each queue must be an ordered completion timeline, starting at 1. */
int32_t ag_pool_prepare(void *pool, uint64_t *handles, uint32_t count,
                        uint32_t queue, uint64_t fence, uint64_t *ticket);
int32_t ag_pool_commit(void *pool, uint64_t ticket);
int32_t ag_pool_rollback(void *pool, uint64_t ticket);
int32_t ag_pool_submit(void *pool, uint64_t handle, uint32_t queue, uint64_t fence);
int32_t ag_pool_complete(void *pool, uint32_t queue, uint64_t fence);
uint64_t ag_pool_waiting(void *pool, uint32_t queue); /* earliest deferred fence, 0 if none */
uint64_t ag_pool_stat(void *pool, uint32_t key);

enum { AG_PACE_LOW_LATENCY=0, AG_PACE_BALANCED, AG_PACE_THROUGHPUT,
       AG_PACE_POWER_SAVING, AG_PACE_BACKGROUND };
enum { AG_PACE_PAUSED=1, AG_PACE_HOT=2, AG_PACE_GAME=4, AG_PACE_PRESSURE=8 };
enum { AG_PACE_IDLE=0, AG_PACE_INPUT, AG_PACE_SUBMIT, AG_PACE_WAIT,
       AG_PACE_DROP, AG_PACE_BLOCKED };
enum { AG_PACE_INFLIGHT=0, AG_PACE_PEAK, AG_PACE_SUBMISSIONS, AG_PACE_COMPLETIONS,
       AG_PACE_ERRORS, AG_PACE_LATE, AG_PACE_REPLACED, AG_PACE_SKIPPED,
       AG_PACE_BACKPRESSURE, AG_PACE_INPUTS, AG_PACE_SUPERSEDED, AG_PACE_EXPIRED };
void *ag_pace_new(uint32_t windows, uint32_t max_inflight);
int32_t ag_pace_destroy(void *scheduler);
int32_t ag_pace_window(void *scheduler, uint32_t window, uint32_t policy,
                       uint64_t min_period, uint64_t max_period, uint32_t flags);
int32_t ag_pace_offer(void *scheduler, uint32_t window, uint64_t frame,
                      uint64_t ready, uint64_t deadline, uint32_t damage);
int32_t ag_pace_input(void *scheduler, uint32_t window, uint64_t time);
/* Returns action or negative error. out6 = window, frame, deadline, wake,
 * ticket, oldest input timestamp. UINT64_MAX wake means wait for an event.
 * UINT64_MAX is reserved on all time inputs. An unrepresentable refresh
 * time drops the offer. Only SUBMIT reserves a flight. Finish exactly once. */
int32_t ag_pace_poll(void *scheduler, uint64_t now, uint64_t *out6);
int32_t ag_pace_finish(void *scheduler, uint64_t ticket, uint64_t done, int32_t error);
uint32_t ag_pace_depth(void *scheduler, uint32_t window);
uint64_t ag_pace_presented(void *scheduler, uint32_t window);
uint64_t ag_pace_stat(void *scheduler, uint32_t key);
#ifdef __cplusplus
}
#endif
#endif
