// APR1 conformance, local endpoints and a two-process SPSC replay.
#define _DEFAULT_SOURCE
#define _DARWIN_C_SOURCE
#include "protocol.h"
#include <arpa/inet.h>
#include <errno.h>
#include <inttypes.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CHECK(e) do { if (!(e)) { fprintf(stderr,"protocol:%d %s\n",__LINE__,#e); exit(1); } } while (0)
#define OK(e) do { int32_t rc_=(e); if (rc_) { fprintf(stderr,"protocol:%d %s -> %d %s\n", \
                 __LINE__,#e,rc_,ap_error(rc_)); exit(1); } } while (0)
enum { CAP=512, COUNT=20000 };
static uint64_t nanos(void) {
    struct timespec t;
    CHECK(!clock_gettime(CLOCK_MONOTONIC,&t));
    return (uint64_t)t.tv_sec*1000000000u+(uint64_t)t.tv_nsec;
}

static void negotiation(void) {
    APProfile host=ap_guest_profile(),peer=host,p;
    uint8_t offer[AP_OFFER_BYTES];
    peer.version=1;
    peer.features=AP_guest_feature_launch;
    peer.limit=1024;
    OK(ap_offer_write(&peer,offer,sizeof offer));
    CHECK(!memcmp(offer,"APO1",4));
    OK(ap_offer_read(offer,sizeof offer,&peer));
    OK(ap_negotiate(&host,&peer,&p));
    CHECK(p.first==1 && p.version==1 && p.features==2 && p.limit==1024);
    unsigned n;
    CHECK(ap_measure(&p,ap_guest_spec_audio_buffer(),0,&n)==AP_VERSION);
    CHECK(ap_measure(&p,ap_guest_spec_clipboard(),0,&n)==AP_FEATURE);
    CHECK(ap_measure(&p,ap_guest_spec_application_launch(),1000,&n)==AP_BOUNDS);
    APProfile saved=p;
    host.required=AP_guest_feature_audio;
    CHECK(ap_negotiate(&host,&peer,&p)==AP_FEATURE && !memcmp(&saved,&p,sizeof p));
    host.required=0;host.first=2;
    CHECK(ap_negotiate(&host,&peer,&p)==AP_VERSION);
    peer.limit=63;
    CHECK(ap_negotiate(&host,&peer,&p)==AP_BOUNDS);
    peer.limit=1024;
    ++peer.protocol;
    CHECK(ap_negotiate(&host,&peer,&p)==AP_TYPE);
    offer[20]=1;
    CHECK(ap_offer_read(offer,sizeof offer,&p)==AP_FORMAT);
    CHECK(ap_offer_read(offer,4,&p)==AP_BOUNDS);
    uint64_t h=ap_handle(17,5);
    CHECK(h==((UINT64_C(5)<<32)|17) && !ap_handle(0,5) && !ap_handle(17,0));
    OK(ap_resolve(h,17,5,7,3));
    CHECK(ap_resolve(h,17,6,7,3)==AP_HANDLE);
    CHECK(ap_resolve(h,17,5,1,3)==AP_ACCESS);
    const uint32_t order[]={AP_RING,AP_QUIC,AP_TCP};
    CHECK(ap_choose(0xfe,1u<<AP_TCP,order,3)==AP_TCP);
    CHECK(ap_choose(0xfe,0xfe,order,3)==AP_RING && ap_choose(0xfe,0,order,3)==0);
}

static unsigned all_types(void) {
    APProfile p=ap_guest_profile();
    unsigned checked=0;
    for (p.version=1;p.version<=3;p.version++) {
        for (uint32_t id=1;id<=10;id++) {
            const APMessage *m=ap_guest_message(id);
            CHECK(m);
            if (p.version<m->since) continue;
            uint8_t src[CAP],restored[CAP],expect[CAP]={0},tail[]={0,0xff,0x80,0};
            _Alignas(8) uint8_t packet[CAP+1];
            memset(src,0x19,sizeof src);
            memset(restored,0xcf,sizeof restored);
            for (uint32_t j=0;j<m->count;j++) {
                const APField *field=&m->fields[j];
                if (field->since<=p.version)
                    memcpy(expect+field->offset,src+field->offset,field->width);
            }
            uint32_t n,len=m->max_tail?sizeof tail:0;
            APMeta meta={.correlation=73};
            APFrame f;
            // Byte codecs must work with unaligned frames.
            OK(ap_pack(&p,m,&meta,src,tail,len,packet+1,CAP,&n));
            OK(ap_unpack(&p,m,packet+1,n,restored,&f));
            CHECK(!memcmp(expect,restored,m->size) && f.tail_bytes==len && !memcmp(tail,f.tail,len));
            CHECK(f.total==n && f.id==id && f.version==p.version && f.kind==m->kind);
            CHECK(ap_borrow(&p,m,packet+1,n,3,7,7,&f)==AP_ACCESS);
            ++checked;
        }
    }
    return checked;
}

