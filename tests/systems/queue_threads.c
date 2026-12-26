/* A concurrent guest, a serial device endpoint and two asynchronous workers.
 * All FIFO and ring traffic uses the exported ABI. */
#include "queue_fixture.h"
#include <pthread.h>
#include <sched.h>
#include <stdlib.h>

enum { RING=32, BATCH=8, WORKERS=2, PRODUCERS=4 };
typedef struct { AQChannel *ch; unsigned id, count; } Producer;

static void *produce(void *arg) {
    Producer *p=arg;
    unsigned i=0;
    while (i<p->count) {
        uint64_t v[13];
        unsigned n=p->count-i < 13 ? p->count-i : 13;
        for (unsigned j=0;j<n;j++) v[j]=((uint64_t)p->id<<32)|(i+j);
        int got=aq_push(p->ch,v,n);
        assert(got>=0 && (unsigned)got<=n);
        if (!got) sched_yield();
        i+=got;
    }
    return NULL;
}
static void fifo(unsigned mode, unsigned count) {
    AQChannel *c=aq_channel_new(64,mode);
    assert(c && !aq_channel_new(3,mode));
    uint64_t data[72]={0};
    assert(aq_push(c,data,72)==64 && aq_push(c,data,1)==0);
    assert(aq_pop(c,data,72)==64 && aq_pop(c,data,1)==0);
    unsigned n=mode==AQ_SPSC ? 1 : PRODUCERS;
    unsigned seen[PRODUCERS]={0};
    Producer ps[PRODUCERS];
    pthread_t threads[PRODUCERS];
    for (unsigned i=0;i<n;i++) {
        ps[i]=(Producer){c,i,count};
        OK(pthread_create(&threads[i],NULL,produce,ps+i));
    }
    uint32_t budget=32;
    for (unsigned total=0;total<n*count;) {
        int k=aq_poll(c,data,19,&budget);
        assert(k>=0 && k<=19 && budget<=1024);
        if (!k) sched_yield();
        for (int i=0;i<k;i++) {
            unsigned id=data[i]>>32;
            assert(id<n && (unsigned)data[i]==seen[id]++);
        }
        total+=k;
    }
    for (unsigned i=0;i<n;i++) {
        OK(pthread_join(threads[i],NULL));
        assert(seen[i]==count);
    }
    assert(!aq_pop(c,data,1));
    aq_channel_drop(c);
    printf("fifo=%s producers=%u verified=%u\n",mode==AQ_SPSC?"SPSC":"MPSC",n,n*count);
}

