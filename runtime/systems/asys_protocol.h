#ifndef AETHER_SYS_PROTOCOL_H
#define AETHER_SYS_PROTOCOL_H
/* APR1, host ABI 1. Wire offsets are independent of C struct packing. */
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define AP_ABI 1u
#define AP_HEADER_BYTES 56u
#define AP_OFFER_BYTES 40u
#define AP_MIN_FRAME 64u
#define AP_MAX_FRAME 16777216u
enum { AP_REQUEST=1, AP_RESPONSE=2, AP_EVENT=3, AP_STREAM=4, AP_FINAL=1 };
enum { AP_OK=0, AP_MORE=1, AP_EMPTY=2, AP_AGAIN=3, AP_CLOSED=4,
       AP_INVALID=-1, AP_BOUNDS=-2, AP_FORMAT=-3, AP_VERSION=-4, AP_FEATURE=-5,
       AP_TYPE=-6, AP_HANDLE=-7, AP_ORDER=-8, AP_ACCESS=-9, AP_BUSY=-10,
       AP_IO=-11, AP_TRUNCATED=-12, AP_UNSUPPORTED=-13, AP_ALIAS=-14 };
enum { AP_READ=1, AP_STABLE=2, AP_PRODUCER=1, AP_CONSUMER=2 };
enum { AP_IN_PROCESS=1, AP_SHARED=2, AP_RING=3, AP_UNIX=4, AP_VSOCK=5, AP_TCP=6, AP_QUIC=7 };

typedef struct {
    uint32_t protocol, first, version, limit;
    uint64_t features, required;
} APProfile;
typedef struct { uint64_t correlation, sequence; uint32_t flags, status; } APMeta;
typedef struct { uint32_t offset, width, since, handle; } APField;
/* Trusted schema descriptors. Each scalar is 1, 2, 4 or 8 bytes. */
typedef struct {
    uint32_t protocol, id, kind, since, version, reply_to, max_tail, count, size, first;
    uint64_t features;
    const APField *fields;
} APMessage;
typedef struct {
    APMeta meta;
    uint32_t protocol, version, id, kind, reply_to, fixed_bytes, tail_bytes, total;
    uint64_t features;
    const uint8_t *fixed, *tail; /* borrowed from the exact input frame */
} APFrame;
typedef struct {
    uint64_t correlation, next, bytes;
    uint32_t protocol, id, version, finished;
} APStream;
typedef struct { uint8_t *data; uint32_t capacity, used, target; int32_t status; } APReader;
typedef struct {
    uint8_t *base;
    uint64_t bytes, position, ticket;
    uint32_t slots, stride, capacity, role, held, reserved;
} APRing;
typedef struct { uint8_t *data; uint32_t len, capacity; uint64_t ticket; } APSpan;

uint32_t ap_abi(void);
const char *ap_error(int32_t code);
uint64_t ap_handle(uint32_t slot, uint32_t generation);
int32_t ap_resolve(uint64_t handle, uint32_t slot, uint32_t generation,
                   uint32_t granted, uint32_t requested);
int32_t ap_offer_write(const APProfile *, uint8_t *, uint32_t capacity);
int32_t ap_offer_read(const uint8_t *, uint32_t size, APProfile *);
int32_t ap_negotiate(const APProfile *, const APProfile *, APProfile *);
int32_t ap_measure(const APProfile *, const APMessage *, uint32_t tail_bytes, uint32_t *total);
/* Exact one-frame operations. Inputs, output and descriptors must be disjoint.
   An already placed tail at its final address is allowed. */
int32_t ap_pack(const APProfile *, const APMessage *, const APMeta *, const void *value,
                const uint8_t *tail, uint32_t tail_bytes, uint8_t *dst,
                uint32_t capacity, uint32_t *written);
int32_t ap_unpack(const APProfile *, const APMessage *, const uint8_t *, uint32_t,
                  void *value, APFrame *);
int32_t ap_inspect(const uint8_t *, uint32_t, APFrame *);
int32_t ap_validate(const APProfile *, const APMessage *, const uint8_t *, uint32_t, APFrame *);
/* The host pins readable, immutable storage through the last use of the view.
   Pass the live lease generation and the consumer's expected generation. */
int32_t ap_borrow(const APProfile *, const APMessage *, const uint8_t *, uint32_t,
                  uint32_t rights, uint64_t live, uint64_t expected, APFrame *);
int32_t ap_match(const APFrame *request, const APFrame *response);
int32_t ap_stream_accept(APStream *zero_initialized, const APFrame *, uint64_t byte_limit);

int32_t ap_reader_init(APReader *, uint8_t *storage, uint32_t capacity);
int32_t ap_feed(APReader *, const uint8_t *, uint32_t count, uint32_t *consumed);
int32_t ap_reader_finish(const APReader *);
void ap_reader_reset(APReader *);

/* One writer, one reader, same native byte order and coherent mapping.
   Each endpoint uses its own local APRing. The shared region is 64-byte aligned. */
uint64_t ap_ring_bytes(uint32_t slots, uint32_t capacity);
int32_t ap_ring_init(void *map, uint64_t bytes, uint32_t slots, uint32_t capacity);
int32_t ap_ring_open(void *map, uint64_t bytes, uint32_t role, APRing *);
int32_t ap_reserve(APRing *, APSpan *);
int32_t ap_publish(APRing *, uint64_t ticket, uint32_t size);
int32_t ap_acquire(APRing *, APSpan *);
int32_t ap_release(APRing *, uint64_t ticket); /* consume or cancel local reservation */
uint32_t ap_choose(uint32_t available, uint32_t allowed, const uint32_t *preference, uint32_t count);

/* Optional libaether_protocol_io. Callbacks transfer bytes in order and
   return a positive count, 0 for EOF, -1 for I/O failure or -2 to retry. */
typedef int64_t (*APReceive)(void *, uint8_t *, uint32_t);
typedef int64_t (*APSend)(void *, const uint8_t *, uint32_t);
typedef struct { void *user; APReceive receive; APSend send; uint32_t kind; } APTransport;
int32_t ap_transport_init(APTransport *, uint32_t kind, void *, APReceive, APSend);
int32_t ap_socket_transport(APTransport *, uint32_t kind, int fd);
int32_t ap_send_frame(const APTransport *, const uint8_t *, uint32_t, uint32_t *sent);
int32_t ap_receive_frame(const APTransport *, APReader *);
#ifdef __cplusplus
}
#endif
#endif