static void malformed(void) {
    APProfile p=ap_guest_profile();
    APMeta meta={0};
    _Alignas(8) uint8_t data[CAP];
    memset(data,0x3a,sizeof data);
    ap_guest_msg_window_event v={ap_handle(2,3),11,-71,901,2160,1080,123456,17},out;
    const APMessage *spec=ap_guest_spec_window_event();
    APFrame f;
    uint32_t n=9;
    CHECK(ap_guest_encode_window_event(&p,&meta,&v,NULL,0,data,20,&n)==AP_BOUNDS);
    v.f_window=0;
    CHECK(ap_guest_encode_window_event(&p,&meta,&v,NULL,0,data,CAP,&n)==AP_HANDLE);
    CHECK(n==9 && data[0]==0x3a);
    v.f_window=ap_handle(2,3);
    OK(ap_guest_encode_window_event(&p,&meta,&v,NULL,0,data,CAP,&n));
    CHECK(n==104 && data[84]==0 && data[100]==0);
    OK(ap_borrow(&p,spec,data,n,AP_READ|AP_STABLE,8,8,&f));
    CHECK(f.fixed==data+AP_HEADER_BYTES && f.total==n);
    CHECK(ap_borrow(&p,spec,data,n,AP_READ,8,8,&f)==AP_ACCESS);
    CHECK(ap_borrow(&p,spec,data,n,3,8,9,&f)==AP_ACCESS);
    CHECK(ap_unpack(&p,spec,data,n,data,&f)==AP_ALIAS);
    CHECK(ap_inspect(data,n-1,&f)==AP_TRUNCATED);
    CHECK(ap_inspect(data,n+1,&f)==AP_FORMAT);
    const struct { uint32_t offset; uint8_t value; int32_t code; } bad[]={
        {0,0,AP_FORMAT},{8,0,AP_TYPE},{12,1,AP_VERSION},{14,1,AP_FORMAT},{15,2,AP_FORMAT},
        {16,99,AP_TYPE},{20,255,AP_FORMAT},{24,1,AP_FEATURE},{48,1,AP_FORMAT},
        {52,1,AP_FORMAT},{56,0,AP_HANDLE},{84,1,AP_FORMAT},{100,1,AP_FORMAT}
    };
    for (unsigned i=0;i<sizeof bad/sizeof bad[0];i++) {
        uint8_t *b=&data[bad[i].offset],old=*b;
        *b=bad[i].value;
        memset(&out,0x5b,sizeof out);
        int rc=ap_guest_decode_window_event(&p,data,n,&out,&f);
        CHECK(rc==bad[i].code && out.f_width==0x5b5b5b5bu);
        *b=old;
    }
    p.version=1;
    OK(ap_guest_encode_window_event(&p,&meta,&v,NULL,0,data,CAP,&n));
    CHECK(n==88 && ap_borrow(&p,spec,data,n,3,7,7,&f)==AP_VERSION);
    OK(ap_guest_decode_window_event(&p,data,n,&out,&f));
    CHECK(!out.f_time_ns && !out.f_scale_q16 && out.f_x==-71);
}

