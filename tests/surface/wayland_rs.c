/* AW protocol endpoints for a single inherited AF_UNIX stream. The
 * independent peer runs the pure-Rust wayland-rs backend. */
#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#endif
#include "protocol.h"
#include "awayland_io.h"
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define ID(msg) AWP_wayland_##msg
#define OK(call) do { int rc_=(call);if(rc_) {fprintf(stderr,"%d %s -> %d\n",__LINE__,#call,rc_);abort();} } while(0)
enum { WIDTH=64,HEIGHT=32,SIZE=WIDTH*HEIGHT*4 };
typedef struct {
    int socket,backing;
    AWConnection *conn;
    AWStream *stream;
    AWRef buffer;
    uint32_t frames,pools,buffers,surfaces,syncs,callback,attached,damaged;
    uint32_t compositor,shm,formats,deletes,acks,releases,callbacks;
    uint32_t last_pool,generation,reused;
} Peer;

static AWRef lookup(Peer *p,uint32_t id) {
    AWRef ref;
    OK(aw_lookup(p->conn,id,&ref));
    return ref;
}
static void send_args(Peer *p,uint32_t from,uint32_t op,AWArg *a,uint32_t count) {
    AWRef ref=lookup(p,from);
    OK(aws_send(p->stream,awp_wayland_schema(),op,&ref,a,count));
}
static void one(Peer *p,uint32_t from,uint32_t op,uint32_t value) {
    AWArg a=aw_scalar(value);
    send_args(p,from,op,&a,1);
}
static void retire(Peer *p,uint32_t id) {one(p,1,ID(wl_display_event_delete_id),id);}
static AWBytes string(const char *s) {return (AWBytes){(const uint8_t *)s,(uint32_t)strlen(s)};}
static void announce(Peer *p,uint32_t registry,uint32_t id,const char *name,uint32_t version) {
    AWArg args[]={aw_scalar(id),aw_slice(string(name)),aw_scalar(version)};
    send_args(p,registry,ID(wl_registry_event_global),args,3);
}
static uint32_t pixel(unsigned serial,unsigned x) {return 0xff000000u|(serial<<16)|x;}

static int32_t server_event(void *user,const AWEvent *e) {
    Peer *p=user;
    const AWArg *a=e->args;
    switch(e->index) {
    case ID(wl_display_request_get_registry):
        announce(p,a[0].value,1,"wl_compositor",5);
        announce(p,a[0].value,2,"wl_shm",1);
        break;
    case ID(wl_display_request_sync):
        one(p,a[0].value,ID(wl_callback_event_done),0);
        retire(p,a[0].value);p->syncs++;break;
    case ID(wl_registry_request_bind):
        if(a[0].value==1) {
            assert(a[1].version==4 && !strcmp((const char *)a[1].data,"wl_compositor"));
            p->compositor=a[1].value;
        } else {
            assert(a[0].value==2 && a[1].version==1 && !strcmp((const char *)a[1].data,"wl_shm"));
            p->shm=a[1].value;
            one(p,p->shm,ID(wl_shm_event_format),ID(enum_wl_shm_format_xrgb8888));
        }
        break;
    case ID(wl_compositor_request_create_surface):
        assert(e->sender.id==p->compositor && lookup(p,a[0].value).version==4);break;
    case ID(wl_shm_request_create_pool): {
        assert(e->sender.id==p->shm && p->backing<0 && e->fd_count==1 && a[2].value==SIZE);
        AWRef pool=lookup(p,a[0].value);
        if(pool.id==p->last_pool) {assert(pool.generation!=p->generation);p->reused++;}
        p->last_pool=pool.id;p->generation=pool.generation;
        struct stat st;
        int fd=(int)a[1].value;
        assert(fstat(fd,&st)==0 && st.st_size==SIZE);
        p->backing=fcntl(fd,F_DUPFD_CLOEXEC,0);assert(p->backing>=0);
        break;
    }
    case ID(wl_shm_pool_request_create_buffer):
        assert(e->sender.id==p->last_pool && !a[1].value && a[2].value==WIDTH && a[3].value==HEIGHT &&
               a[4].value==WIDTH*4 && a[5].value==ID(enum_wl_shm_format_xrgb8888));
        p->buffer=lookup(p,a[0].value);break;
    case ID(wl_shm_pool_request_destroy):
        retire(p,e->sender.id);p->pools++;break;
    case ID(wl_surface_request_attach):
        assert(a[0].value==p->buffer.id && a[0].generation==p->buffer.generation &&
               !a[1].value && !a[2].value);
        p->attached=1;break;
    case ID(wl_surface_request_damage_buffer):
        assert(!a[0].value && !a[1].value && a[2].value==WIDTH && a[3].value==HEIGHT);
        p->damaged=1;break;
    case ID(wl_surface_request_frame):
        assert(!p->callback);p->callback=a[0].value;break;
    case ID(wl_surface_request_commit): {
        uint32_t row[SIZE/4];
        ++p->frames;
        assert(p->pools==p->frames && p->attached && p->damaged && p->callback);
        assert(pread(p->backing,row,SIZE,0)==SIZE);
        for(unsigned i=0;i<SIZE/4;i++) assert(row[i]==pixel(p->frames,i));
        one(p,p->callback,ID(wl_callback_event_done),p->frames);
        retire(p,p->callback);
        send_args(p,p->buffer.id,ID(wl_buffer_event_release),NULL,0);
        p->callback=p->attached=p->damaged=0;
        break;
    }
    case ID(wl_buffer_request_destroy):
        assert(e->sender.id==p->buffer.id && !close(p->backing));p->backing=-1;
        retire(p,e->sender.id);p->buffers++;break;
    case ID(wl_surface_request_destroy):
        retire(p,e->sender.id);p->surfaces++;break;
    default: fprintf(stderr,"unsupported request %u\n",e->index);abort();
    }
    return 0;
}

