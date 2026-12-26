#ifndef AETHER_TRANSPORT_RIGHTS_H
#define AETHER_TRANSPORT_RIGHTS_H
/* Private POSIX helper shared by both resource and Wayland streams. Keep
 * receive storage independent of the application's much smaller FD budget.
 * On Darwin a truncated header can still report the original cmsg_len. */
#include <fcntl.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
typedef union {
    struct cmsghdr alignment;
    uint8_t bytes[CMSG_SPACE(2048*sizeof(int))];
} ATRControl;
enum { ATR_BAD_CONTROL=-1, ATR_TOO_MANY=-2, ATR_FD_ERROR=-3 };
/* Returns count or a negative error. All delivered FDs belong to the caller
 * only on success. Unknown ancillary data is a protocol error. */
static int atr_take_rights(struct msghdr *m,size_t capacity,int *out,unsigned max) {
    unsigned n=0;
    int rc=(m->msg_flags&(MSG_TRUNC|MSG_CTRUNC))?ATR_BAD_CONTROL:0;
    if (m->msg_controllen>capacity) {m->msg_controllen=capacity;rc=ATR_BAD_CONTROL;}
    for (struct cmsghdr *h=CMSG_FIRSTHDR(m);h;h=CMSG_NXTHDR(m,h)) {
        size_t avail=m->msg_controllen-(size_t)((uint8_t *)h-(uint8_t *)m->msg_control);
        if (h->cmsg_len<CMSG_LEN(0) || avail<CMSG_LEN(0)) {rc=ATR_BAD_CONTROL;break;}
        size_t len=h->cmsg_len;
        if (len>avail) {len=avail;rc=ATR_BAD_CONTROL;}
        if (h->cmsg_level!=SOL_SOCKET || h->cmsg_type!=SCM_RIGHTS) rc=ATR_BAD_CONTROL;
        else {
            size_t bytes=len-CMSG_LEN(0);
            if (!bytes || bytes%sizeof(int)) rc=ATR_BAD_CONTROL;
            for (size_t i=0;i+sizeof(int)<=bytes;i+=sizeof(int)) {
                int fd;
                memcpy(&fd,(uint8_t *)CMSG_DATA(h)+i,sizeof fd);
                if (n>=max && !rc) rc=ATR_TOO_MANY;
#ifndef MSG_CMSG_CLOEXEC
                if (!rc && fcntl(fd,F_SETFD,FD_CLOEXEC)<0) rc=ATR_FD_ERROR;
#endif
                if (rc) close(fd);
                else out[n++]=fd;
            }
        }
        if (len>=avail) break;
    }
    if (rc) while (n) close(out[--n]);
    return rc?rc:(int)n;
}
#endif