static void framing(void) {
    APProfile p=ap_guest_profile();
    APMeta m={.correlation=101};
    ap_guest_msg_clipboard clip={1,2},v;
    uint8_t bytes[2*CAP],storage[CAP],chunk[]={0,1,255,77};
    uint32_t n,k,used=0;
    OK(ap_guest_encode_clipboard(&p,&m,&clip,chunk,sizeof chunk,bytes,CAP,&n));
    m.sequence=1;m.flags=AP_FINAL;
    OK(ap_guest_encode_clipboard(&p,&m,&clip,chunk,sizeof chunk,bytes+n,CAP,&k));
    APReader r;
    OK(ap_reader_init(&r,storage,sizeof storage));
    CHECK(ap_reader_finish(&r)==AP_CLOSED);
    CHECK(ap_feed(&r,bytes,3,&used)==AP_MORE && used==3 && ap_reader_finish(&r)==AP_TRUNCATED);
    OK(ap_feed(&r,bytes+3,n+k-3,&used));
    CHECK(used==n-3 && r.used==n && !memcmp(r.data,bytes,n));
    APFrame f;
    OK(ap_guest_decode_clipboard(&p,r.data,r.used,&v,&f));
    APStream stream={0};
    OK(ap_stream_accept(&stream,&f,8));
    CHECK(ap_stream_accept(&stream,&f,8)==AP_ORDER);
    ap_reader_reset(&r);
    for (uint32_t i=0;i<k;i++) {
        CHECK(ap_feed(&r,bytes+n+i,1,&used)==(i+1<k?AP_MORE:AP_OK) && used==1);
    }
    OK(ap_guest_decode_clipboard(&p,r.data,r.used,&v,&f));
    ++f.meta.correlation;
    CHECK(ap_stream_accept(&stream,&f,8)==AP_ORDER);
    --f.meta.correlation;
    CHECK(ap_stream_accept(&stream,&f,7)==AP_BOUNDS && stream.next==1);
    OK(ap_stream_accept(&stream,&f,8));
    CHECK(stream.finished && stream.bytes==8 && ap_stream_accept(&stream,&f,8)==AP_ORDER);
    ap_reader_reset(&r);
    memset(bytes+4,255,4);
    CHECK(ap_feed(&r,bytes,n,&used)==AP_FORMAT && used==8);
    CHECK(ap_feed(&r,bytes,n,&used)==AP_FORMAT && !used);
}

