#define _POSIX_C_SOURCE 200809L
#define _DARWIN_C_SOURCE
#include "atransport.h"
#include <assert.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static const ATransportRef key={UINT64_C(0x100000001),UINT64_C(0xfe00000000000008)};
static const uint8_t wire[16]={1,0,0,0,1,0,0,0,8,0,0,0,0,0,0,254};
static int32_t deliver(void *p,uint32_t mode,const uint8_t *message,uint32_t size) {
    assert(mode==ATR_BORROW && size==16 && !memcmp(message,wire,16));
    assert(atr_unbind(p,ATR_DIRECT)==ATR_BUSY && atr_close(p)==ATR_BUSY);
    return 0;
}
static void select_transport(void) {
    uint8_t out[16]={0};
    ATransportRef parsed;
    assert(atr_abi()==ATR_ABI && !strcmp(atr_error(0),"ok"));
    assert(atr_ref_write(key,out,15)==ATR_BOUNDS && !out[0]);
    assert(atr_ref_read(out,16,&parsed)==ATR_FORMAT);
    assert(atr_ref_write(key,out,16)==0 && !memcmp(out,wire,16));
    assert(atr_ref_read(out,15,&parsed)==ATR_FORMAT);
    assert(atr_ref_read(out,16,&parsed)==0 && parsed.id==key.id && parsed.generation==key.generation);

    ATransportOffer all={2047,511,4095,255},peer=all;
    peer.features&=~ATR_SAME_PROCESS;
    ATransportRequest req={1024,64,256,ATR_BUFFER,3,0,0,2000,0};
    ATransportRoute routes[]={
        {.path=ATR_TCP,.mode=ATR_STAGE,.kinds=1,.setup_ns=11,.cost={1,2,3,4,5,6,7,8,9}},
        {.path=ATR_UNIX,.mode=ATR_IMPORT,.kinds=1,.setup_ns=200,.cost={[ATR_SYNC]=10}},
        {.path=ATR_DIRECT,.mode=ATR_BORROW,.kinds=1},
        {.path=ATR_STREAM,.mode=ATR_COMPRESS,.kinds=1,.cost={[ATR_COMPRESSION]=64,[ATR_NETWORK]=1024}}};
    ATransportPlan p;
    assert(atr_compile(&all,&peer,&req,routes,33,&p)==ATR_INVALID);
    assert(!atr_compile(&all,&peer,&req,routes,4,&p));
    assert(!p.index && !p.epoch && p.total_ns==58 && p.amortized_ns==4 && p.energy_nj==9);
    assert(p.cost_ns[ATR_ENERGY]==18 && p.rejected[1]==ATR_R_SLOWER && p.rejected[2]==ATR_R_FEATURE);
    req.uses=20;
    assert(!atr_compile(&all,&peer,&req,routes,4,&p) && p.index==1 && p.total_ns==20 && p.payload_bytes==16);
    req.fixed_path=ATR_STREAM;
    assert(!atr_compile(&all,&peer,&req,routes,4,&p) && p.index==3 && p.total_ns==320 && p.payload_bytes==256);
    assert(p.rejected[1]==ATR_R_FIXED);
    req.fixed_path=ATR_TCP;
    routes[0].mode=ATR_MAP;
    assert(atr_compile(&all,&peer,&req,routes,4,&p)==ATR_UNAVAILABLE && p.rejected[0]==ATR_R_FEATURE);
    routes[0].mode=ATR_PARTIAL; routes[0].limit=63;
    assert(atr_compile(&all,&peer,&req,routes,1,&p)==ATR_UNAVAILABLE && p.rejected[0]==ATR_R_SIZE);
    routes[0].limit=64;
    assert(!atr_compile(&all,&peer,&req,routes,1,&p) && p.payload_bytes==64);
    routes[0].setup_ns=UINT64_MAX; req.uses=1;
    assert(atr_compile(&all,&peer,&req,routes,1,&p)==ATR_UNAVAILABLE && p.rejected[0]==ATR_R_COST);

    ATransport *c=NULL;
    assert(!atr_open(1,&c));
    req.fixed_path=ATR_DIRECT;
    assert(atr_select(c,&all,&all,&req,routes,4,&p)==ATR_UNAVAILABLE && p.rejected[2]==ATR_R_UNBOUND);
    ATransportChannel local={ATR_DIRECT,ATR_BIT(ATR_BORROW),1,ATR_SAME_PROCESS,c,deliver};
    assert(!atr_bind(c,&local));
    assert(!atr_select(c,&all,&all,&req,routes,4,&p) && p.index==2 && p.epoch);
    assert(!atr_send(c,&p,wire,16));
    assert(!atr_unbind(c,ATR_DIRECT) && atr_send(c,&p,wire,16)==ATR_STALE);
    assert(!atr_close(c));
}
static void retire(void *p) { (*(unsigned *)p)++; }
static void lifecycle(void) {
    ATransport *c=NULL;
    uint8_t bytes[128]="0123456789";
    ATransportDesc d={key,128,7,ATR_BUFFER,3,1,0},readback;
    ATransportView v,w;
    unsigned released=0;
    assert(atr_open(65537,&c)==ATR_INVALID && !c);
    assert(!atr_open(1,&c) && !atr_attach(c,&d,bytes,retire,&released));
    assert(atr_attach(c,&d,bytes,retire,&released)==ATR_STALE);
    assert(atr_signal(c,key,8)==ATR_INVALID && !atr_signal(c,key,6));
    assert(atr_acquire(c,key,1,3,&v)==ATR_WAIT && atr_close(c)==ATR_BUSY);
    assert(!atr_signal(c,key,7) && atr_acquire(c,key,2,3,&v)==ATR_DENIED);
    assert(!atr_acquire(c,key,1,3,&v) && atr_acquire(c,key,1,3,&w)==ATR_BUSY);
    assert(atr_copy(c,&v,UINT64_MAX,&v,1,8)==ATR_BOUNDS);
    assert(!atr_copy(c,&v,0,&v,1,8) && !memcmp(bytes,"0012345679",10));
    w=v; w.bytes++;
    assert(atr_release(c,&w,2,0)==ATR_STALE && atr_release(c,&v,2,6)==ATR_INVALID);
    assert(!atr_release(c,&v,2,0) && atr_release(c,&v,2,0)==ATR_STALE);
    assert(!atr_acquire(c,key,2,1,&w) && atr_copy(c,&w,1,&w,0,8)==ATR_DENIED);
    assert(atr_revoke(c,key)==ATR_DEFERRED && atr_lookup(c,key,&readback)==ATR_STALE);
    assert(!atr_release(c,&w,2,9) && atr_close(c)==ATR_BUSY && !released);
    assert(!atr_signal(c,key,9) && released==1);
    assert(atr_attach(c,&d,bytes,retire,&released)==ATR_STALE);
    d.ref.id++; assert(atr_attach(c,&d,bytes,retire,&released)==ATR_LIMIT);
    d.ref.id--; d.ref.generation++; d.ready=0;
    assert(!atr_attach(c,&d,bytes,retire,&released));
    ATransportStats stats;
    assert(!atr_stats(c,&stats) && stats.copied_bytes==8 && stats.reclaimed==1 &&
           stats.live==1 && stats.deferred==1 && stats.pinned==0);
    assert(!atr_close(c) && released==2);
}
static int open_count(void) {
    int n=0;
    for (int i=0;i<1024;i++) if (fcntl(i,F_GETFD)>=0) n++;
    return n;
}
static void extra_rights(int sock,int fd,unsigned count) {
    union { struct cmsghdr h; uint8_t data[CMSG_SPACE(12*sizeof(int))]; } control={0};
    struct iovec io={(void *)wire,16};
    struct msghdr m={.msg_iov=&io,.msg_iovlen=1,.msg_control=control.data,
                     .msg_controllen=CMSG_SPACE(count*sizeof(int))};
    struct cmsghdr *h=CMSG_FIRSTHDR(&m);
    h->cmsg_type=SCM_RIGHTS; h->cmsg_level=SOL_SOCKET; h->cmsg_len=CMSG_LEN(count*sizeof(int));
    for (unsigned i=0;i<count;i++) memcpy((uint8_t *)CMSG_DATA(h)+i*sizeof fd,&fd,sizeof fd);
    assert(sendmsg(sock,&m,0)==16);
}
static void rights(void) {
    int count=open_count(),pair[2],fd;
    ATransport *sender,*receiver;
    ATransportDesc d={key,65536,0,ATR_BUFFER,7,1,0};
    assert(!socketpair(AF_UNIX,SOCK_DGRAM,0,pair));
    assert(!fcntl(pair[1],F_SETFL,O_NONBLOCK));
    assert(!atr_open(2,&sender) && !atr_open(2,&receiver));
    assert(!atr_create(sender,&d) && !atr_export_fd(sender,key,&fd));
    assert(fcntl(fd,F_GETFD)&FD_CLOEXEC);
    d.rights=ATR_READ;
    assert(atr_import_fd(receiver,&d,pair[0])==ATR_FORMAT);
    assert(atr_receive_fd(receiver,pair[1],&d)==ATR_AGAIN);
    assert(send(pair[0],wire,16,0)==16 && atr_receive_fd(receiver,pair[1],&d)==ATR_FORMAT);
    for (unsigned i=2;i<=12;i+=10) {
        extra_rights(pair[0],fd,i);
        assert(atr_receive_fd(receiver,pair[1],&d)==ATR_FORMAT);
    }
    d.ref.generation++;
    assert(!atr_send_fd(sender,pair[0],key) && atr_receive_fd(receiver,pair[1],&d)==ATR_STALE);
    d.ref=key; d.bytes*=2;
    assert(!atr_send_fd(sender,pair[0],key) && atr_receive_fd(receiver,pair[1],&d)==ATR_BOUNDS);
    d.bytes/=2;
    assert(!atr_send_fd(sender,pair[0],key) && !atr_receive_fd(receiver,pair[1],&d));
    assert(atr_export_fd(receiver,key,&pair[1])==ATR_DENIED);
    ATransportView v;
    assert(atr_acquire(receiver,key,1,ATR_WRITE,&v)==ATR_DENIED);
    assert(!atr_acquire(receiver,key,1,ATR_READ,&v) && !v.data[0]);
    assert(!atr_release(receiver,&v,1,0));
    assert(!atr_close(sender) && !atr_close(receiver));
    close(fd);close(pair[0]);close(pair[1]);
    assert(open_count()==count);
}
int main(void) {
    select_transport();
    lifecycle();
    rights();
    puts("transport checks passed");
    return 0;
}
