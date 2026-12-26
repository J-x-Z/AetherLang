/* Wayland bytes and SCM_RIGHTS are two independent, ordered FIFOs. No
 * descriptor is consumed until aw_decode commits one complete message. */
#define _GNU_SOURCE
#define _DARWIN_C_SOURCE
#include "awayland_io.h"
#include "transport_rights.h"
#include <errno.h>
#include <limits.h>
#include <stdlib.h>

typedef struct {
    uint32_t begin,end,first,last;
    int fds[AWS_MAX_FDS];
    uint8_t data[AWS_MAX_BYTES];
} AWQueue;

struct AWStream {
    AWConnection *conn;
    int socket,error,dispatching,closing,eof,restore_blocking;
    AWQueue in,out;
    /* Byte index of the message introducing each unsent descriptor. */
    uint32_t mark[AWS_MAX_FDS];
};

static void drop(AWQueue *q,uint32_t count) {
    while (count--) close(q->fds[q->first++]);
    if (q->first==q->last) q->first=q->last=0;
}
static void cancel(AWStream *s) {
    drop(&s->in,s->in.last-s->in.first);
    drop(&s->out,s->out.last-s->out.first);
}
static int fail(AWStream *s,int code) {
    if (!s->error) s->error=code;
    if (!s->dispatching) cancel(s);
    return s->error;
}
static void compact(AWQueue *q,uint32_t *mark) {
    if (mark) {
        for (uint32_t i=q->first;i<q->last;i++) mark[i-q->first]=mark[i]-q->begin;
    }
    q->end-=q->begin;
    if (q->begin && q->end) memmove(q->data,q->data+q->begin,q->end);
    q->last-=q->first;
    if (q->first && q->last) memmove(q->fds,q->fds+q->first,q->last*sizeof(int));
    q->begin=q->first=0;
}

static int control(int fd,int op,int arg) {
    int result;
    do { result=fcntl(fd,op,arg); } while (result<0 && errno==EINTR);
    return result;
}
AWStream *aws_open(AWConnection *conn,int fd) {
    int type=0;
    socklen_t n=sizeof type;
    if (!conn || fd<0 || getsockopt(fd,SOL_SOCKET,SO_TYPE,&type,&n) || type!=SOCK_STREAM) return NULL;
    struct sockaddr_storage peer;
    n=sizeof peer;
    if (getpeername(fd,(struct sockaddr *)&peer,&n) || peer.ss_family!=AF_UNIX) return NULL;
#if !defined(MSG_NOSIGNAL) && defined(SO_NOSIGPIPE)
    int yes=1;
    if (setsockopt(fd,SOL_SOCKET,SO_NOSIGPIPE,&yes,sizeof yes)) return NULL;
#endif
    AWStream *s=calloc(1,sizeof *s);
    if (!s) return NULL;
    s->conn=conn;s->socket=fd;
    /* Darwin can block a large sendmsg with rights despite MSG_DONTWAIT.
     * Borrow the nonblocking flag too, and restore it on stream teardown. */
    int flags=control(fd,F_GETFL,0);
    if (flags<0) {free(s);return NULL;}
    if (!(flags&O_NONBLOCK)) {
        if (control(fd,F_SETFL,flags|O_NONBLOCK)<0) {free(s);return NULL;}
        s->restore_blocking=1;
    }
    return s;
}
void aws_close(AWStream *s) {
    if (!s) return;
    if (s->dispatching) {s->closing=1;return;}
    cancel(s);
    if (s->restore_blocking) {
        int flags=control(s->socket,F_GETFL,0);
        if (flags>=0) control(s->socket,F_SETFL,flags&~O_NONBLOCK);
    }
    free(s);
}

