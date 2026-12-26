#define _GNU_SOURCE
#define _DARWIN_C_SOURCE
#include "awayland_io.h"
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

/* Tiny trusted schema, independent of the XML generator. Scalar payloads
 * are native-order Wayland words. FDs occupy zero bytes on the wire. */
enum { NOTE, SHARE, TWINS, BLOB, MAKE, REPLY, PONG, FATAL };
static const AWField fields[]={
    {.type=AW_UINT},{.type=AW_FD},
    {.type=AW_FD},{.type=AW_FD},{.type=AW_UINT},
    {.type=AW_ARRAY},{.type=AW_FD},
    {.type=AW_NEW_ID,.iface=0},{.type=AW_FD}};
static const AWMessage messages[]={
    {"note",0,AW_REQUEST,0,1,0,0,0,1,0,4},
    {"share",0,AW_REQUEST,1,1,0,0,0,2,1,4},
    {"twins",0,AW_REQUEST,2,1,0,0,2,3,2,4},
    {"blob",0,AW_REQUEST,3,1,0,AW_VARIABLE,5,2,1,4},
    {"make",0,AW_REQUEST,4,1,0,AW_CREATE,7,2,1,4},
    {"reply",0,AW_EVENT,0,1,0,0,0,2,1,4},
    {"pong",0,AW_EVENT,1,1,0,0,0,1,0,4},
    {"fatal",0,AW_EVENT,2,1,0,AW_ERROR,0,1,0,4}};
static const AWInterface display={"wl_display",1,0,5,5,3};
static const uint32_t dispatch[]={NOTE,SHARE,TWINS,BLOB,MAKE,REPLY,PONG,FATAL};
static const AWSchema schema={AW_ABI,1,8,9,&display,messages,fields,dispatch};

typedef struct {
    int fd,flags;
    AWConnection *conn;
    AWStream *stream;
    AWRef root;
} Endpoint;
static Endpoint endpoint(int fd,uint32_t side) {
    Endpoint e={.fd=fd,.conn=aw_open(&schema,side,8)};
    assert(e.conn && !aw_lookup(e.conn,1,&e.root));
    e.flags=fcntl(fd,F_GETFL);
    e.stream=aws_open(e.conn,fd);
    assert(e.stream && (fcntl(fd,F_GETFL)&O_NONBLOCK));
    return e;
}
static Endpoint server(int *peer) {
    int pair[2];
    assert(!socketpair(AF_UNIX,SOCK_STREAM,0,pair));
    *peer=pair[0];
    return endpoint(pair[1],AW_SERVER);
}
static void done(Endpoint e) {
    aws_close(e.stream);
    assert(fcntl(e.fd,F_GETFL)==e.flags);
    aw_close(e.conn);
    close(e.fd);
}
static int open_fds(void) {
    int n=0;
    for (int i=0;i<1024;i++) if (fcntl(i,F_GETFD)>=0) n++;
    return n;
}
static int token(uint8_t mark) {
    int pipefd[2];
    assert(!pipe(pipefd) && write(pipefd[1],&mark,1)==1);
    close(pipefd[1]);
    return pipefd[0];
}
static void fragment(int fd,const void *data,size_t bytes,const int *rights,unsigned count) {
    struct iovec io={(void *)data,bytes};
    struct msghdr m={.msg_iov=&io,.msg_iovlen=1};
    union { struct cmsghdr h; unsigned char bytes[CMSG_SPACE(32*sizeof(int))]; } control={0};
    assert(count<=32 && bytes);
    if (count) {
        size_t size=count*sizeof(int);
        m.msg_control=control.bytes; m.msg_controllen=CMSG_SPACE(size);
        struct cmsghdr *h=CMSG_FIRSTHDR(&m);
        h->cmsg_len=CMSG_LEN(size); h->cmsg_type=SCM_RIGHTS; h->cmsg_level=SOL_SOCKET;
        memcpy(CMSG_DATA(h),rights,size);
    }
    assert(sendmsg(fd,&m,0)==(ssize_t)bytes);
}