typedef struct { uint64_t input, output; } Job;
typedef struct { AQChannel *in, *out; Job *jobs; } Worker;
typedef struct { Fixture f; AQSignal *kick, *irq; unsigned total; } Peer;
static void push_one(AQChannel *c,uint64_t value) {
    while (!aq_push(c,&value,1)) sched_yield();
}
static uint64_t pop_one(AQChannel *c) {
    uint64_t value;
    while (!aq_pop(c,&value,1)) sched_yield();
    return value;
}
static void *work(void *arg) {
    Worker *w=arg;
    for (;;) {
        uint64_t slot=pop_one(w->in);
        if (slot==UINT64_MAX) return NULL;
        assert(slot<BATCH);
        Job *j=w->jobs+slot;
        j->output=3*j->input+7;
        push_one(w->out,slot);
    }
}
static uint16_t avail(unsigned at) {return (at & RING) ? AQ_USED : AQ_AVAIL;}
static void *driver(void *arg) {
    Peer *p=arg;
    Fixture *f=&p->f;
    const int packed=f->c.format==AQ_PACKED;
    for (unsigned i=0;i<p->total;i+=BATCH) {
        const unsigned first=i*2%RING;
        for (unsigned j=0;j<BATCH;j++) {
            unsigned pos=first+2*j;
            uint8_t *d=f->ram+16*pos;
            uint64_t addr=f->c.payload+8*pos;
            uint64_t value=UINT64_C(0xf12345670000)+i+j;
            memcpy(f->payload+8*pos,&value,8);
            memset(f->payload+8*pos+8,0,8);
            if (packed) {
                wire(d+16,addr+8,8,(uint16_t)(i+j),avail(i*2)|AQ_WRITE);
                wire(d,addr,8,0,j ? avail(i*2)|AQ_NEXT : 0);
            } else {
                wire(d,addr,8,AQ_NEXT,pos+1);
                wire(d+16,addr+8,8,AQ_WRITE,0);
                put16(f->driver+4+2*((i+j)%RING),pos);
            }
        }
        if (packed) {
            const unsigned wrap=avail(i*2)==AQ_AVAIL ? 32768 : 0;
            put32(f->driver,(AQ_DESC<<16)|wrap|(first+2*BATCH-1));
            assert(get32(f->device)==((AQ_DESC<<16)|wrap|first));
            uint16_t *flags = (uint16_t *)(f->ram + first*16 + 14);
            assert((uintptr_t)flags % _Alignof(uint16_t) == 0);
            __atomic_store_n(flags,avail(i*2)|AQ_NEXT,__ATOMIC_RELEASE);
        } else {
            put16(f->driver+4+2*RING,i+BATCH-1);
            assert(get16(f->device+4+8*RING)==(uint16_t)i);
            __atomic_store_n((uint16_t *)(f->driver+2),i+BATCH,__ATOMIC_RELEASE);
        }
        OK(aq_signal_raise(p->kick));
        OK(aq_signal_wait(p->irq,5000));
        if (!packed) assert(__atomic_load_n((uint16_t *)(f->device+2),__ATOMIC_ACQUIRE)==(uint16_t)(i+BATCH));
        unsigned seen=0;
        for (unsigned j=0;j<BATCH;j++) {
            unsigned seq;
            if (packed) {
                uint8_t *d=f->ram+16*(first+2*j);
                unsigned flags=__atomic_load_n((uint16_t *)(d+14),__ATOMIC_ACQUIRE);
                assert(flags==((avail(i*2)==AQ_AVAIL ? AQ_AVAIL|AQ_USED : 0)|AQ_WRITE));
                assert(get32(d+8)==8);
                seq=(uint16_t)(get16(d+12)-i);
            } else {
                uint8_t *u=f->device+4+8*((i+j)%RING);
                assert(get32(u+4)==8 && !(get32(u)&1));
                seq=(get32(u)-first)/2;
            }
            assert(seq<BATCH && !(seen&(1u<<seq)));
            seen|=1u<<seq;
            uint64_t actual;
            memcpy(&actual,f->payload+8*(first+2*seq)+8,8);
            assert(actual==3*(UINT64_C(0xf12345670000)+i+seq)+7);
        }
    }
    return NULL;
}
static void device(unsigned format,unsigned total) {
    Peer p;
    start(&p.f,RING,format,AQ_EVENT_IDX,0);
    p.total=total;p.kick=aq_signal_new();p.irq=aq_signal_new();
    assert(p.kick && p.irq);
    OK(aq_signal_raise(p.kick));OK(aq_signal_raise(p.kick));
    OK(aq_signal_wait(p.kick,0));
    assert(aq_signal_wait(p.kick,1)==AQ_TIMEOUT);
    AQQueue *q=p.f.q;
    Job jobs[BATCH];
    Worker workers[WORKERS];
    pthread_t threads[WORKERS], peer;
    AQChannel *done=aq_channel_new(BATCH,AQ_MPSC);
    assert(done);
    for (unsigned t=0;t<WORKERS;t++) {
        workers[t]=(Worker){aq_channel_new(BATCH,AQ_SPSC),done,jobs};
        assert(workers[t].in);
        OK(pthread_create(&threads[t],NULL,work,workers+t));
    }
    uint32_t ready;
    OK(aq_arm(q,OWNER,1,&ready));
    assert(!ready);
    OK(pthread_create(&peer,NULL,driver,&p));
    for (unsigned i=0;i<total;i+=BATCH) {
        OK(aq_signal_wait(p.kick,5000));
        AQRequest r[BATCH];
        uint32_t n;
        OK(aq_take(q,OWNER,r,BATCH,&n));
        assert(n==BATCH);
        for (unsigned j=0;j<n;j++) {
            OK(aq_read(q,OWNER,r[j].ticket,0,&jobs[j].input,8));
            push_one(workers[j%WORKERS].in,j);
        }
        AQDone d[BATCH];
        for (unsigned j=0;j<n;j++) {
            uint64_t index=pop_one(done);
            assert(index<n);
            OK(aq_write(q,OWNER,r[index].ticket,0,&jobs[index].output,8));
            d[j]=(AQDone){r[index].ticket,8,0};
        }
        uint32_t irq;
        OK(aq_complete(q,OWNER,d,n,&irq));
        OK(aq_arm(q,OWNER,1,&ready));
        assert(!ready && irq);
        OK(aq_signal_raise(p.irq));
    }
    OK(pthread_join(peer,NULL));
    for (unsigned t=0;t<WORKERS;t++) {
        push_one(workers[t].in,UINT64_MAX);
        OK(pthread_join(threads[t],NULL));
        aq_channel_drop(workers[t].in);
    }
    aq_channel_drop(done);
    AQStats stats;
    OK(aq_stats(q,OWNER,&stats));
    assert(stats.taken==total && stats.completed==total && stats.interrupts==total/BATCH);
    assert(!stats.slots && !stats.active && !stats.rejected);
    printf("ring=%s async=%u workers=%d interrupts=%u\n",
           format==AQ_SPLIT?"split":"packed",total,WORKERS,(unsigned)stats.interrupts);
    OK(aq_close(q,OWNER));
    aq_signal_drop(p.kick);aq_signal_drop(p.irq);
}
int main(int argc,char **argv) {
    const unsigned n=argc==2 ? (unsigned)atoi(argv[1]) : 65552;
    assert(n>0 && n<=1048576 && !(n%BATCH));
    fifo(AQ_SPSC,n);fifo(AQ_MPSC,n);
    device(AQ_SPLIT,n);device(AQ_PACKED,n);
    return 0;
}
