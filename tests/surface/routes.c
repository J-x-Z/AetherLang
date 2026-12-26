/* Compile this same caller with fixed and negotiated generated bindings. */
#include "transport.h"
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <sys/socket.h>
#include <unistd.h>

static const ATransportOffer caps={ATR_BIT(ATR_RING)|ATR_BIT(ATR_UNIX),
                                    ATR_BIT(ATR_STAGE),ATR_BIT(ATR_BUFFER),ATR_SAME_OBJECT};
static const APMeta meta={0};
static const ATransportDesc pixels={{UINT64_C(0x100000003),0xffff0001},256,0,ATR_BUFFER,ATR_READ,1,0};
static ap_surface_msg_commit event(void) {
    ap_surface_msg_commit m={77,1,3,pixels.ref.id,2,(uint32_t)pixels.ref.generation,8,8,8,8,120,0,1,0};
    return m;
}
static void retired(void *p) {(*(int *)p)++;}
static void initialize(at_surface_tx *t,ATransport *c,uint8_t *storage) {
    APProfile p=ap_surface_profile();
    assert(!at_surface_init(t,c,1,&p,&caps,&caps,storage,1152));
}
static void denied(ATransport *c) {
    uint8_t storage[1152],damage[16]={0};
    memset(storage,0xa5,sizeof storage);
    at_surface_tx t={0};
    ap_surface_msg_commit v=event();
    ap_surface_msg_presented ack={0};
    APProfile p=ap_surface_profile();
    p.features=0;
    assert(!at_surface_init(&t,c,1,&p,&caps,&caps,storage,sizeof storage));
    assert(at_surface_send_presented(&t,&meta,&ack)==ATR_FORMAT && t.apr_status==AP_FEATURE);
    p=ap_surface_profile();
    assert(!at_surface_init(&t,c,2,&p,&caps,&caps,storage,sizeof storage));
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_DENIED);
    assert(!at_surface_init(&t,c,1,&p,&caps,&caps,storage,100));
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_BOUNDS);
    ATransportOffer other=caps;
    other.features=0;
    assert(!at_surface_init(&t,c,1,&p,&caps,&other,storage,sizeof storage));
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_UNAVAILABLE);
    assert(t.plan.rejected[0]&ATR_R_FEATURE);
    initialize(&t,c,storage);
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_UNAVAILABLE);
    assert(t.plan.rejected[0]&ATR_R_UNBOUND);
    assert(at_surface_send_commit(&t,&meta,&v,damage,1025)==ATR_BOUNDS && t.apr_status==AP_BOUNDS);
    v.f_buffer_generation--;
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_STALE);
    v.f_buffer_generation=0;
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_INVALID);
    assert(!t.pending);
    for (unsigned i=0;i<sizeof storage;i++) assert(storage[i]==0xa5);
}
static void consume(APRing *ring,const uint8_t *expected,uint32_t bytes) {
    APSpan span;
    assert(!ap_acquire(ring,&span) && span.len==bytes);
    if (expected) assert(!memcmp(expected,span.data,bytes));
    assert(!ap_release(ring,span.ticket));
}
static void ring_tests(ATransport *c,APRing *consumer) {
    uint8_t storage[1152],damage[160]={[8]=8,[12]=8};
    at_surface_tx t={0};
    initialize(&t,c,storage);
    ap_surface_msg_commit v=event();
    int rc=at_surface_send_commit(&t,&meta,&v,damage,16);
    if (AT_surface_FIXED) {
        assert(rc==ATR_UNAVAILABLE && t.plan.count==1 && (t.plan.rejected[0]&ATR_R_UNBOUND));
    } else {
        assert(!rc && t.plan.path==ATR_RING && t.route==0 && t.plan.count==2 && t.size==144);
        consume(consumer,storage,144);
    }
    v.f_damage_count=10;
    assert(at_surface_send_commit(&t,&meta,&v,damage,160)==ATR_UNAVAILABLE);
    if (!AT_surface_FIXED) assert(t.plan.rejected[0]==ATR_R_SIZE && t.plan.rejected[1]==ATR_R_UNBOUND);

    ap_surface_msg_presented ack={77,2,1,3,2,16666667,111};
    assert(!at_surface_send_presented(&t,&meta,&ack) && t.plan.path==ATR_RING);
    ack.f_serial=3;
    assert(at_surface_send_presented(&t,&meta,&ack)==ATR_AGAIN && t.pending && t.size==104);
    uint8_t saved[104];
    memcpy(saved,storage,sizeof saved);
    ack.f_serial=4;
    assert(at_surface_send_presented(&t,&meta,&ack)==ATR_BUSY);
    assert(at_surface_retry(&t)==ATR_AGAIN && !memcmp(saved,storage,sizeof saved));
    consume(consumer,NULL,104);
    assert(!at_surface_retry(&t) && !t.pending && t.message==AP_surface_id_presented);
    consume(consumer,saved,sizeof saved);
    assert(at_surface_retry(&t)==ATR_INVALID);
}