typedef struct {
    uint32_t seen,values[8],index[8];
    uint8_t marks[8];
    unsigned used;
    int stop;
    Endpoint *reply;
} Seen;
static int32_t visit(void *user,const AWEvent *event) {
    Seen *v=user;
    assert(v->seen<8);
    v->index[v->seen]=event->index;
    v->values[v->seen++]=event->args[event->index==TWINS?2:0].value;
    if (v->reply) {
        Endpoint *e=v->reply;
        uint32_t n;
        assert(aws_dispatch(e->stream,1,visit,v,&n)==AW_BUSY);
        assert(!aws_send(e->stream,&schema,REPLY,&e->root,event->args,2));
        assert(!aws_flush(e->stream));
        return 0;
    }
    unsigned start=event->index==TWINS?0:1;
    for (unsigned i=0;i<event->fd_count;i++) {
        int fd=(int)event->args[start+i].value;
        assert(fcntl(fd,F_GETFD)==FD_CLOEXEC && v->used<8);
        assert(read(fd,&v->marks[v->used++],1)==1);
    }
    if (event->index==BLOB) {
        assert(event->args[0].size==AW_MAX_BYTES-12);
        for (uint32_t i=0;i<event->args[0].size;i++) assert(event->args[0].data[i]==(uint8_t)i);
    }
    return v->stop;
}
static void check(Endpoint e,Seen *v,uint32_t limit,uint32_t expected,int status) {
    uint32_t n=999;
    int rc=aws_dispatch(e.stream,limit,visit,v,&n);
    if (rc!=status || expected!=n) fprintf(stderr,"expected %d/%u got %d/%u\n",status,expected,rc,n);
    assert(rc==status && n==expected);
}
#define WORD(op) ((12u<<16)|(op))
static void boundaries(void) {
    int peer;
    Endpoint e=server(&peer);
    uint32_t words[]={1,WORD(NOTE),5,1,WORD(SHARE),6,1,WORD(NOTE),7};
    const uint8_t *bytes=(const uint8_t *)words;
    /* Place the descriptor on every byte of the preceding, current and
     * following message in turn, driving dispatch after every byte. */
    for (unsigned position=0;position<sizeof words;position++) {
        Seen seen={0};
        int fd=token(position);
        for (unsigned i=0;i<sizeof words;i++) {
            fragment(peer,bytes+i,1,&fd,i==position);
            unsigned want=(i>=11)+(i>=23 && i>=position)+(i>=35);
            unsigned delta=want-seen.seen;
            check(e,&seen,3,delta,delta?AW_OK:AW_AGAIN);
        }
        close(fd);
        assert(seen.seen==3 && seen.values[0]==5 && seen.values[1]==6 && seen.values[2]==7);
        assert(seen.used==1 && seen.marks[0]==position);
    }
    uint32_t more[]={1,WORD(TWINS),8,1,WORD(NOTE),9};
    int fds[]={token(41),token(42)};
    fragment(peer,more,12,fds,1);
    Seen seen={0};
    check(e,&seen,2,0,AW_AGAIN);
    fragment(peer,more+3,12,fds+1,1);
    seen.stop=77;
    check(e,&seen,2,1,77);
    seen.stop=0;
    check(e,&seen,1,1,0);
    assert(seen.marks[0]==41 && seen.marks[1]==42 && seen.values[0]==8 && seen.values[1]==9);
    close(fds[0]);close(fds[1]);close(peer);
    check(e,&seen,1,0,AW_CLOSED);
    done(e);
}

