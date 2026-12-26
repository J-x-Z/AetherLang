/* POSIX shared mapping. Native rights move only in SCM_RIGHTS control data. */
#define _GNU_SOURCE
#include "transport_internal.h"
#ifdef _WIN32
int32_t atr_create(ATransport *c,const ATransportDesc *d) {
    (void)c;(void)d;return ATR_UNAVAILABLE;
}
int32_t atr_import_fd(ATransport *c,const ATransportDesc *d,int f) {
    (void)c;(void)d;(void)f;return ATR_UNAVAILABLE;
}
int32_t atr_export_fd(ATransport *c,ATransportRef r,int *f) {
    (void)c;(void)r;(void)f;return ATR_UNAVAILABLE;
}
int32_t atr_send_fd(ATransport *c,int s,ATransportRef r) {
    (void)c;(void)s;(void)r;return ATR_UNAVAILABLE;
}
int32_t atr_receive_fd(ATransport *c,int s,const ATransportDesc *d) {
    (void)c;(void)d;(void)s;return ATR_UNAVAILABLE;
}
#else
#include "transport_rights.h"
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>

static int shared_file(void) {
#if defined(__linux__) && defined(MFD_ALLOW_SEALING)
    int fd=memfd_create("aether-resource",MFD_CLOEXEC|MFD_ALLOW_SEALING);
    if (fd>=0) return fd;
#endif
    static _Atomic unsigned serial;
    for (unsigned attempt=0;attempt<32;attempt++) {
        char name[32];
        snprintf(name,sizeof name,"/atr-%x-%x",(unsigned)getpid(),atomic_fetch_add(&serial,1));
        int f=shm_open(name,O_CREAT|O_EXCL|O_RDWR,0600);
        if (f<0) {
            if (errno!=EEXIST) return -1;
            continue;
        }
        if (shm_unlink(name) || fcntl(f,F_SETFD,FD_CLOEXEC)<0) { close(f); return -1; }
        return f;
    }
    return -1;
}
static int32_t install(ATransport *c,ATEntry *e,const ATransportDesc *d,int fd,int imported) {
    struct stat s;
    int access=fcntl(fd,F_GETFL);
    if (access<0 || fstat(fd,&s)) return ATR_IO;
    if (!S_ISREG(s.st_mode)
#ifdef __APPLE__
        && (s.st_mode&S_IFMT)!=0 /* Darwin POSIX shm has no file-type bits. */
#endif
       ) return ATR_FORMAT;
    if (s.st_size<=0 || d->bytes>(uint64_t)s.st_size) return ATR_BOUNDS;
    int writable=(access&O_ACCMODE)==O_RDWR;
    if ((access&O_ACCMODE)==O_WRONLY || ((d->rights&ATR_WRITE) && !writable)) return ATR_DENIED;
    int prot=0;
    if (d->rights&ATR_READ) prot|=PROT_READ;
    if (d->rights&ATR_WRITE) prot|=PROT_WRITE;
    uint64_t start=atr_internal_now();
    void *p=mmap(NULL,(size_t)d->bytes,prot,MAP_SHARED,fd,0);
    c->stats.map_ns+=atr_internal_now()-start;
    if (p==MAP_FAILED) return ATR_MEMORY;
    e->fd=fd;e->base=p;
    e->inode=s.st_ino;e->device=s.st_dev;
    e->anonymous=imported && !s.st_ino;
    c->stats.maps++;
    atr_internal_install(c,e,d,AT_FILE,imported);
    return 0;
}
static int32_t prepare(ATransport *c,const ATransportDesc *d,ATEntry **e) {
    int rc=atr_internal_admit(c,d,e);
    if (rc) return rc;
    if (d->kind!=ATR_BUFFER && d->kind!=ATR_FD) return ATR_UNAVAILABLE;
    return 0;
}
int32_t atr_create(ATransport *c,const ATransportDesc *d) {
    ATEntry *e;
    int rc=prepare(c,d,&e);
    if (rc) return rc;
    int f=shared_file();
    if (f<0) return ATR_IO;
    rc=ftruncate(f,(off_t)d->bytes)?ATR_IO:0;
#if defined(__linux__) && defined(F_GET_SEALS)
    int seals=fcntl(f,F_GET_SEALS);
    if (!rc && seals>=0 && !(seals&F_SEAL_SEAL) &&
        fcntl(f,F_ADD_SEALS,F_SEAL_SHRINK|F_SEAL_GROW|F_SEAL_SEAL)<0) rc=ATR_IO;
#endif
    if (!rc) rc=install(c,e,d,f,0);
    if (rc) close(f);
    return rc;
}
int32_t atr_import_fd(ATransport *c,const ATransportDesc *d,int fd) {
    ATEntry *e;
    int rc=prepare(c,d,&e);
    if (rc) return rc;
    if (fd<0) return ATR_INVALID;
    int f=fcntl(fd,F_DUPFD_CLOEXEC,3);
    if (f<0) return ATR_IO;
    rc=install(c,e,d,f,1);
    if (rc) close(f);
    return rc;
}
int32_t atr_export_fd(ATransport *c,ATransportRef r,int *out) {
    if (!out) return ATR_INVALID;
    ATEntry *e;
    int rc=atr_internal_export(c,r,AT_FILE,&e);
    if (rc) return rc;
    int f=fcntl(e->fd,F_DUPFD_CLOEXEC,3);
    if (f<0) return ATR_IO;
    c->stats.exported++;
    *out=f;
    return 0;
}
static int unix_channel(int sock) {
    struct sockaddr_storage peer;
    socklen_t n=sizeof peer;
    return !getpeername(sock,(struct sockaddr *)&peer,&n) && peer.ss_family==AF_UNIX;
}
static int32_t failure(void) {
    return errno==EAGAIN || errno==EWOULDBLOCK?ATR_AGAIN:ATR_IO;
}
int32_t atr_send_fd(ATransport *c,int sock,ATransportRef r) {
    ATEntry *e;
    int rc=atr_internal_export(c,r,AT_FILE,&e);
    if (rc) return rc;
    if (!unix_channel(sock)) return ATR_INVALID;
    uint8_t key[16];
    if (atr_ref_write(r,key,sizeof key)) return ATR_INVALID;
    union { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(sizeof(int))]; } control={0};
    struct iovec iov={.iov_base=key,.iov_len=sizeof key};
    struct msghdr m={.msg_iov=&iov,.msg_iovlen=1,.msg_control=control.bytes,
                     .msg_controllen=sizeof control.bytes};
    struct cmsghdr *h=CMSG_FIRSTHDR(&m);
    h->cmsg_type=SCM_RIGHTS;h->cmsg_level=SOL_SOCKET;h->cmsg_len=CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(h),&e->fd,sizeof(int));
    int flags=0;
