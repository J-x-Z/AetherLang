#ifndef AETHER_WAYLAND_IO_H
#define AETHER_WAYLAND_IO_H
#include "awayland.h"
#ifdef __cplusplus
extern "C" {
#endif

/* One serialized owner. The caller keeps the connected AF_UNIX SOCK_STREAM
 * and AWConnection alive until aws_close. No other socket reader or writer.
 * aws_open enables O_NONBLOCK for this period, including on duplicates of
 * the same open file description. aws_close restores the blocking bit.
 * These capacities apply to each direction independently. */
#define AWS_MAX_BYTES (2u * AW_MAX_BYTES)
#define AWS_MAX_FDS 128u
typedef struct AWStream AWStream;
typedef int32_t (*AWVisitor)(void *user, const AWEvent *event);
AWStream *aws_open(AWConnection *, int fd);
/* Queue only. Success takes copies of bytes and FDs and commits aw_encode.
 * AW_AGAIN means nothing was enqueued. Flush before retrying. */
int32_t aws_send(AWStream *, const AWSchema *, uint32_t message_index,
                 const AWRef *, const AWArg *, uint32_t count);
/* All-or-nothing queue admission with the same backpressure as aws_send. */
int32_t aws_send_words(AWStream *, const AWSchema *, const AWRef *, const AWWordSpan *, uint32_t);
/* Nonblocking. On AW_AGAIN retry flush on writable, never repeat aws_send. */
int32_t aws_flush(AWStream *);
/* Consume at most limit messages, counting ignored late events. A visitor
 * borrows bytes and FDs until return. Duplicate any FD to keep it. It may
 * send and flush replies, but may not recursively dispatch. A nonzero
 * visitor result stops after consuming the event and is returned.
 * AW_AGAIN means no complete message, AW_CLOSED means clean input EOF. */
int32_t aws_dispatch(AWStream *, uint32_t limit, AWVisitor, void *user, uint32_t *consumed);
/* Cancels queued output. Does not close the borrowed socket or connection.
 * Called in a visitor, destruction is deferred until it returns. In that
 * case dispatch returns AW_CLOSED and the stream may no longer be used. */
void aws_close(AWStream *);
#ifdef __cplusplus
}
#endif
#endif
