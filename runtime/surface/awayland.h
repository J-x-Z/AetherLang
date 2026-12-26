#ifndef AETHER_WAYLAND_H
#define AETHER_WAYLAND_H
/* AW ABI 1. Objects are scoped to one connection. The schema and names are
 * read-only, generated data that live longer than the connection. Serialize
 * all calls for one connection. Never transmit a pointer or a generation. */
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define AW_ABI 1u
#define AW_MAX_ARGS 32u
#define AW_MAX_BYTES 65532u
#define AW_SERVER_ID UINT32_C(0xff000000)
#define AW_ANY UINT32_MAX
enum { AW_CLIENT=1, AW_SERVER=2, AW_REQUEST=1, AW_EVENT=3 };
enum { AW_OK=0, AW_MORE=1, AW_FDS=2, AW_IGNORED=3, AW_AGAIN=4, AW_CLOSED=5,
       AW_INVALID=-1, AW_SIZE=-2, AW_OBJECT=-3, AW_VERSION=-4, AW_STALE=-5,
       AW_LIMIT=-6, AW_TYPE=-7, AW_FORMAT=-8, AW_PROTOCOL=-9, AW_IO=-10,
       AW_BUSY=-11, AW_ALIAS=-12 };
enum { AW_INT=1, AW_UINT=2, AW_FIXED=3, AW_STRING=4, AW_OBJECT_ID=5,
       AW_NEW_ID=6, AW_ARRAY=7, AW_FD=8 };
enum { AW_DESTROY=1, AW_DELETE_ID=2, AW_ERROR=4, AW_VARIABLE=8,
       AW_CREATE=16, AW_EXTERNAL=32, AW_WORDS=64 };
#define AW_MAX_WORD_MESSAGES 256u

typedef struct {
    const char *name, *enumeration;
    uint32_t type, nullable, iface, offset; /* AW_ANY for dynamic offsets or generic targets */
} AWField;
typedef struct {
    const char *name;
    uint32_t owner, direction, opcode, since, deprecated, flags;
    uint32_t first, count, fds, min_body;
} AWMessage;
typedef struct {
    const char *name;
    uint32_t version, first_request, requests, first_event, events;
} AWInterface;
typedef struct {
    uint32_t abi, interfaces, messages, fields;
    const AWInterface *interface_table;
    const AWMessage *message_table;
    const AWField *field_table;
    const uint32_t *dispatch;
} AWSchema;
typedef struct AWConnection AWConnection;
typedef struct { uint32_t id, generation, iface, version; } AWRef;
typedef struct {
    uint32_t index, count;
    const uint32_t *values;
} AWWordSpan;
typedef struct { const uint8_t *data; uint32_t size; } AWBytes;
typedef struct { uint32_t id, version; AWBytes name; } AWBind;
/* Strings are UTF-8 without the final NUL in size. NULL denotes a null
 * string, distinct from the empty string. For dynamic new_id, supply the
 * interface name in data and the selected version. Integers, fixed-point
 * bit patterns, object IDs and descriptors use value. Object references
 * other than new_id must include the currently registered generation. */
typedef struct {
    uint32_t value, size;
    const uint8_t *data;
    uint32_t version, generation;
} AWArg;
static inline AWArg aw_scalar(uint32_t n) {
    AWArg v={n,0,0,0,0}; return v;
}
static inline AWArg aw_reference(AWRef r) {
    AWArg v={r.id,0,0,r.version,r.generation}; return v;
}
static inline AWArg aw_slice(AWBytes b) {
    AWArg v={0,b.size,b.data,0,0}; return v;
}
static inline AWArg aw_binding(AWBind b) {
    AWArg v={b.id,b.name.size,b.name.data,b.version,0}; return v;
}
typedef struct {
    uint8_t *data;
    uint32_t capacity, size, fd_count;
    int32_t fds[AW_MAX_ARGS];
} AWOutput;
typedef struct {
    const AWMessage *message;
    AWRef sender;
    uint32_t index, size, fd_count, count;
    AWArg args[AW_MAX_ARGS];
} AWEvent;
typedef struct {
    uint32_t live, retired, capacity, failed;
    uint64_t sent, received, ignored, bytes_out, bytes_in, fds_out, fds_in;
} AWStats;

uint32_t aw_abi(void);
/* The display, when present in the schema, is pre-registered as 1 at v1. */
AWConnection *aw_open(const AWSchema *, uint32_t side, uint32_t capacity);
void aw_close(AWConnection *);
int32_t aw_stats(const AWConnection *, AWStats *);
int32_t aw_negotiate(const AWSchema *, const char *iface, uint32_t advertised, uint32_t *selected);
/* For an already-authorized object of an established host connection. */
int32_t aw_import(AWConnection *, uint32_t id, const char *iface, uint32_t version, AWRef *);
int32_t aw_lookup(const AWConnection *, uint32_t id, AWRef *);
/* Mark an externally destroyed resource awaiting wl_display.delete_id.
 * Use for host decisions not expressed by a destructor message. */
int32_t aw_retire(AWConnection *, const AWRef *);
/* All failures precede output and registry changes. A successful encode
 * commits the object transition. Send encoded bytes in order, or close the
 * connection on an unrecoverable delivery failure. Descriptors are borrowed.
 * Use distinct storage for output, arguments and dynamic byte ranges. */
int32_t aw_encode(AWConnection *, const AWSchema *, uint32_t message_index,
                  const AWRef *, const AWArg *, uint32_t count, AWOutput *);
/* Encode 1..256 AW_WORDS frames for one sender. Each int, uint or fixed
 * argument is its native 32-bit bit pattern. No allocation, no reordering.
 * Failure leaves output and counters untouched. Each frame remains distinct.
 * An older descriptor without the flag yields AW_TYPE. */
int32_t aw_encode_words(AWConnection *, const AWSchema *, const AWRef *,
                        const AWWordSpan *, uint32_t messages, AWOutput *);
/* Decode one prefix. No progress on AW_MORE, AW_FDS or negative status.
 * AW_IGNORED consumes a late message for a retired client proxy. AW_OK and
 * AW_IGNORED set size/fd_count. Data and FDs remain borrowed from the input.
 * A decoded wl_display.error is reported once and ends further dispatch. */
int32_t aw_decode(AWConnection *, const uint8_t *src, uint32_t bytes,
                  const int32_t *fds, uint32_t fd_count, AWEvent *);
#ifdef __cplusplus
}
#endif
#endif