typedef struct { uint8_t data[CAP]; uint32_t len, pos, calls; } Partial;
static int64_t partial_send(void *user,const uint8_t *data,uint32_t n) {
    Partial *p=user;
    if (++p->calls%4==0) return -2;
    if (n>5) n=5;
    if (n>sizeof p->data-p->len) return -1;
    memcpy(p->data+p->len,data,n);
    p->len+=n;
    return n;
}
static int64_t partial_read(void *user,uint8_t *dst,uint32_t n) {
    Partial *p=user;
    if (p->pos==p->len) return 0;
    if (++p->calls%3==0) return -2;
    if (n>3) n=3;
    if (n>p->len-p->pos) n=p->len-p->pos;
    memcpy(dst,p->data+p->pos,n);
    p->pos+=n;
    return n;
}
static void callbacks(uint32_t kind) {
    Partial p={0};
    APTransport t;
    OK(ap_transport_init(&t,kind,&p,partial_read,partial_send));
    uint8_t bytes[CAP],dst[CAP];
    APProfile session=ap_guest_profile();
    APMeta m={.correlation=77};
    ap_guest_msg_application_launch request={1,5};
    const uint8_t app[]="reference-app";
    uint32_t n=0,sent=0;
    OK(ap_guest_encode_application_launch(&session,&m,&request,app,sizeof app,bytes,CAP,&n));
    int rc;
    unsigned retries=0;
    while ((rc=ap_send_frame(&t,bytes,n,&sent))==AP_AGAIN) retries++;
    CHECK(!rc && sent==n && retries && p.len==n);
    APReader r;
    OK(ap_reader_init(&r,dst,sizeof dst));
    retries=0;
    while ((rc=ap_receive_frame(&t,&r))==AP_AGAIN) retries++;
    CHECK(!rc && retries && r.used==n && !memcmp(bytes,dst,n));
    ap_reader_reset(&r);
    CHECK(ap_receive_frame(&t,&r)==AP_CLOSED);
    p.pos=0;p.len--;
    while ((rc=ap_receive_frame(&t,&r))==AP_AGAIN) {}
    CHECK(rc==AP_TRUNCATED);
}
static void paired(int fds[2],uint32_t kind) {
    APTransport client,server;
    CHECK(ap_socket_transport(&client,kind==AP_UNIX?AP_TCP:AP_UNIX,fds[0])==AP_TYPE);
    OK(ap_socket_transport(&client,kind,fds[0]));
    OK(ap_socket_transport(&server,kind,fds[1]));
    APProfile session=ap_guest_profile();
    APMeta meta={.correlation=UINT64_C(0x104228ff23750003)};
    uint8_t request[CAP],response[CAP],a[CAP],b[CAP];
    const uint8_t app[]="demo-only";
    ap_guest_msg_application_launch start={3,7},got;
    uint32_t n=0,sent=0;
    OK(ap_guest_encode_application_launch(&session,&meta,&start,app,sizeof app,request,CAP,&n));
    OK(ap_send_frame(&client,request,n,&sent));
    APReader rx;
    OK(ap_reader_init(&rx,a,sizeof a));
    OK(ap_receive_frame(&server,&rx));
    APFrame req,res;
    OK(ap_guest_decode_application_launch(&session,rx.data,rx.used,&got,&req));
    CHECK(req.tail_bytes==sizeof app && !memcmp(req.tail,app,sizeof app) && got.f_profile==7);
    // No process is started. A denied request is an ordinary protocol response.
    ap_guest_msg_launch_result reply={0,250},result;
    meta=req.meta;
    meta.status=AP_guest_error_denied;
    sent=0;
    OK(ap_guest_encode_launch_result(&session,&meta,&reply,NULL,0,response,CAP,&n));
    OK(ap_send_frame(&server,response,n,&sent));
    OK(ap_reader_init(&rx,b,sizeof b));
    OK(ap_receive_frame(&client,&rx));
    OK(ap_guest_decode_launch_result(&session,rx.data,rx.used,&result,&res));
    OK(ap_match(&req,&res));
    CHECK(!strcmp(ap_guest_error_name(res.meta.status),"denied") && result.f_elapsed_ns==250);
    ++res.meta.correlation;
    CHECK(ap_match(&req,&res)==AP_ORDER);
    close(fds[1]);
    ap_reader_reset(&rx);
    CHECK(ap_receive_frame(&client,&rx)==AP_CLOSED);
    close(fds[0]);
}
static void endpoints(void) {
    int fds[2];
    CHECK(!socketpair(AF_UNIX,SOCK_STREAM,0,fds));
    paired(fds,AP_UNIX);
    int listener=socket(AF_INET,SOCK_STREAM,0);
    CHECK(listener>=0);
    struct sockaddr_in addr={0};
    addr.sin_family=AF_INET;
    addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    socklen_t len=sizeof addr;
    CHECK(!bind(listener,(struct sockaddr *)&addr,len) && !listen(listener,1));
    CHECK(!getsockname(listener,(struct sockaddr *)&addr,&len));
    fds[0]=socket(AF_INET,SOCK_STREAM,0);
    CHECK(fds[0]>=0 && !connect(fds[0],(struct sockaddr *)&addr,len));
    fds[1]=accept(listener,NULL,NULL);
    CHECK(fds[1]>=0);
    close(listener);
    paired(fds,AP_TCP);
}

static void ring_guards(void) {
    _Alignas(64) uint8_t map[320];
    CHECK(ap_ring_bytes(1,96)==sizeof map && !ap_ring_bytes(0,96));
    CHECK(ap_ring_init(map+1,sizeof map-1,1,96)==AP_INVALID);
    OK(ap_ring_init(map,sizeof map,1,96));
    APRing producer,consumer;
    APSpan slot,copy;
    OK(ap_ring_open(map,sizeof map,AP_PRODUCER,&producer));
    OK(ap_ring_open(map,sizeof map,AP_CONSUMER,&consumer));
    CHECK(ap_acquire(&consumer,&slot)==AP_EMPTY);
    OK(ap_reserve(&producer,&slot));
    CHECK(ap_reserve(&producer,&copy)==AP_BUSY);
    OK(ap_release(&producer,slot.ticket));
    CHECK(ap_release(&producer,slot.ticket)==AP_ORDER);
    OK(ap_reserve(&producer,&copy));
    CHECK(ap_publish(&producer,slot.ticket,0)==AP_ORDER);
    CHECK(ap_publish(&producer,copy.ticket,97)==AP_BOUNDS);
    APProfile p=ap_guest_profile();
    APMeta meta={.correlation=77,.flags=AP_FINAL};
    ap_guest_msg_clipboard msg={7,3};
    uint32_t n=0;
    OK(ap_measure(&p,ap_guest_spec_clipboard(),5,&n));
    uint8_t *tail=copy.data+n-5;
    memcpy(tail,"hello",5);
    OK(ap_guest_encode_clipboard(&p,&meta,&msg,tail,5,copy.data,copy.capacity,&n));
    OK(ap_publish(&producer,copy.ticket,n));
    CHECK(ap_reserve(&producer,&slot)==AP_AGAIN);
    OK(ap_acquire(&consumer,&slot));
    CHECK(ap_reserve(&producer,&copy)==AP_AGAIN);
    APFrame f;
    OK(ap_borrow(&p,ap_guest_spec_clipboard(),slot.data,slot.len,3,slot.ticket,slot.ticket,&f));
    CHECK(f.tail==tail && !memcmp(f.tail,"hello",5));
    CHECK(ap_release(&consumer,slot.ticket+1)==AP_ORDER);
    OK(ap_release(&consumer,slot.ticket));
    OK(ap_reserve(&producer,&slot));
    OK(ap_publish(&producer,slot.ticket,n));
    map[192]=0; // Corrupt a published slot while no consumer is active.
    CHECK(ap_acquire(&consumer,&slot)==AP_FORMAT && ap_acquire(&consumer,&slot)==AP_EMPTY);
}

