/* Two independent socket pairs. One end uses only the system library and
 * its stock headers. The opposite end uses the generated protocol and the
 * Aether runtime. This headless fixture makes no physical display claims. */
#define _GNU_SOURCE
#include "protocol.h"
#include "awayland_io.h"
#include "atransport.h"
#include "asurface.h"
#include <assert.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

#define ID(name) AWP_wayland_##name
#define CHECK(expr) do {int rc_=(expr);if(rc_) {fprintf(stderr,"line %d: %s -> %d\n",__LINE__,#expr,rc_);abort();}} while(0)
enum { WIDTH=64, HEIGHT=32, SIZE=WIDTH*HEIGHT*4, TOTAL=64 };
extern int reference_client(int);
extern int reference_server(int);
struct endpoint {
    int fd;
    AWConnection *c;
    AWStream *io;
    ATransport *transport;
    ASurfaceRuntime *surfaces;
    ASurfaceRef window,buffer;
    ATransportRef pool;
    uint32_t commits,done,formats,shm,globals,acked,callbacks,releases;
};

static void issue(struct endpoint *x,uint32_t from,uint32_t index,AWArg *a,uint32_t count) {
    AWRef r;
    CHECK(aw_lookup(x->c,from,&r));
    CHECK(aws_send(x->io,awp_wayland_schema(),index,&r,a,count));
}
static void one(struct endpoint *x,uint32_t from,uint32_t index,uint32_t value) {
    AWArg a=aw_scalar(value);
    issue(x,from,index,&a,1);
}
static void acknowledge(struct endpoint *x,uint32_t id) {
    one(x,1,ID(wl_display_event_delete_id),id);
}
static AWBytes name_of(const char *s) {
    return (AWBytes){(const uint8_t *)s,(uint32_t)strlen(s)};
}
static void announce(struct endpoint *x,uint32_t registry,uint32_t name,const char *s,uint32_t version) {
    AWArg a[]={aw_scalar(name),aw_slice(name_of(s)),aw_scalar(version)};
    issue(x,registry,ID(wl_registry_event_global),a,3);
}
static void handle_commit(struct endpoint *x) {
    ASurfaceReceipt receipt;
    CHECK(asurf_commit(x->surfaces,&x->window,&receipt));
    ASurfaceFrame f;
    CHECK(asurf_frame(x->surfaces,receipt.ticket,&f));
    assert(f.ready && f.buffer.id==x->buffer.id && f.callback_count==1);
    assert(f.damage.count==1 || f.damage.full);
    ATransportView v;
    CHECK(atr_acquire(x->transport,x->pool,1,ATR_READ,&v));
    ++x->commits;
    assert(v.bytes==SIZE);
    const uint32_t *image=(const uint32_t *)v.data;
    for (uint32_t k=0;k<WIDTH*HEIGHT;k++)
        assert(image[k]==(0xff000000u|(x->commits<<16)|k));
    CHECK(atr_release(x->transport,&v,1,0));
    CHECK(asurf_present(x->surfaces,receipt.transaction,(uint64_t)x->commits*1000000));
    ASurfaceCallbacks batch;
    CHECK(asurf_callbacks(x->surfaces,receipt.ticket,&batch));
    assert(batch.count==1);
    one(x,(uint32_t)batch.ids[0],ID(wl_callback_event_done),x->commits);
    acknowledge(x,(uint32_t)batch.ids[0]);x->callbacks++;
    CHECK(asurf_complete(x->surfaces,receipt.ticket));
    ASurfaceRelease released;
    CHECK(asurf_release(x->surfaces,receipt.ticket,&released));
    assert(released.emit && released.buffer.id==x->buffer.id);
    issue(x,(uint32_t)released.buffer.id,ID(wl_buffer_event_release),NULL,0);
    x->releases++;
    CHECK(asurf_retire(x->surfaces,receipt.ticket));
}

