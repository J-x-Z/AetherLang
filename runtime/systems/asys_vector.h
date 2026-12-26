#ifndef AETHER_SYS_VECTOR_H
#define AETHER_SYS_VECTOR_H
#include "asys_ir.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Records are packed bytes in the orders specified below, independent of
   the host ABI. arg0 and arg1 must be zero except where documented. */
enum {
    ASV_BE32 = 1,       /* network u32 -> little endian u32 */
    ASV_DESCRIPTOR = 2, /* 16-byte queue entry -> last 8 bytes (len, flags, next) */
    ASV_XY16 = 3,       /* LE i16 x,y -> LE i32 x+arg0,y+arg1. Signed i16 biases,
                           sign-extended to 32 bits. */
    ASV_METADATA = 4,   /* 32-byte file entry -> last 16 bytes (size, mtime) */
    ASV_AFFINE32 = 5,   /* LE u32 tags -> tag * arg0 + arg1 modulo 2^32 */
    ASV_RGBA8 = 6,      /* RGBA8 <-> BGRA8, unchanged alpha */
    ASV_HEADER = 7      /* 32-byte command -> first 16 bytes (header) */
};
enum { ASV_AUTO=0, ASV_GENERIC=1, ASV_AETHER=2, ASV_NEON=4, ASV_SSE2=8 };
enum { ASV_CPU_READY=4, ASV_IN_PLACE=1 };
enum { ASV_UNAVAILABLE=-15, ASV_ALIAS=-16 };

typedef struct {
    uint8_t *data; /* Start of this CPU view, already offset. */
    uint64_t bytes, object, generation, offset;
    uint32_t access, alignment; /* AS_READ/AS_WRITE | ASV_CPU_READY, power of two */
} ASVSpan;
typedef struct {
    uint64_t count, source_generation, target_generation;
    uint32_t kind, path, flags, arg0, arg1, reserved;
} ASVJob;
typedef struct {
    uint64_t source_bytes, target_bytes;
    uint32_t source_unit, target_unit;
} ASVShape;
typedef struct {
    uint64_t source_bytes, target_bytes, bulk_records, tail_records;
    uint32_t path, reserved;
} ASVReport;

uint32_t asys_vector_abi(void);
/* Bitset of available paths for kind. Unknown kind returns 0. */
uint32_t asys_vector_paths(uint32_t kind);
int32_t asys_vector_shape(uint32_t kind, uint64_t count, ASVShape *out);

/* Synchronous operation on 64-bit little-endian systems. Hold both CPU
   borrows throughout. Do not pass MMIO or device addresses. CPU_READY
   attests that the owner has completed fences and cache synchronization.
   Describe aliases using the same nonzero object and generation. Control
   structures, including out, must not overlap either buffer or each other
   (the two spans may be identical). Use ASV_IN_PLACE for exact same-range
   transforms only. Errors leave target and out unchanged. No allocation. */
int32_t asys_vector_run(const ASVSpan *source, const ASVSpan *target,
                        const ASVJob *job, ASVReport *out);

#ifdef __cplusplus
}
#endif
#endif
