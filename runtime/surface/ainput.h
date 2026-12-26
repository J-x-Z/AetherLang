#ifndef AETHER_AINPUT_H
#define AETHER_AINPUT_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define AIN_ABI 1
#define AIN_TEXT_BYTES 128
#define AIN_KINDS 14
enum { AIN_OK = 0, AIN_EMPTY = 1, AIN_FULL = 2, AIN_BUSY = 3,
       AIN_INVALID = -1, AIN_RANGE = -2, AIN_LIMIT = -8, AIN_FORMAT = -14 };
enum { AIN_SERIAL = 1, AIN_SPSC = 2, AIN_MPSC = 3 };
enum { AIN_MOTION = 1, AIN_RELATIVE, AIN_BUTTON, AIN_KEY, AIN_TOUCH,
       AIN_TABLET, AIN_GAMEPAD, AIN_SCROLL, AIN_GESTURE, AIN_TEXT,
       AIN_IME, AIN_FOCUS, AIN_CURSOR, AIN_FRAME };
enum { AIN_UPDATE = 0, AIN_DOWN, AIN_UP, AIN_REPEAT, AIN_BEGIN, AIN_END,
       AIN_CANCEL, AIN_ENTER, AIN_LEAVE, AIN_PREEDIT, AIN_COMMIT, AIN_DELETE, AIN_DONE };
enum { AIN_MERGEABLE = 1, AIN_BARRIER = 2, AIN_MORE = 4 };
enum { AIN_KEEP = 0, AIN_LATEST = 1, AIN_SUM = 2 };

typedef struct AINQueue AINQueue;
typedef struct AINEvent {
    uint64_t time_ns, surface, generation, device, stream;
    int64_t x, y, z, w;
    uint32_t kind, phase, code, modifiers, flags, length;
    uint8_t text[AIN_TEXT_BYTES]; /* UTF-8, length in bytes, no terminator required. */
} AINEvent;
typedef struct AINPacket {
    AINEvent event; /* Last timestamp, absolute sample or exact sum of all four deltas. */
    uint64_t first_ns;
    uint32_t sources, route;
} AINPacket;
typedef struct AINPlan {
    uint64_t window_ns;
    uint32_t route[AIN_KINDS + 1], mode[AIN_KINDS + 1]; /* Indexed by kind, zero reserved. */
} AINPlan;
typedef struct AINBatch {
    uint32_t consumed, packets, groups, merged;
} AINBatch;
typedef struct AINStats {
    uint64_t reserved_bytes, submitted, consumed, packets, merged, pressure, contention;
    uint32_t capacity, mode;
} AINStats;
typedef void (*AINSink)(void *context, const AINPacket *packets, uint32_t count);

uint32_t ain_abi(void);
int32_t ain_plan(AINPlan *plan, uint64_t window_ns);
int32_t ain_validate(const AINEvent *event);
/* Input and output storage must not overlap. FULL leaves a valid prefix in out. */
int32_t ain_batch(const AINPlan *plan, const AINEvent *events, uint32_t count,
                  AINPacket *out, uint32_t capacity, AINBatch *batch);
/* capacity must be a power of two in [1,65536]. All modes have one consumer. */
AINQueue *ain_new(uint32_t capacity, uint32_t mode);
/* Retry only events + *accepted, even on FULL. BUSY advances nothing. */
int32_t ain_push(AINQueue *queue, const AINEvent *events, uint32_t count, uint32_t *accepted);
int32_t ain_take(AINQueue *queue, const AINPlan *plan, uint32_t max_input,
                 AINPacket *out, uint32_t capacity, AINBatch *batch);
/* Quiescent access only. Drain first or ain_drop returns BUSY without freeing. */
int32_t ain_stats(const AINQueue *queue, AINStats *stats);
int32_t ain_drop(AINQueue *queue);

#ifdef __cplusplus
}
#endif
#endif
