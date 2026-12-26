#include "atransport_apr.h"
#include <assert.h>
#include <netinet/in.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static void loopback(int pair[2]) {
    int listener=socket(AF_INET,SOCK_STREAM,0);
    struct sockaddr_in addr={.sin_family=AF_INET,.sin_addr.s_addr=htonl(INADDR_LOOPBACK)};
    socklen_t size=sizeof addr;
    assert(listener>=0 && !bind(listener,(void *)&addr,size));
    assert(!getsockname(listener,(void *)&addr,&size) && !listen(listener,1));
    pair[0]=socket(AF_INET,SOCK_STREAM,0);
    assert(pair[0]>=0 && !connect(pair[0],(void *)&addr,size));
    pair[1]=accept(listener,NULL,NULL);
    assert(pair[1]>=0);
    close(listener);
}
/* Deterministically interrupt one real TCP write after seven bytes. */
typedef struct { APTransport underlying; unsigned calls; } Fragment;
static int64_t split(void *p,const uint8_t *data,uint32_t bytes) {
    Fragment *f=p;
    if (++f->calls==2) return -2;
    return f->underlying.send(f->underlying.user,data,bytes>7?7:bytes);
}
static int64_t receive(void *p,uint8_t *data,uint32_t bytes) {
    Fragment *f=p;
    return f->underlying.receive(f->underlying.user,data,bytes);
}
int main(void) {
    ATransport *c;
    assert(!atr_open(2,&c));
    const APProfile profile={.protocol=73,.first=1,.version=1,.limit=1024};
    const APField fields[]={{0,8,1,0},{8,8,1,0}};
    const APMessage event={.protocol=73,.id=1,.kind=AP_EVENT,.since=1,.version=1,
                           .first=1,.count=2,.size=16,.fields=fields};
    const APMeta meta={0};
    const ATransportRef key={123,456};
    uint8_t frame[128],received[128];
    uint32_t n;
    assert(!ap_pack(&profile,&event,&meta,&key,NULL,0,frame,sizeof frame,&n));
    assert(n==72);

    _Alignas(64) uint8_t ring[192+128];
    APRing producer,consumer;
    assert(!ap_ring_init(ring,sizeof ring,1,128));
    assert(!ap_ring_open(ring,sizeof ring,AP_PRODUCER,&producer));
    assert(!ap_ring_open(ring,sizeof ring,AP_CONSUMER,&consumer));
    int pair[2];
    loopback(pair);
    Fragment fragment={0};
    APTransport tx,rx;
    assert(!ap_socket_transport(&fragment.underlying,AP_TCP,pair[0]));
    assert(!ap_transport_init(&tx,AP_TCP,&fragment,receive,split));
    assert(!ap_socket_transport(&rx,AP_TCP,pair[1]));
    ATransportAPR a={0},b={0};
    assert(!atr_bind_ring(c,&a,&producer));
    assert(atr_bind_apr(c,&a,&tx)==ATR_BUSY);
    assert(!atr_bind_apr(c,&b,&tx));
    ATransportOffer offer={ATR_BIT(ATR_RING)|ATR_BIT(ATR_TCP),ATR_BIT(ATR_METADATA),1,ATR_SAME_OBJECT};
    ATransportRequest req={.bytes=1024,.uses=1,.kind=ATR_BUFFER};
    ATransportRoute routes[]={
        {.path=ATR_RING,.mode=ATR_METADATA,.kinds=1,.cost={[ATR_QUEUE]=10}},
        {.path=ATR_TCP,.mode=ATR_METADATA,.kinds=1,.cost={[ATR_QUEUE]=20}}};
    ATransportPlan p;
    assert(!atr_select(c,&offer,&offer,&req,routes,2,&p) && p.path==ATR_RING);
    assert(!atr_send(c,&p,frame,n));
    assert(atr_send(c,&p,frame,n)==ATR_AGAIN);
    APSpan span;
    assert(!ap_acquire(&consumer,&span) && span.len==n && !memcmp(span.data,frame,n));
    assert(!ap_release(&consumer,span.ticket));
    assert(!atr_unbind(c,ATR_RING) && atr_send(c,&p,frame,n)==ATR_STALE);
    assert(!atr_select(c,&offer,&offer,&req,routes,2,&p) && p.path==ATR_TCP);
    assert(atr_send(c,&p,frame,n)==ATR_AGAIN && b.progress==7);
    assert(atr_send(c,&p,received,n)==ATR_BUSY && atr_bind_apr(c,&b,&tx)==ATR_BUSY);
    assert(!atr_send(c,&p,frame,n) && !b.progress);
    APReader reader;
    assert(!ap_reader_init(&reader,received,sizeof received));
    assert(!atr_receive_apr(c,&rx,&reader));
    assert(reader.used==n && !memcmp(frame,received,n));
    APFrame header;
    ATransportRef result;
    assert(!ap_unpack(&profile,&event,received,n,&result,&header));
    assert(result.id==key.id && result.generation==key.generation);
    ATransportStats stats;
    assert(!atr_stats(c,&stats) && stats.sent==2 && stats.received==1 && stats.waits==1);
    assert(stats.copies==1 && stats.copied_bytes==n && stats.wire_bytes==3*n);
    assert(!atr_close(c));
    close(pair[0]); close(pair[1]);
    puts("APR1 ring, backpressure, resume and TCP loopback passed");
    return 0;
}
