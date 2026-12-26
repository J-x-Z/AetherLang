#ifndef AETHER_GFX_COMMANDS_H
#define AETHER_GFX_COMMANDS_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* Portable command IR, not native handles. Unused fields are zero.
 * Command and parameter indices start at 0. A host serializes cache/refcount
 * operations and keeps the external ID-to-object mapping stable for replay. */
typedef struct AGCmd { uint32_t op, flags, a, b, c, d, e, f; } AGCmd;
typedef struct AGCmdPlan AGCmdPlan;
typedef struct AGCmdCache AGCmdCache;
enum {
    AG_CMD_BIND=1,       /* a=pipeline */
    AG_CMD_DESCRIPTOR=2, /* a=slot, b=view */
    AG_CMD_STATE=3,      /* a=slot, b=value or parameter index */
    AG_CMD_BARRIER=4,    /* full execution and memory barrier */
    AG_CMD_DISPATCH=5,   /* a=params32 block index, b=src, c=base, d=dst, e=pixels */
    AG_CMD_SUBMIT=6,     /* a=queue, resets logical state */
    AG_CMD_CLEAR=7,      /* a=whole buffer, b=fill value */
    AG_CMD_COPY=8,       /* a=whole source, b=whole destination */
    AG_CMD_BEGIN=9,      /* a=attachment, b=load/store-compatible render key */
    AG_CMD_END=10,       /* matches begin a,b */
    AG_CMD_DRAW=11,      /* a=vertices, b=instances */
    AG_CMD_QUERY=12, AG_CMD_ATOMIC=13, AG_CMD_EXTERNAL=14,
    AG_CMD_VARIANT=15    /* a=generic pipeline, b=state slot, c=value, d=specialized pipeline */
};
enum {
    AG_CMD_LOCAL=1,      /* no hidden aliases, synchronization or observable boundary */
    AG_CMD_OPAQUE=2,     /* copy verbatim, invalidate analysis */
    AG_CMD_PARAM=4       /* dispatch.a or state.b indexes the dynamic argument vector */
};
enum { AG_CMD_OPTIMIZE=1 };
enum { AG_CMD_INVALID=-1, AG_CMD_FULL=-2, AG_CMD_OOM=-3, AG_CMD_BOUNDS=-4,
       AG_CMD_FORMAT=-5, AG_CMD_BAD_STATE=-6 };
enum {
    AG_CMD_KEEP=0, AG_CMD_DUP_BIND=1, AG_CMD_DUP_DESCRIPTOR=2, AG_CMD_DUP_STATE=3,
    AG_CMD_DUP_CLEAR=4, AG_CMD_DUP_COPY=5, AG_CMD_MERGE_BARRIER=6,
    AG_CMD_MERGE_RENDER=7, AG_CMD_MERGE_SUBMIT=8, AG_CMD_SPECIALIZED=9,
    AG_CMD_FALLBACK=10
};
int32_t ag_cmd_compile(const AGCmd *src, uint32_t count, uint32_t options, AGCmdPlan **out);
void ag_cmd_drop(AGCmdPlan *);
uint32_t ag_cmd_inputs(AGCmdPlan *);
uint32_t ag_cmd_count(AGCmdPlan *);
uint32_t ag_cmd_submits(AGCmdPlan *);
uint32_t ag_cmd_parameters(AGCmdPlan *);
uint32_t ag_cmd_origin(AGCmdPlan *, uint32_t index); /* output -> input, UINT32_MAX if invalid */
uint32_t ag_cmd_reason(AGCmdPlan *, uint32_t input);
int32_t ag_cmd_get(AGCmdPlan *, uint32_t index, const uint32_t *params, uint32_t n, AGCmd *out);
int32_t ag_cmd_expand(AGCmdPlan *, const uint32_t *params, uint32_t n, AGCmd *out, uint32_t capacity);
AGCmdCache *ag_cmd_cache_new(uint32_t capacity);
int32_t ag_cmd_cached(AGCmdCache *, const AGCmd *, uint32_t count, uint32_t options, AGCmdPlan **out);
uint64_t ag_cmd_cache_hits(AGCmdCache *);
void ag_cmd_cache_drop(AGCmdCache *);
/* AGC1 stores a raw template and its dynamic arguments in little-endian
 * order. Capture returns the required size, or 0 on invalid input. */
uint64_t ag_cmd_capture(const AGCmd *, uint32_t count, const uint32_t *params, uint32_t n,
                        uint8_t *dst, uint64_t capacity);
int32_t ag_cmd_replay(const uint8_t *bytes, uint64_t length, uint32_t options, AGCmdPlan **out);
#ifdef __cplusplus
}
#endif
#endif