int32_t aws_send(AWStream *s,const AWSchema *schema,uint32_t index,
                 const AWRef *sender,const AWArg *args,uint32_t count) {
    if (!s || !schema || !sender || (count && !args)) return AW_INVALID;
    if (s->error || s->closing) return s->error?s->error:AW_CLOSED;
    if (schema->abi!=AW_ABI || !schema->message_table || index>=schema->messages) return AW_TYPE;
    const AWMessage *m=schema->message_table+index;
    if (count!=m->count || count>AW_MAX_ARGS || m->fds>count || (count && !schema->field_table) ||
        m->first>schema->fields || count>schema->fields-m->first) return AW_TYPE;
    AWQueue *q=&s->out;
    if (q->end-q->begin>AW_MAX_BYTES || q->last-q->first+m->fds>AWS_MAX_FDS) return AW_AGAIN;
    if (q->end>AW_MAX_BYTES || q->last+m->fds>AWS_MAX_FDS) compact(q,s->mark);

    /* Verify all inputs before allocating the first copy. Otherwise an
     * invalid later input might accidentally equal a newly allocated FD. */
    int originals[AW_MAX_ARGS];
    uint32_t need=0;
    for (uint32_t i=0;i<count;i++) if (schema->field_table[m->first+i].type==AW_FD) {
        if (args[i].value>INT_MAX || control((int)args[i].value,F_GETFD,0)<0) return AW_INVALID;
        originals[need++]=(int)args[i].value;
    }
    if (need!=m->fds) return AW_TYPE;
    uint32_t saved=q->last;
    int rc=AW_OK;
    for (uint32_t i=0;i<need;i++) {
        int fd=control(originals[i],F_DUPFD_CLOEXEC,3);
        if (fd<0) {
            rc=errno==EMFILE || errno==ENFILE?AW_LIMIT:AW_IO;
            break;
        }
        s->mark[q->last]=q->end;
        q->fds[q->last++]=fd;
    }
    AWOutput output={.data=q->data+q->end,.capacity=AW_MAX_BYTES};
    if (!rc) rc=aw_encode(s->conn,schema,index,sender,args,count,&output);
    if (rc) {
        while (q->last>saved) close(q->fds[--q->last]);
        return rc;
    }
    q->end+=output.size;
    return AW_OK;
}

int32_t aws_send_words(AWStream *s,const AWSchema *schema,const AWRef *sender,
                       const AWWordSpan *items,uint32_t count) {
    if (!s || !schema || !sender || !items || !count) return AW_INVALID;
    if (s->error || s->closing) return s->error?s->error:AW_CLOSED;
    AWQueue *q=&s->out;
    if (q->end-q->begin>AW_MAX_BYTES) return AW_AGAIN;
    if (q->end>AW_MAX_BYTES) compact(q,s->mark);
    AWOutput output={.data=q->data+q->end,.capacity=AW_MAX_BYTES};
    int rc=aw_encode_words(s->conn,schema,sender,items,count,&output);
    if (!rc) q->end+=output.size;
    return rc;
}

static int pending(void) {return errno==EAGAIN || errno==EWOULDBLOCK;}
int32_t aws_flush(AWStream *s) {
    if (!s) return AW_INVALID;
    if (s->error || s->closing) return s->error?s->error:AW_CLOSED;
    AWQueue *q=&s->out;
    while (q->begin<q->end) {
        /* Coalesce bytes up to, but not through, the next distinct rights
         * group. Short writes after the first byte never resend rights. */
        uint32_t i=q->first;
        while (i<q->last && s->mark[i]==q->begin) i++;
        uint32_t stop=i<q->last?s->mark[i]:q->end;
        struct iovec io={q->data+q->begin,stop-q->begin};
        struct msghdr m={.msg_iov=&io,.msg_iovlen=1};
        union { struct cmsghdr align; uint8_t data[CMSG_SPACE(AW_MAX_ARGS*sizeof(int))]; } ctrl={0};
        uint32_t count=i-q->first;
        if (count) {
            size_t bytes=count*sizeof(int);
            m.msg_control=ctrl.data;
            m.msg_controllen=CMSG_SPACE(bytes);
            struct cmsghdr *h=CMSG_FIRSTHDR(&m);
            h->cmsg_level=SOL_SOCKET;h->cmsg_type=SCM_RIGHTS;h->cmsg_len=CMSG_LEN(bytes);
            memcpy(CMSG_DATA(h),q->fds+q->first,bytes);
        }
        int flags=MSG_DONTWAIT;
#ifdef MSG_NOSIGNAL
        flags|=MSG_NOSIGNAL;
#endif
        ssize_t n;
        do {n=sendmsg(s->socket,&m,flags);} while (n<0 && errno==EINTR);
        if (n<0 && pending()) return AW_AGAIN;
        if (n<=0) return fail(s,AW_IO);
        drop(q,count);
        q->begin+=(uint32_t)n;
    }
    q->begin=q->end=0;
    return AW_OK;
}