static uint64_t shared_ring(void) {
    const uint64_t bytes=ap_ring_bytes(16,128);
    void *map=mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_ANON|MAP_SHARED,-1,0);
    CHECK(map!=MAP_FAILED);
    OK(ap_ring_init(map,bytes,16,128));
    APProfile p=ap_guest_profile();
    const uint64_t start=nanos();
    pid_t child=fork();
    CHECK(child>=0);
    APRing r;
    APSpan span;
    if (!child) {
        OK(ap_ring_open(map,bytes,AP_CONSUMER,&r));
        for (uint32_t i=0;i<COUNT;i++) {
            int rc;
            while ((rc=ap_acquire(&r,&span))==AP_EMPTY) {
                if (nanos()-start>UINT64_C(8000000000)) _exit(2);
                sched_yield();
            }
            if (rc) _exit(3);
            APFrame f;
            OK(ap_borrow(&p,ap_guest_spec_fence_completion(),span.data,span.len,
                         AP_READ|AP_STABLE,span.ticket,span.ticket,&f));
            uint64_t value;
            memcpy(&value,f.fixed+8,sizeof value);
            CHECK(f.meta.sequence==i && value==i+100 && f.total==88);
            OK(ap_release(&r,span.ticket));
        }
        _exit(0);
    }
    OK(ap_ring_open(map,bytes,AP_PRODUCER,&r));
    for (uint32_t i=0;i<COUNT;i++) {
        int rc;
        while ((rc=ap_reserve(&r,&span))==AP_AGAIN) {
            CHECK(nanos()-start<UINT64_C(8000000000));
            sched_yield();
        }
        CHECK(!rc);
        ap_guest_msg_fence_completion event={ap_handle(77,3),i+100,0,i*1024};
        APMeta meta={.sequence=i};
        uint32_t n;
        OK(ap_guest_encode_fence_completion(&p,&meta,&event,NULL,0,span.data,span.capacity,&n));
        OK(ap_publish(&r,span.ticket,n));
    }
    int status;
    CHECK(waitpid(child,&status,0)==child && WIFEXITED(status) && !WEXITSTATUS(status));
    uint64_t elapsed=nanos()-start;
    CHECK(!munmap(map,bytes));
    return elapsed;
}
int main(void) {
    CHECK(ap_abi()==AP_ABI && sizeof(APMeta)==24 && sizeof(APField)==16);
    negotiation();
    unsigned cases=all_types();
    CHECK(cases==28);
    malformed();
    framing();
    callbacks(AP_QUIC);
    callbacks(AP_VSOCK);
    endpoints();
    ring_guards();
    uint64_t elapsed=shared_ring();
    printf("{\"abi\":%u,\"versions\":3,\"message_roundtrips\":%u,\"unix\":true,"
           "\"tcp_loopback\":true,\"callback_fixtures\":[\"vsock\",\"quic\"],"
           "\"shared_processes\":2,\"ring_slots\":16,\"ring_bytes\":%" PRIu64 ","
           "\"frames\":%d,\"ring_elapsed_ns\":%" PRIu64 "}\n",
           ap_abi(),cases,ap_ring_bytes(16,128),COUNT,elapsed);
    return 0;
}