#ifdef MSG_NOSIGNAL
    flags=MSG_NOSIGNAL;
#elif defined(SO_NOSIGPIPE)
    int yes=1;
    if (setsockopt(sock,SOL_SOCKET,SO_NOSIGPIPE,&yes,sizeof yes)) return ATR_IO;
#endif
    ssize_t n;
    do { n=sendmsg(sock,&m,flags); } while (n<0 && errno==EINTR);
    if (n<0) return failure();
    if (n!=sizeof key) return ATR_IO; /* close a partially sent stream */
    c->stats.sent++;c->stats.exported++;c->stats.wire_bytes+=sizeof key;
    return 0;
}
int32_t atr_receive_fd(ATransport *c,int sock,const ATransportDesc *d) {
    if (!c || !d || !unix_channel(sock)) return ATR_INVALID;
    uint8_t key[16];
    ATRControl control;
    struct iovec iov={.iov_base=key,.iov_len=sizeof key};
    struct msghdr m={.msg_iov=&iov,.msg_iovlen=1,.msg_control=control.bytes,
                     .msg_controllen=sizeof control.bytes};
    int flags=0;
#ifdef MSG_CMSG_CLOEXEC
    flags|=MSG_CMSG_CLOEXEC;
#endif
    uint64_t start=atr_internal_now();
    ssize_t n;
    do { n=recvmsg(sock,&m,flags); } while (n<0 && errno==EINTR);
    int rc=n<0?failure():0;
    c->stats.waits++;c->stats.wait_ns+=atr_internal_now()-start;
    if (rc) return rc;
    int fd;
    int count=atr_take_rights(&m,sizeof control.bytes,&fd,1);
    if (count!=1) return count==ATR_FD_ERROR?ATR_IO:ATR_FORMAT;
    if (n!=sizeof key) rc=ATR_FORMAT;
    ATransportRef r;
    if (!rc) rc=atr_ref_read(key,sizeof key,&r);
    if (!rc && (r.id!=d->ref.id || r.generation!=d->ref.generation)) rc=ATR_STALE;
    if (!rc) rc=atr_import_fd(c,d,fd);
    close(fd); /* includes malformed, stale and multiple-rights paths */
    if (!rc) {c->stats.received++;c->stats.wire_bytes+=sizeof key;}
    return rc;
}
#endif
