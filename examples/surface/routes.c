/* Build with transport.h emitted from commit.ap + routes.atr. Send the
 * same event twice to compare transports, not to replay it into a compositor.
 * Both processes authorize their resource descriptions independently. */
#include "transport.h"
#include <assert.h>
#include <stdio.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#ifdef NDEBUG
#error Enable assertions
#endif

static ATransportDesc queue={{4,1},448,0,ATR_BUFFER,ATR_READ|ATR_WRITE,1,0};
static ATransportDesc pixels={{UINT64_C(0x100000003),15},256,0,ATR_BUFFER,ATR_READ,1,0};
static void signal_peer(int fd,char byte) {assert(send(fd,&byte,1,0)==1);}
static void await_peer(int fd,char byte) {
    char got;
    assert(recv(fd,&got,1,0)==1 && got==byte);
}
static void consumer(int control,int stream) {
    ATransport *c;
    assert(!atr_open(2,&c));
    assert(!atr_receive_fd(c,control,&queue) && !atr_receive_fd(c,control,&pixels));
    ATransportView q,v;
    assert(!atr_acquire(c,queue.ref,1,ATR_READ|ATR_WRITE,&q));
    APRing ring;
    assert(!ap_ring_open(q.data,q.bytes,AP_CONSUMER,&ring));
    signal_peer(control,'r');
    await_peer(control,'1');

    APSpan span;
    assert(!ap_acquire(&ring,&span) && span.len==144);
    APProfile profile=ap_surface_profile();
    APFrame header;
    ap_surface_msg_commit commit;
    assert(!ap_surface_decode_commit(&profile,span.data,span.len,&commit,&header));
    assert(commit.f_damage_count==1 && header.tail_bytes==16 && header.tail[8]==8 && header.tail[12]==8);
    ATransportRef ref={commit.f_buffer_id,commit.f_buffer_generation};
    assert(!atr_acquire(c,ref,1,ATR_READ,&v) && v.bytes==256);
    for (unsigned i=0;i<256;i++) assert(v.data[i]==(uint8_t)(i^0xa5));
    assert(!atr_release(c,&v,1,0));
    uint8_t first[144];
    memcpy(first,span.data,sizeof first);
    assert(!ap_release(&ring,span.ticket));
    signal_peer(control,'2');

    uint8_t second[256];
    APTransport socket;
    APReader reader;
    assert(!ap_socket_transport(&socket,AP_UNIX,stream));
    assert(!ap_reader_init(&reader,second,sizeof second));
    assert(!atr_receive_apr(c,&socket,&reader));
    assert(reader.used==sizeof first && !memcmp(first,second,sizeof first));
    assert(!atr_release(c,&q,1,0) && !atr_close(c));
    signal_peer(control,'3');
}
static void producer(int control,int stream) {
    ATransport *c;
    assert(!atr_open(2,&c));
    queue.rights|=ATR_EXPORT;
    pixels.rights|=ATR_WRITE|ATR_EXPORT;
    assert(!atr_create(c,&queue) && !atr_create(c,&pixels));
    ATransportView q,v;
    assert(!atr_acquire(c,queue.ref,1,3,&q));
    assert(ap_ring_bytes(1,256)==q.bytes && !ap_ring_init(q.data,q.bytes,1,256));
    assert(!atr_release(c,&q,1,0));
    assert(!atr_acquire(c,pixels.ref,1,ATR_WRITE,&v));
    for (unsigned i=0;i<256;i++) v.data[i]=(uint8_t)(i^0xa5);
    assert(!atr_release(c,&v,1,0));
    assert(!atr_send_fd(c,control,queue.ref) && !atr_send_fd(c,control,pixels.ref));
    assert(!atr_acquire(c,queue.ref,1,3,&q));
    APRing ring;
    APTransport socket;
    ATransportAPR a={0},b={0};
    assert(!ap_ring_open(q.data,q.bytes,AP_PRODUCER,&ring));
    assert(!ap_socket_transport(&socket,AP_UNIX,stream));
    assert(!atr_bind_ring(c,&a,&ring) && !atr_bind_apr(c,&b,&socket));
    await_peer(control,'r');

    ATransportOffer caps={ATR_BIT(ATR_RING)|ATR_BIT(ATR_UNIX),ATR_BIT(ATR_STAGE),
                          ATR_BIT(ATR_BUFFER),ATR_SAME_OBJECT};
    APProfile profile=ap_surface_profile();
    uint8_t frame[1152],damage[16]={[8]=8,[12]=8};
    at_surface_tx tx={0};
    assert(!at_surface_init(&tx,c,1,&profile,&caps,&caps,frame,sizeof frame));
    ap_surface_msg_commit value={77,1,3,pixels.ref.id,2,(uint32_t)pixels.ref.generation,8,8,8,8,120,0,1,0};
    APMeta meta={0};
    assert(!at_surface_send_commit(&tx,&meta,&value,damage,sizeof damage));
    assert(tx.plan.path==ATR_RING && tx.size==144);
    signal_peer(control,'1');
    await_peer(control,'2');
    assert(!atr_unbind(c,ATR_RING));
    assert(!at_surface_send_commit(&tx,&meta,&value,damage,sizeof damage));
    assert(tx.plan.path==ATR_UNIX && tx.plan.rejected[0]==ATR_R_UNBOUND);
    await_peer(control,'3');
    assert(!atr_release(c,&q,1,0) && !atr_close(c));
}
int main(void) {
    int ctl[2],data[2];
    assert(!socketpair(AF_UNIX,SOCK_DGRAM,0,ctl) && !socketpair(AF_UNIX,SOCK_STREAM,0,data));
    pid_t child=fork();
    assert(child>=0);
    alarm(15);
    if (!child) {
        close(ctl[0]);close(data[0]);
        consumer(ctl[1],data[1]);
        close(ctl[1]);close(data[1]);
        _exit(0);
    }
    close(ctl[1]);close(data[1]);
    producer(ctl[0],data[0]);
    close(ctl[0]);close(data[0]);
    int status;
    assert(waitpid(child,&status,0)==child && WIFEXITED(status) && !WEXITSTATUS(status));
    puts("{\"frame_bytes\":144,\"identical\":true,\"paths\":[\"ring\",\"unix\"],\"resource_bytes\":256}");
    return 0;
}
