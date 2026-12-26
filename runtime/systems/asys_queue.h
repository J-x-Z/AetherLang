#ifndef AETHER_SYSTEMS_QUEUE_H
#define AETHER_SYSTEMS_QUEUE_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* Modern little-endian VirtIO device endpoint over coherent, pinned RAM.
 * All arguments except the borrowed RAM are private trusted host objects.
 * Serialize the device endpoint, including its lifetime and owner changes.
 * The peer can run concurrently and owns the available side of the ring. */
typedef struct AQQueue AQQueue;
typedef struct AQChannel AQChannel;
typedef struct AQSignal AQSignal;
enum { AQ_SPLIT = 1, AQ_PACKED = 2 };
/* Local options after negotiation, not transport feature bit numbers. */
enum { AQ_INDIRECT = 1, AQ_EVENT_IDX = 2 };
enum { AQ_NEXT = 1, AQ_WRITE = 2, AQ_TABLE = 4, AQ_AVAIL = 128, AQ_USED = 32768 };
enum { AQ_ENABLE = 0, AQ_DISABLE = 1, AQ_DESC = 2 };
enum { AQ_OK = 0, AQ_EMPTY = 1, AQ_FULL = 2, AQ_BUSY = 3, AQ_TIMEOUT = 4,
       AQ_INVALID = -1, AQ_MEMORY = -2, AQ_OWNER = -3, AQ_GPA = -4,
       AQ_CHAIN = -5, AQ_ORDER = -6, AQ_LENGTH = -7, AQ_STALE = -8, AQ_SYSTEM = -9, AQ_VARIANT = -10 };
enum { AQ_SPSC = 1, AQ_MPSC = 2 };
enum { AQ_CAP_SPLIT = 1, AQ_CAP_PACKED = 2, AQ_CAP_INDIRECT = 4,
       AQ_CAP_EVENT_IDX = 8, AQ_CAP_SPSC = 16, AQ_CAP_MPSC = 32, AQ_CAP_PULL_U64 = 64,
       AQ_CAP_WRITE_U64 = 128 };
typedef struct {
    uint64_t descriptor_bytes, driver_bytes, device_bytes;
    uint64_t driver_offset, device_offset, payload_offset; /* suggested, 128-byte aligned */
} AQLayout;
typedef struct {
    uint8_t *ram;
    uint64_t guest, bytes; /* RAM starts at guest; following addresses are GPAs */
    uint64_t descriptors, driver, device, payload, payload_bytes, owner;
    uint32_t size, format, features, segment_slots; /* 0 slots selects 2*size */
} AQConfig;
typedef struct {
    uint64_t ticket, readable, writable;
    uint32_t id, count, slots, head;
} AQRequest;
typedef struct { uint64_t guest; uint32_t bytes, writable; } AQSegment;
typedef struct { uint64_t ticket; uint32_t written, reserved; } AQDone;
typedef struct {
    uint64_t taken, completed, interrupts, suppressed, rejected, pressure;
    uint32_t active, slots, available_cursor, used_cursor;
} AQStats;

uint32_t aq_abi(void);
uint32_t aq_capabilities(void);
int32_t aq_layout(uint32_t format, uint32_t size, uint32_t features, AQLayout *out);
int32_t aq_open(const AQConfig *, AQQueue **out);
int32_t aq_handoff(AQQueue *, uint64_t owner, uint64_t next);
/* Reset requires a stopped peer, reinitialized wire memory and no outstanding
 * tickets. Preserves the monotonically increasing ticket counter. */
int32_t aq_reset(AQQueue *, uint64_t owner, uint64_t next);
int32_t aq_close(AQQueue *, uint64_t owner);
int32_t aq_stats(AQQueue *, uint64_t owner, AQStats *out);
/* A valid prefix remains taken. Always inspect taken, even on AQ_EMPTY,
 * AQ_FULL or malformed input. The first rejected head remains unconsumed. */
int32_t aq_take(AQQueue *, uint64_t owner, AQRequest *out, uint32_t capacity, uint32_t *taken);
int32_t aq_segment(AQQueue *, uint64_t owner, uint64_t ticket, uint32_t index, AQSegment *out);
/* Logical offsets within the readable or writable stream. Writes cannot leave
 * holes. Host buffers must be separate from guest RAM. */
int32_t aq_read(AQQueue *, uint64_t owner, uint64_t ticket, uint64_t offset, void *dst, uint32_t bytes);
int32_t aq_write(AQQueue *, uint64_t owner, uint64_t ticket, uint64_t offset, const void *src, uint32_t bytes);
/* Commit in completion order. Bad batches publish nothing. interrupt is 0/1. */
int32_t aq_complete(AQQueue *, uint64_t owner, const AQDone *, uint32_t count, uint32_t *interrupt);
/* Synchronous specialization. Consume and immediately complete up to size
 * single, readable, 8-byte records. Requires no outstanding tickets.
 * AQ_VARIANT leaves the next record available for aq_take. Always process
 * the accepted prefix and its interrupt even if status is nonzero. */
int32_t aq_pull_u64(AQQueue *, uint64_t owner, uint64_t *out, uint32_t capacity,
                    uint32_t *taken, uint32_t *interrupt);
/* Reverse direction. src contains count consecutive eight-byte wire records,
 * unaligned is fine. One writable descriptor of exactly eight bytes per record.
 * written is a record count. Process the prefix and interrupt on every return,
 * including AQ_VARIANT (retry from src + written*8 with the general path). */
int32_t aq_write_u64(AQQueue *, uint64_t owner, const void *src, uint32_t count,
                     uint32_t *written, uint32_t *interrupt);
/* Request a kick after 'after' more ring entries, 0 suppresses kicks.
 * Recheck ready before sleeping. Use after=1 for idle queues. */
int32_t aq_arm(AQQueue *, uint64_t owner, uint32_t after, uint32_t *ready);

/* Bounded FIFO of 64-bit values. One consumer. Capacity is a power of two.
 * Push/pop return a prefix count (0 means retry) or a negative error.
 * MPSC reservations can be stalled by a preempted producer. */
AQChannel *aq_channel_new(uint32_t capacity, uint32_t mode);
void aq_channel_drop(AQChannel *); /* after all threads have stopped */
int32_t aq_push(AQChannel *, const uint64_t *in, uint32_t n);
int32_t aq_pop(AQChannel *, uint64_t *out, uint32_t n);
/* Adaptive poll budget in [0,1024], owned by the consumer. */
int32_t aq_poll(AQChannel *, uint64_t *out, uint32_t n, uint32_t *budget);

/* Optional queue_wait.c. One waiting consumer. Raise once after a successful
 * batch. Signals coalesce and stay pending until consumed. Always retry the
 * queue after a wakeup. Stop all users before drop. */
AQSignal *aq_signal_new(void);
int32_t aq_signal_raise(AQSignal *);
int32_t aq_signal_wait(AQSignal *, uint32_t timeout_ms);
void aq_signal_drop(AQSignal *);

#ifdef __cplusplus
}
#endif
#endif