typedef struct {APTransport socket;unsigned writes;int blocked;} Split;
static int64_t partial(void *user,const uint8_t *bytes,uint32_t n) {
    Split *s=user;
    if (s->blocked || ++s->writes==2) return -2;
    return s->socket.send(s->socket.user,bytes,n>7?7:n);
}
static int64_t receive(void *user,uint8_t *bytes,uint32_t n) {
    Split *s=user;
    return s->socket.receive(s->socket.user,bytes,n);
}
static void read_frame(ATransport *c,APTransport *rx,const uint8_t *expected,uint32_t size) {
    APReader reader;
    uint8_t storage[1152];
    assert(!ap_reader_init(&reader,storage,sizeof storage) && !atr_receive_apr(c,rx,&reader));
    assert(reader.used==size && !memcmp(expected,storage,size));
}
static void stream_tests(ATransport *c,APRing *consumer,ATransportAPR *a,APTransport *rx) {
    uint8_t storage[1152],damage[1024]={0},saved[1152];
    at_surface_tx t={0};
    initialize(&t,c,storage);
    ap_surface_msg_commit v=event();
    v.f_damage_count=64;
    for (unsigned i=0;i<64;i++) {
        damage[i*16]=i%8;damage[i*16+4]=i/8;
        damage[i*16+8]=1;damage[i*16+12]=1;
    }
    assert(at_surface_send_commit(&t,&meta,&v,damage,sizeof damage)==ATR_AGAIN);
    assert(t.pending && t.size==1152 && t.route==1 && t.plan.path==ATR_UNIX && t.plan.total_ns==258);
    assert(a->pending==storage && a->progress==7 && a->last==AP_AGAIN);
    if (AT_surface_FIXED) assert(t.plan.count==1 && t.plan.index==0);
    else assert(t.plan.count==2 && t.plan.rejected[0]==ATR_R_SIZE);
    memcpy(saved,storage,sizeof saved);
    memset(damage,0xff,sizeof damage);
    v.f_serial=999;
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_BUSY);
    assert(at_surface_init(&t,c,1,&t.profile,&caps,&caps,storage,sizeof storage)==ATR_BUSY);
    assert(!memcmp(saved,storage,sizeof saved) && !at_surface_retry(&t) && !t.pending && !a->pending);
    read_frame(c,rx,saved,sizeof saved);

    ap_surface_msg_commit detach={.f_session=77,.f_serial=2,.f_surface_id=3,.f_generation=2,.f_flags=2};
    assert(!at_surface_send_commit(&t,&meta,&detach,NULL,0) && t.size==128);
    if (AT_surface_FIXED) {
        assert(t.plan.path==ATR_UNIX && t.route==1);
        read_frame(c,rx,storage,128);
    } else {
        assert(t.plan.path==ATR_RING && !t.route);
        consume(consumer,storage,128);
    }

    ap_surface_msg_presented ack={77,3,1,3,2,16666667,111};
    assert(!at_surface_send_presented(&t,&meta,&ack));
    assert(at_surface_send_presented(&t,&meta,&ack)==ATR_AGAIN);
    assert(!atr_unbind(c,ATR_RING));
    consume(consumer,NULL,104);
    assert(at_surface_retry(&t)==ATR_STALE && t.pending);
    APSpan span;
    assert(ap_acquire(consumer,&span)==AP_EMPTY);
}
int main(void) {
    alarm(15);
    ATransport *c;
    assert(!atr_open(1,&c));
    int releases=0;
    uint8_t bytes[256]={0};
    assert(!atr_attach(c,&pixels,bytes,retired,&releases));
    denied(c);
    _Alignas(64) uint8_t memory[448];
    APRing producer,consumer;
    ATransportAPR ring={0},stream={0};
    assert(!ap_ring_init(memory,sizeof memory,1,256));
    assert(!ap_ring_open(memory,sizeof memory,AP_PRODUCER,&producer));
    assert(!ap_ring_open(memory,sizeof memory,AP_CONSUMER,&consumer));
    assert(!atr_bind_ring(c,&ring,&producer));
    ring_tests(c,&consumer);

    int fd[2];
    assert(!socketpair(AF_UNIX,SOCK_STREAM,0,fd));
    Split split={0};
    APTransport tx,rx;
    assert(!ap_socket_transport(&split.socket,AP_UNIX,fd[0]));
    assert(!ap_socket_transport(&rx,AP_UNIX,fd[1]));
    assert(!ap_transport_init(&tx,AP_UNIX,&split,receive,partial));
    assert(!atr_bind_apr(c,&stream,&tx));
    stream_tests(c,&consumer,&stream,&rx);

    /* A revoked pending resource cannot be sent, rewritten or rerouted. */
    split.blocked=1;
    at_surface_tx t={0};
    uint8_t storage[1152],saved[144],damage[16]={[8]=8,[12]=8};
    initialize(&t,c,storage);
    ap_surface_msg_commit v=event();
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_AGAIN && !stream.progress);
    memcpy(saved,storage,sizeof saved);
    assert(!atr_revoke(c,pixels.ref) && releases==1);
    split.blocked=0;
    assert(at_surface_retry(&t)==ATR_STALE && at_surface_retry(&t)==ATR_STALE);
    assert(at_surface_send_commit(&t,&meta,&v,damage,16)==ATR_BUSY && !memcmp(saved,storage,sizeof saved));
    uint8_t b;
    assert(recv(fd[1],&b,1,MSG_DONTWAIT)<0 && (errno==EAGAIN || errno==EWOULDBLOCK));
    assert(!atr_unbind(c,ATR_UNIX));
    close(fd[0]);close(fd[1]);
    assert(!atr_close(c));
    printf("{\"fixed\":%u,\"max_frame\":1152,\"partial_bytes\":7,\"revoked\":true,"
           "\"binding_stale\":true,\"frame_preserved\":true}\n",AT_surface_FIXED);
    return 0;
}