static void pump(Peer *p,AWVisitor visit,uint32_t until_ack) {
    while(!until_ack || p->acks<until_ack) {
        int rc=aws_flush(p->stream);
        if(rc!=AW_AGAIN) OK(rc);
        struct pollfd poller={p->socket,(short)(POLLIN|(rc==AW_AGAIN?POLLOUT:0)),0};
        int ready=poll(&poller,1,10000);
        if(ready<0 && errno==EINTR) continue;
        assert(ready>0 && !(poller.revents&POLLNVAL));
        if(poller.revents&(POLLIN|POLLHUP)) {
            uint32_t seen=0;
            do {
                rc=aws_dispatch(p->stream,32,visit,p,&seen);
            } while(!rc && seen==32 && (!until_ack || p->acks<until_ack));
            if(rc==AW_CLOSED && !until_ack) break;
            if(rc!=AW_AGAIN) OK(rc);
        }
    }
}

static int32_t client_event(void *user,const AWEvent *e) {
    Peer *p=user;
    const AWArg *a=e->args;
    switch(e->index) {
    case ID(wl_registry_event_global):
        if(!strcmp((const char *)a[1].data,"wl_compositor")) {
            assert(a[2].value==5);p->compositor=a[0].value;
        } else {
            assert(!strcmp((const char *)a[1].data,"wl_shm") && a[2].value==1);
            p->shm=a[0].value;
        }
        break;
    case ID(wl_shm_event_format):
        assert(a[0].value==ID(enum_wl_shm_format_xrgb8888));p->formats++;break;
    case ID(wl_callback_event_done):
        if(e->sender.id==3) p->syncs++;
        else {assert(e->sender.id==9 && a[0].value==p->callbacks+1);p->callbacks++;}
        break;
    case ID(wl_display_event_delete_id):
        if(a[0].value==3) p->acks++;else p->deletes++;
        break;
    case ID(wl_buffer_event_release):
        assert(e->sender.id==8);p->releases++;break;
    default: fprintf(stderr,"unsupported event %u\n",e->index);abort();
    }
    return 0;
}
static void roundtrip(Peer *p) {
    one(p,1,ID(wl_display_request_sync),3);
    pump(p,client_event,p->acks+1);
    assert(p->syncs==p->acks);
}
static void bind_global(Peer *p,uint32_t name,const char *iface,uint32_t id,uint32_t version) {
    AWArg a[]={aw_scalar(name),aw_binding((AWBind){id,version,string(iface)})};
    send_args(p,2,ID(wl_registry_request_bind),a,2);
}
static void run_client(Peer *p,unsigned frames) {
    one(p,1,ID(wl_display_request_get_registry),2);
    roundtrip(p);
    assert(p->shm && p->compositor);
    bind_global(p,p->compositor,"wl_compositor",4,4);
    bind_global(p,p->shm,"wl_shm",5,1);
    roundtrip(p);
    assert(p->formats==1);
    one(p,4,ID(wl_compositor_request_create_surface),6);
    for(unsigned i=1;i<=frames;i++) {
        char path[]="aw-pool-XXXXXX";
        int fd=mkstemp(path);
        assert(fd>=0 && !unlink(path));
        uint32_t pixels[SIZE/4];
        for(unsigned k=0;k<SIZE/4;k++) pixels[k]=pixel(i,k);
        assert(write(fd,pixels,SIZE)==SIZE);
        AWArg pool[]={aw_scalar(7),aw_scalar(fd),aw_scalar(SIZE)};
        send_args(p,5,ID(wl_shm_request_create_pool),pool,3);
        close(fd); /* stream retains a duplicate until flush */
        AWArg args[]={aw_scalar(8),aw_scalar(0),aw_scalar(WIDTH),aw_scalar(HEIGHT),
                      aw_scalar(WIDTH*4),aw_scalar(ID(enum_wl_shm_format_xrgb8888))};
        send_args(p,7,ID(wl_shm_pool_request_create_buffer),args,6);
        send_args(p,7,ID(wl_shm_pool_request_destroy),NULL,0);
        AWRef ref=lookup(p,8);
        if(i>1) {assert(ref.generation!=p->buffer.generation);p->reused++;}
        p->buffer=ref;
        AWArg attach[]={aw_reference(ref),aw_scalar(0),aw_scalar(0)};
        send_args(p,6,ID(wl_surface_request_attach),attach,3);
        AWArg damage[]={aw_scalar(0),aw_scalar(0),aw_scalar(WIDTH),aw_scalar(HEIGHT)};
        send_args(p,6,ID(wl_surface_request_damage_buffer),damage,4);
        one(p,6,ID(wl_surface_request_frame),9);
        send_args(p,6,ID(wl_surface_request_commit),NULL,0);
        roundtrip(p);
        assert(p->callbacks==i && p->releases==i);
        send_args(p,8,ID(wl_buffer_request_destroy),NULL,0);
        roundtrip(p);
        assert(p->deletes==i*3);
    }
    send_args(p,6,ID(wl_surface_request_destroy),NULL,0);
    roundtrip(p);
    assert(p->deletes==frames*3+1);
}