static int receive(AWStream *s) {
    AWQueue *q=&s->in;
    if (q->begin || q->first) compact(q,NULL);
    /* A complete message can still need FDs from later byte positions. */
    if (q->end==AWS_MAX_BYTES) return fail(s,AW_LIMIT);
    struct iovec io={q->data+q->end,AWS_MAX_BYTES-q->end};
    ATRControl ctrl;
    struct msghdr m={.msg_iov=&io,.msg_iovlen=1,.msg_control=ctrl.bytes};
    int flags=MSG_DONTWAIT;
#ifdef MSG_CMSG_CLOEXEC
    flags|=MSG_CMSG_CLOEXEC;
#endif
    ssize_t n;
    do {
        m.msg_controllen=sizeof ctrl.bytes;
        m.msg_flags=0;
        n=recvmsg(s->socket,&m,flags);
    } while (n<0 && errno==EINTR);
    if (n<0) return pending()?AW_AGAIN:fail(s,AW_IO);
    int added=atr_take_rights(&m,sizeof ctrl.bytes,q->fds+q->last,AWS_MAX_FDS-q->last);
    if (added<0) {
        int rc=added==ATR_TOO_MANY?AW_LIMIT:added==ATR_FD_ERROR?AW_IO:AW_FORMAT;
        return fail(s,rc);
    }
    q->last+=(uint32_t)added;
    if (!n) {
        if (q->end || q->last) return fail(s,AW_FORMAT);
        s->eof=1;
        return AW_CLOSED;
    }
    q->end+=(uint32_t)n;
    return AW_OK;
}

int32_t aws_dispatch(AWStream *s,uint32_t limit,AWVisitor visitor,void *user,uint32_t *consumed) {
    if (!consumed) return AW_INVALID;
    *consumed=0;
    if (!s || !limit || !visitor) return AW_INVALID;
    if (s->dispatching) return AW_BUSY;
    if (s->error) return s->error;
    if (s->eof) return AW_CLOSED;
    s->dispatching=1;
    AWQueue *q=&s->in;
    int rc=AW_OK;
    uint32_t completed=0;
    while (completed<limit) {
        AWEvent event;
        rc=aw_decode(s->conn,q->data+q->begin,q->end-q->begin,
                     q->fds+q->first,q->last-q->first,&event);
        if (rc==AW_MORE || rc==AW_FDS) {
            rc=receive(s);
            if (!rc) continue;
            if (completed && (rc==AW_AGAIN || rc==AW_CLOSED)) rc=AW_OK;
            break;
        }
        if (rc!=AW_OK && rc!=AW_IGNORED) {rc=fail(s,rc);break;}
        int result=rc==AW_OK?visitor(user,&event):AW_OK;
        q->begin+=event.size;
        drop(q,event.fd_count);
        completed++;
        rc=result;
        if (s->closing) {rc=AW_CLOSED;break;}
        if (s->error) {rc=s->error;break;}
        if (event.message->flags&AW_ERROR) {fail(s,AW_PROTOCOL);break;}
        if (result) break;
    }
    *consumed=completed;
    s->dispatching=0;
    if (s->closing) aws_close(s);
    else if (s->error) cancel(s);
    return rc;
}