static void replies(void) {
    int peer;
    Endpoint s=server(&peer),c=endpoint(peer,AW_CLIENT);
    int fd=token(81);
    AWArg args[]={aw_scalar(123),aw_scalar(fd)};
    assert(!aws_send(c.stream,&schema,SHARE,&c.root,args,2));
    close(fd);
    assert(!aws_flush(c.stream));
    Seen client={0},handler={.reply=&s};
    check(s,&handler,1,1,0);
    check(c,&client,1,1,0);
    assert(client.index[0]==REPLY && client.values[0]==123 && client.marks[0]==81);

    int x=token(31),y=token(32);
    AWArg pair[]={aw_scalar(x),aw_scalar(y),aw_scalar(15)};
    assert(!aws_send(c.stream,&schema,TWINS,&c.root,pair,3));
    close(x);close(y);
    assert(!aws_flush(c.stream));
    Seen together={0};
    check(s,&together,1,1,AW_OK);
    assert(together.values[0]==15 && together.marks[0]==31 && together.marks[1]==32);
    AWRef gone;
    assert(!aw_import(c.conn,2,"wl_display",1,&gone) && !aw_retire(c.conn,&gone));
    assert(!aw_import(s.conn,2,"wl_display",1,&gone));
    fd=token(82); args[1]=aw_scalar(fd);
    assert(!aws_send(s.stream,&schema,REPLY,&gone,args,2));
    close(fd);
    assert(!aws_send(s.stream,&schema,PONG,&s.root,args,1));
    assert(!aws_flush(s.stream));
    check(c,&client,2,2,0);
    assert(client.seen==2 && client.index[1]==PONG && client.used==1);
    AWStats stats;
    assert(!aw_stats(c.conn,&stats) && stats.ignored==1 && stats.fds_in==2);
    assert(!aws_send(s.stream,&schema,FATAL,&s.root,args,1) && !aws_flush(s.stream));
    check(c,&client,10,1,0);
    assert(client.seen==3 && client.index[2]==FATAL);
    check(c,&client,10,0,AW_PROTOCOL);
    done(c);done(s);
}
static unsigned pressure(void) {
    int peer,small=4096;
    Endpoint s=server(&peer),c=endpoint(peer,AW_CLIENT);
    assert(!setsockopt(c.fd,SOL_SOCKET,SO_SNDBUF,&small,sizeof small));
    assert(!setsockopt(s.fd,SOL_SOCKET,SO_RCVBUF,&small,sizeof small));
    uint8_t payload[AW_MAX_BYTES-12];
    for (unsigned i=0;i<sizeof payload;i++) payload[i]=(uint8_t)i;
    for (unsigned round=0;round<2;round++) {
        int fd=token(round+1);
        AWArg body[]={aw_slice((AWBytes){payload,sizeof payload}),aw_scalar(fd)};
        assert(!aws_send(c.stream,&schema,BLOB,&c.root,body,2));
        close(fd);
    }
    memset(payload,0,sizeof payload);
    int fd=token(3);
    AWArg args[]={aw_scalar(2),aw_scalar(fd)};
    assert(aws_send(c.stream,&schema,MAKE,&c.root,args,2)==AW_AGAIN);
    AWRef r;
    assert(aw_lookup(c.conn,2,&r)==AW_OBJECT);
    AWStats stats;
    assert(!aw_stats(c.conn,&stats) && stats.sent==2 && stats.fds_out==2);
    Seen seen={0};
    unsigned stalls=0;
    int queued=0;
    for (unsigned i=0;i<1024 && seen.seen<3;i++) {
        int rc=aws_flush(c.stream);
        assert(rc==0 || rc==AW_AGAIN);
        if (rc==AW_AGAIN) stalls++;
        if (!queued) {
            rc=aws_send(c.stream,&schema,MAKE,&c.root,args,2);
            assert(rc==AW_AGAIN || rc==0);
            if (!rc) {
                queued=1;
                close(fd);
                assert(!aw_lookup(c.conn,2,&r));
            }
        }
        uint32_t n;
        rc=aws_dispatch(s.stream,8,visit,&seen,&n);
        assert(rc==(n?0:AW_AGAIN));
    }
    assert(stalls && queued && seen.seen==3 && seen.used==3);
    assert(seen.index[0]==BLOB && seen.index[1]==BLOB && seen.index[2]==MAKE);
    assert(seen.marks[0]==1 && seen.marks[1]==2 && seen.marks[2]==3);
    assert(!aw_lookup(s.conn,2,&r) && !shutdown(c.fd,SHUT_WR));
    check(s,&seen,1,0,AW_CLOSED);
    done(c);done(s);
    return stalls;
}

