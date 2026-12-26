/* Optional ordered-stream adapters. The owner connects, authenticates and
 * closes the endpoint. QUIC callbacks operate on one reliable byte stream. */
#include "asys_protocol.h"
#include <stddef.h>

int32_t ap_transport_init(APTransport *out, uint32_t kind, void *user,
                          APReceive receive, APSend send) {
    if (!out || !receive || !send || kind<AP_IN_PROCESS || kind>AP_QUIC) return AP_INVALID;
    *out=(APTransport){user,receive,send,kind};
    return 0;
}

#if !defined(_WIN32) && !defined(AP_NO_POSIX)
#include <errno.h>
#include <sys/socket.h>

static int64_t result(ssize_t n) {
    if (n>=0) return n;
    return errno==EAGAIN || errno==EWOULDBLOCK ? -2 : -1;
}
static int64_t socket_read(void *fd, uint8_t *dst, uint32_t len) {
    ssize_t n;
    do { n=recv((int)(intptr_t)fd,dst,len,0); } while (n<0 && errno==EINTR);
    return result(n);
}
static int64_t socket_write(void *fd, const uint8_t *src, uint32_t len) {
    ssize_t n;
    int flags=0;
#ifdef MSG_NOSIGNAL
    flags=MSG_NOSIGNAL;
#endif
    do { n=send((int)(intptr_t)fd,src,len,flags); } while (n<0 && errno==EINTR);
    return result(n);
}
int32_t ap_socket_transport(APTransport *out, uint32_t kind, int fd) {
    if (!out || fd<0) return AP_INVALID;
    if (kind!=AP_UNIX && kind!=AP_TCP && kind!=AP_VSOCK) return AP_UNSUPPORTED;
    int type=0;
    socklen_t bytes=sizeof type;
    if (getsockopt(fd,SOL_SOCKET,SO_TYPE,&type,&bytes)<0 || type!=SOCK_STREAM) return AP_INVALID;
    struct sockaddr_storage peer;
    bytes=sizeof peer;
    if (getpeername(fd,(struct sockaddr *)&peer,&bytes)<0) return AP_INVALID;
    if (kind==AP_UNIX && peer.ss_family!=AF_UNIX) return AP_TYPE;
    if (kind==AP_TCP && peer.ss_family!=AF_INET && peer.ss_family!=AF_INET6) return AP_TYPE;
#ifdef AF_VSOCK
    if (kind==AP_VSOCK && peer.ss_family!=AF_VSOCK) return AP_TYPE;
#else
    if (kind==AP_VSOCK) return AP_UNSUPPORTED;
#endif
#if defined(SO_NOSIGPIPE) && !defined(MSG_NOSIGNAL)
    int enabled=1;
    if (setsockopt(fd,SOL_SOCKET,SO_NOSIGPIPE,&enabled,sizeof enabled)<0) return AP_IO;
#endif
    return ap_transport_init(out,kind,(void *)(intptr_t)fd,socket_read,socket_write);
}
#else
int32_t ap_socket_transport(APTransport *out, uint32_t kind, int fd) {
    (void)out; (void)kind; (void)fd;
    return AP_UNSUPPORTED;
}
#endif

int32_t ap_send_frame(const APTransport *t, const uint8_t *frame, uint32_t len, uint32_t *sent) {
    if (!t || !t->send || !sent || *sent>len) return AP_INVALID;
    APFrame parsed;
    int32_t status=ap_inspect(frame,len,&parsed);
    if (status) return status;
    while (*sent<len) {
        uint32_t remain=len-*sent;
        int64_t n=t->send(t->user,frame+*sent,remain);
        if (n==-2) return AP_AGAIN;
        if (n<=0 || n>remain) return AP_IO;
        *sent+=(uint32_t)n;
    }
    return 0;
}
int32_t ap_receive_frame(const APTransport *t, APReader *r) {
    if (!t || !t->receive || !r || !r->data || r->capacity<AP_MIN_FRAME ||
        r->capacity>AP_MAX_FRAME || r->target>r->capacity || r->target<8 ||
        r->used>r->target) return AP_INVALID;
    while (r->status==AP_MORE) {
        uint32_t remain=r->target-r->used, used=0;
        if (!remain) return AP_INVALID;
        uint8_t *dst=r->data+r->used;
        int64_t n=t->receive(t->user,dst,remain);
        if (n==-2) return AP_AGAIN;
        if (n==0) return ap_reader_finish(r);
        if (n<0 || n>remain) return AP_IO;
        int32_t rc=ap_feed(r,dst,(uint32_t)n,&used);
        if (rc!=AP_MORE) return rc;
    }
    return r->status;
}