static int32_t server_message(void *opaque,const AWEvent *e) {
    struct endpoint *x=opaque;
    const AWArg *a=e->args;
    switch(e->index) {
    case ID(wl_display_request_get_registry):
        announce(x,a[0].value,41,"wl_compositor",4);
        announce(x,a[0].value,42,"wl_shm",1);
        break;
    case ID(wl_registry_request_bind):
        assert((a[0].value==41 && !strcmp((const char *)a[1].data,"wl_compositor") && a[1].version==4) ||
               (a[0].value==42 && !strcmp((const char *)a[1].data,"wl_shm") && a[1].version==1));
        if (a[0].value==42) one(x,a[1].value,ID(wl_shm_event_format),ID(enum_wl_shm_format_xrgb8888));
        break;
    case ID(wl_display_request_sync):
        one(x,a[0].value,ID(wl_callback_event_done),++x->done);
        acknowledge(x,a[0].value);break;
    case ID(wl_compositor_request_create_surface): {
        CHECK(asurf_create(x->surfaces,a[0].value,ASURF_WAYLAND,NULL,0,&x->window));
        ASurfaceState state;
        CHECK(asurf_get_state(x->surfaces,&x->window,ASURF_PENDING,&state));
        state.logical_width=state.physical_width=WIDTH;
        state.logical_height=state.physical_height=HEIGHT;
        state.geometry=(ASurfaceRect){0,0,WIDTH,HEIGHT};
        CHECK(asurf_state(x->surfaces,&x->window,&state));
        break;
    }
    case ID(wl_shm_request_create_pool): {
        int fd=(int)a[1].value;
        int seals=fcntl(fd,F_GET_SEALS);
        assert(a[2].value==SIZE && seals>=0 && (seals&F_SEAL_SHRINK));
        x->pool=(ATransportRef){a[0].value,a[0].generation};
        ATransportDesc d={.ref=x->pool,.bytes=SIZE,.kind=ATR_FD,.rights=ATR_READ,.owner=1};
        CHECK(atr_import_fd(x->transport,&d,fd));break;
    }
    case ID(wl_shm_pool_request_create_buffer):
        assert(x->pool.id==e->sender.id && !a[1].value && a[2].value==WIDTH && a[3].value==HEIGHT &&
               a[4].value==WIDTH*4 && a[5].value==ID(enum_wl_shm_format_xrgb8888));
        x->buffer=(ASurfaceRef){a[0].value,a[0].generation};break;
    case ID(wl_shm_pool_request_destroy):
        /* Keep the backing through the final wl_buffer, not the pool proxy. */
        acknowledge(x,e->sender.id);break;
    case ID(wl_surface_request_attach):
        assert(a[0].value==x->buffer.id && a[0].generation==x->buffer.generation && !a[1].value && !a[2].value);
        CHECK(asurf_attach(x->surfaces,&x->window,&x->buffer,0));break;
    case ID(wl_surface_request_damage_buffer): {
        ASurfaceRect rect={(int32_t)a[0].value,(int32_t)a[1].value,a[2].value,a[3].value};
        CHECK(asurf_damage(x->surfaces,&x->window,&rect,ASURF_PHYSICAL));break;
    }
    case ID(wl_surface_request_frame):
        CHECK(asurf_request_frame(x->surfaces,&x->window,a[0].value));break;
    case ID(wl_surface_request_commit):
        handle_commit(x);break;
    case ID(wl_surface_request_destroy):
        CHECK(asurf_destroy(x->surfaces,&x->window));acknowledge(x,e->sender.id);break;
    case ID(wl_buffer_request_destroy):
        CHECK(atr_revoke(x->transport,x->pool));acknowledge(x,e->sender.id);break;
    default: fprintf(stderr,"unexpected request %s\n",e->message->name);abort();
    }
    return 0;
}
static int32_t client_event(void *opaque,const AWEvent *e) {
    struct endpoint *x=opaque;
    switch (e->index) {
    case ID(wl_registry_event_global):
        if (!strcmp((const char *)e->args[1].data,"wl_shm")) {
            x->shm=e->args[0].value;assert(e->args[2].value>=1);
        }
        x->globals++;break;
    case ID(wl_shm_event_format):x->formats++;break;
    case ID(wl_callback_event_done):x->done++;break;
    case ID(wl_display_event_delete_id):x->acked++;break;
    default: fprintf(stderr,"unexpected event %s\n",e->message->name);abort();
    }
    return 0;
}
static void pump(struct endpoint *x,AWVisitor receive,unsigned count) {
    while (!count || x->acked<count) {
        int rc=aws_flush(x->io);
        assert(rc==AW_OK || rc==AW_AGAIN);
        struct pollfd poller={x->fd,(short)(POLLIN|(rc==AW_AGAIN?POLLOUT:0)),0};
        assert(poll(&poller,1,5000)>0);
        if (poller.revents&(POLLIN|POLLHUP)) {
            uint32_t n=0;
            do {
                rc=aws_dispatch(x->io,16,receive,x,&n);
            } while (rc==AW_OK && n==16 && (!count || x->acked<count));
            if (rc==AW_CLOSED && !count) break;
            if (rc!=AW_AGAIN) CHECK(rc);
        }
    }
}
static void exchange(int client) {
    int fds[2];assert(!socketpair(AF_UNIX,SOCK_STREAM,0,fds));
    pid_t pid=fork();assert(pid>=0);
    if (!pid) {
        close(fds[0]);alarm(30);
        _exit(client?reference_server(fds[1]):reference_client(fds[1]));
    }
    close(fds[1]);
    struct endpoint x={.fd=fds[0]};
    x.c=aw_open(awp_wayland_schema(),client?AW_CLIENT:AW_SERVER,64);
    assert(x.c);
    x.io=aws_open(x.c,x.fd);assert(x.io);
    if (client) {
        one(&x,1,ID(wl_display_request_get_registry),2);
        one(&x,1,ID(wl_display_request_sync),3);
        pump(&x,client_event,1);
        assert(x.done==1 && x.shm && x.globals);
        AWBind bind={3,1,name_of("wl_shm")}; /* reuse only after ACK */
        AWArg args[]={aw_scalar(x.shm),aw_binding(bind)};
        issue(&x,2,ID(wl_registry_request_bind),args,2);
        int mem=memfd_create("wl",MFD_CLOEXEC);
        assert(mem>=0 && !ftruncate(mem,SIZE));
        AWArg pool[]={aw_scalar(4),aw_scalar((uint32_t)mem),aw_scalar(SIZE)};
        issue(&x,3,ID(wl_shm_request_create_pool),pool,3);close(mem);
        AWArg buffer[]={aw_scalar(5),aw_scalar(0),aw_scalar(WIDTH),aw_scalar(HEIGHT),
                        aw_scalar(WIDTH*4),aw_scalar(ID(enum_wl_shm_format_xrgb8888))};
        issue(&x,4,ID(wl_shm_pool_request_create_buffer),buffer,6);
        issue(&x,4,ID(wl_shm_pool_request_destroy),NULL,0);
        issue(&x,5,ID(wl_buffer_request_destroy),NULL,0);
        one(&x,1,ID(wl_display_request_sync),6);
        pump(&x,client_event,4);
        assert(x.done==2 && x.formats>=2 && x.acked==4);
    } else {
        x.surfaces=asurf_new(4,4,4);assert(x.surfaces);
        CHECK(atr_open(4,&x.transport));
        pump(&x,server_message,0);
        assert(x.commits==TOTAL && x.callbacks==TOTAL && x.releases==TOTAL && x.done==2);
        ATransportStats ts;
        CHECK(atr_stats(x.transport,&ts));
        assert(ts.maps==1 && ts.copied_bytes==0 && !ts.live && !ts.pinned);
        CHECK(atr_close(x.transport));CHECK(asurf_drop(x.surfaces));
    }
    AWStats stats;
    CHECK(aw_stats(x.c,&stats));
    assert(!stats.retired && !stats.failed && !stats.ignored);
    assert(client ? (stats.fds_out==1 && stats.fds_in==0) : (stats.fds_in==1 && stats.fds_out==0));
    aws_close(x.io);aw_close(x.c);close(x.fd);
    int status=-1;
    assert(waitpid(pid,&status,0)==pid && WIFEXITED(status) && !WEXITSTATUS(status));
    printf("{\"aether\":\"%s\",\"sent\":%llu,\"received\":%llu,\"callbacks\":%u,\"releases\":%u,"
           "\"shm_formats\":%u,\"pixels\":%u,\"synchronizations\":%u,\"fd_transfers\":1}\n",
           client?"client":"server",(unsigned long long)stats.sent,(unsigned long long)stats.received,
           x.callbacks,x.releases,x.formats,x.commits*WIDTH*HEIGHT,x.done);
    fflush(stdout);
}
int main(void) {
    alarm(60);
    exchange(0);exchange(1);
    return 0;
}