int main(int argc,char **argv) {
    if(argc!=5) return 2;
    unsigned frames=atoi(argv[3]),samples=atoi(argv[4]);
    Peer p={.socket=atoi(argv[2]),.backing=-1};
    int client=!strcmp(argv[1],"client");
    assert((client || !strcmp(argv[1],"server")) && p.socket>2 && aw_abi()==1);
    p.conn=aw_open(awp_wayland_schema(),client?AW_CLIENT:AW_SERVER,64);
    assert(p.conn && (p.stream=aws_open(p.conn,p.socket)));
    if(client) run_client(&p,frames);else pump(&p,server_event,0);
    AWStats stats;
    OK(aw_stats(p.conn,&stats));
    if(client) {
        assert(stats.fds_out==frames && !stats.fds_in && p.syncs==3+frames*2);
    } else {
        assert(p.frames==frames && p.pools==frames && p.buffers==frames && p.surfaces==1 &&
               p.syncs==3+frames*2+16+samples && p.backing<0 && stats.fds_in==frames && !stats.fds_out);
    }
    assert(!stats.failed && !stats.retired && !stats.ignored && stats.live==4);
    printf("{\"frames\":%u,\"fds\":%"PRIu64",\"reused\":%u,\"syncs\":%u,"
           "\"received_bytes\":%"PRIu64",\"sent_bytes\":%"PRIu64"}\n",
           client?p.callbacks:p.frames,stats.fds_in+stats.fds_out,p.reused,
           p.syncs,stats.bytes_in,stats.bytes_out);
    aws_close(p.stream);aw_close(p.conn);close(p.socket);
    return 0;
}