static void failures(void) {
    int peer;
    Endpoint s=server(&peer);
    assert(!fcntl(peer,F_SETFL,fcntl(peer,F_GETFL)|O_NONBLOCK));
    Endpoint c=endpoint(peer,AW_CLIENT);
    int fd=token(7),unused=dup(fd);
    assert(unused>=0);
    close(unused);
    int base=open_fds();
    AWArg args[]={aw_scalar(fd),aw_scalar(unused),aw_scalar(7)};
    assert(aws_send(c.stream,&schema,TWINS,&c.root,args,3)==AW_INVALID);
    AWRef stale=c.root; stale.generation++;
    args[1]=aw_scalar(fd);
    assert(aws_send(c.stream,&schema,TWINS,&stale,args,3)==AW_STALE);
    assert(open_fds()==base);
    args[0]=aw_scalar(9);
    for (unsigned i=0;i<AWS_MAX_FDS;i++) assert(!aws_send(c.stream,&schema,SHARE,&c.root,args,2));
    assert(aws_send(c.stream,&schema,MAKE,&c.root,args,2)==AW_AGAIN);
    assert(aw_lookup(c.conn,9,&stale)==AW_OBJECT);
    done(s);
    assert(aws_flush(c.stream)==AW_IO && open_fds()==base-1);
    assert(aws_flush(c.stream)==AW_IO);
    done(c);

    uint32_t words[]={1,WORD(SHARE),9};
    Seen v={0};
    for (unsigned i=0;i<4;i++) {
        s=server(&peer);
        base=open_fds();
        /* Partial body, missing FD, unexpected extra FD, unknown sender. */
        uint32_t one[]={i==3?77:1,WORD(i>=2?NOTE:SHARE),9};
        fragment(peer,one,i?12:7,&fd,i!=1);
        assert(!shutdown(peer,SHUT_WR));
        int rc=i==3?AW_OBJECT:AW_FORMAT;
        check(s,&v,3,i==2,rc);
        check(s,&v,3,0,rc);
        assert(open_fds()==base);
        done(s);close(peer);
    }
    /* The first message lacks a descriptor. The byte FIFO must remain
     * bounded even when a peer keeps writing following messages. */
    s=server(&peer);
    uint8_t bytes[2048]={0};
    memcpy(bytes,words,sizeof words);
    for (unsigned n=0;n<AWS_MAX_BYTES;) {
        unsigned step=AWS_MAX_BYTES-n<sizeof bytes?AWS_MAX_BYTES-n:sizeof bytes;
        fragment(peer,bytes,step,NULL,0);
        n+=step;
        check(s,&v,1,0,n==AWS_MAX_BYTES?AW_LIMIT:AW_AGAIN);
    }
    done(s);close(peer);

    /* Accumulate descriptors before a large incomplete array. */
    s=server(&peer);
    base=open_fds();
    int rights[16];
    for (unsigned i=0;i<16;i++) rights[i]=fd;
    uint32_t pending[]={1,(AW_MAX_BYTES<<16)|BLOB,AW_MAX_BYTES-12};
    for (unsigned i=0;i<=AWS_MAX_FDS/16;i++) {
        fragment(peer,(uint8_t *)pending+i,1,rights,16);
        check(s,&v,1,0,i==AWS_MAX_FDS/16?AW_LIMIT:AW_AGAIN);
    }
    assert(open_fds()==base);
    done(s);close(peer);

    /* Explicit cancellation with both an unsent copy and an orphan FD. */
    s=server(&peer);
    base=open_fds();
    assert(!aws_send(s.stream,&schema,REPLY,&s.root,args,2));
    fragment(peer,words,1,&fd,1);
    check(s,&v,1,0,AW_AGAIN);
    assert(open_fds()==base+2);
    done(s);
    assert(open_fds()==base-1);
    close(peer);close(fd);
}
#ifdef AWS_INJECT
void aw_test_interrupt(void);
void aw_test_truncate(void);
static void injected(void) {
    int peer;
    Endpoint s=server(&peer),c=endpoint(peer,AW_CLIENT);
    int fd=token(65);
    AWArg args[]={aw_scalar(1),aw_scalar(fd)};
    Seen v={0};
    aw_test_interrupt();
    assert(!aws_send(c.stream,&schema,SHARE,&c.root,args,2) && !aws_flush(c.stream));
    check(s,&v,1,1,0);
    assert(v.used==1 && v.marks[0]==65);
    aw_test_truncate();
    int before=open_fds();
    assert(!aws_send(c.stream,&schema,SHARE,&c.root,args,2) && !aws_flush(c.stream));
    check(s,&v,1,0,AW_FORMAT);
    assert(open_fds()==before && v.used==1);
    done(s);done(c);close(fd);
}
#endif
int main(void) {
    alarm(20);
    int before=open_fds();
    boundaries();
    replies();
    unsigned stalls=pressure();
    failures();
#ifdef AWS_INJECT
    injected();
#endif
    assert(open_fds()==before);
    printf("{\"fd_byte_positions\":36,\"short_write_retries\":%u,\"fd_balance\":0,"
           "\"max_message_bytes\":%u,\"bounded_fds\":%u}\n",stalls,AW_MAX_BYTES,AWS_MAX_FDS);
    return 0;
}
