/* Source-only deterministic interruptions around real kernel operations.
 * Simulate a truncated control header without actually losing any rights. */
#define _GNU_SOURCE
#define _DARWIN_C_SOURCE
#include <assert.h>
#include <errno.h>
#include <sys/socket.h>

static int interrupt_read,interrupt_write,truncate_control;

void aw_test_interrupt(void) {
    interrupt_read=interrupt_write=1;
}
void aw_test_truncate(void) {
    assert(!interrupt_read && !interrupt_write);
    truncate_control=1;
}
static ssize_t test_recv(int fd,struct msghdr *m,int flags) {
    if (interrupt_read) {
        interrupt_read=0;
        m->msg_controllen=0;
        errno=EINTR;
        return -1;
    }
    ssize_t n=recvmsg(fd,m,flags);
    if (n>0 && truncate_control) {
        truncate_control=0;
        struct cmsghdr *h=CMSG_FIRSTHDR(m);
        assert(h && h->cmsg_type==SCM_RIGHTS);
        /* Emulate Darwin's original cmsg_len with a shorter delivered
         * buffer. Exclude native padding from available descriptor bytes. */
        m->msg_controllen=h->cmsg_len;
        h->cmsg_len+=4*sizeof(int);
        m->msg_flags|=MSG_CTRUNC;
    }
    return n;
}
static ssize_t test_send(int fd,const struct msghdr *m,int flags) {
    if (interrupt_write) {
        interrupt_write=0;
        errno=EINTR;
        return -1;
    }
    return sendmsg(fd,m,flags);
}
#define recvmsg test_recv
#define sendmsg test_send
#include "../../runtime/surface/wayland_io.c"
