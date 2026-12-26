#ifndef AETHER_COMPOSITE_PLAN_H
#define AETHER_COMPOSITE_PLAN_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* ABI 1, host calls on 64-bit platforms. Natural alignment, no packing.
 * All pointers are borrowed for one synchronous call. Inputs and outputs
 * are disjoint. The planner never calls a candidate or touches its buffers. */
enum { ACP_OK=0, ACP_INVALID=-1, ACP_NO_PLAN=-2, ACP_LIMIT=-3, ACP_MEMORY=-4,
       ACP_FIXED_INVALID=-5, ACP_BUFFER=-6, ACP_OVERFLOW=-7 };
enum { ACP_MAX_NODES=128, ACP_MAX_CANDIDATES=1024, ACP_MAX_BEAM=64 };
enum { ACP_CPU=0, ACP_METAL=1, ACP_VULKAN=2 };
#define ACP_X    UINT32_C(0xffffffff)
#define ACP_NONE UINT32_C(0xfffffffe)
#define ACP_Y    UINT32_C(0xfffffffd)
enum { ACP_OUTPUT=1, ACP_NO_FUSE=2 };
enum { ACP_AVAILABLE=1, ACP_VERIFIED=2, ACP_SAFE=4, ACP_DETERMINISTIC=8 };
enum { ACP_LATENCY=0, ACP_THROUGHPUT=1, ACP_PEAK=2, ACP_ENERGY=3,
       ACP_BALANCED=4, ACP_REALTIME=5, ACP_REPEATABLE=6 };
enum { ACP_FIXED=1, ACP_PARALLEL=2, ACP_EXHAUSTIVE=4, ACP_SAFE_ONLY=8 };
enum { ACP_EXACT=1, ACP_BOUNDED=2, ACP_PREVIOUS=4, ACP_FALLBACK=8, ACP_LOCKED=16 };
enum { ACP_ACCEPT=0, ACP_UNAVAILABLE=1, ACP_UNVERIFIED=2, ACP_CONTRACT=3,
       ACP_FEATURES=4, ACP_ALIGNMENT=5, ACP_FUSION=6, ACP_POLICY=7, ACP_COST=8 };

typedef struct {
    uint32_t x, y, flags, contract; /* Earlier node indices or ACP_X, ACP_Y, ACP_NONE. */
    uint64_t bytes;                 /* One output. The last node is always an output. */
} ACPNode;
typedef struct {
    uint32_t node, id, domain, flags; /* id nonzero, unique at this node. */
    uint32_t contract, alignment, features, span; /* A measured fused chain starts at node. */
    uint64_t ns, scratch, energy_pj, dispatch_ns, compile_ns; /* scratch excludes output bytes. */
} ACPCandidate;
typedef struct {
    uint64_t fixed_ns, ns_per_kib, pj_per_kib; /* Includes conversion and synchronization. */
} ACPTransfer;
typedef struct {
    uint32_t objective, flags, beam, hysteresis_ppm; /* beam 0 selects default. */
    uint32_t input_domain, output_domain, features, alignment; /* 0 alignment means 1. */
    uint64_t memory_limit, deadline_ns, compile_divisor; /* 0 limits disabled, divisor defaults to 1. */
    uint64_t queue_ns[3], latency_weight, energy_weight, memory_weight;
    uint64_t x_bytes, y_bytes; /* 0 uses the first consumer's output size. */
} ACPConfig;
typedef struct {
    uint32_t id, domain, span, flags; /* id and span are zero inside a fused group. */
    uint64_t start_ns, finish_ns, transfer_ns; /* Dispatch times exclude amortized compilation. */
} ACPChoice;
typedef struct {
    uint32_t flags, n, visited, pruned, rejected, groups, transfers, switches;
    uint64_t cost, latency_ns, period_ns, peak, energy_pj, transfer_ns;
} ACPResult;

uint32_t acp_abi(void);
/* Transfers are a row-major 3x3 table, [source * 3 + destination].
 * previous may be NULL or n candidate IDs with zeros inside fused groups.
 * out has n entries. Only consume results on ACP_OK. */
int32_t acp_plan(const ACPConfig *, const ACPNode *, uint32_t n, const ACPCandidate *, uint32_t m,
                 const ACPTransfer *nine, const uint32_t *previous, ACPChoice *out, ACPResult *summary);
/* Static rejection reason for a single candidate; negative for malformed input. */
int32_t acp_filter(const ACPConfig *, const ACPNode *, uint32_t n, const ACPCandidate *);
/* Write a human-readable, NUL-terminated explanation. Returns characters or a negative status. */
int32_t acp_explain(const ACPResult *, const ACPChoice *, uint32_t n, char *buf, uint32_t capacity);
#ifdef __cplusplus
}
#endif
#endif
