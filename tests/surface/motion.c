// Wayland v4 fixed-event workload. Compare wire bytes and decode every event
// outside the timed section. The C control only supports this one sender.
#ifndef __APPLE__
#define _POSIX_C_SOURCE 200809L
#endif
#include "protocol.h"
#include <assert.h>
#include <inttypes.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#ifdef NDEBUG
#error assertions required
#endif

#define EVENT(n) AWP_wayland_wl_pointer_event_##n
enum { N=200, WARM=16, RUNS=200, CAP=AW_MAX_WORD_MESSAGES, FRAME=20 };
typedef struct {
    AWConnection *tx,*rx;
    const AWSchema *schema;
    AWRef sender,receiver;
    AWWordSpan spans[CAP+1];
    uint32_t words[CAP+1][4];
    _Alignas(8) uint8_t data[2][(CAP+1)*FRAME];
    AWOutput out[2];
    uint64_t events,bytes,decoded;
} Fixture;

static uint64_t now(void) {
#ifdef __APPLE__
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    struct timespec t;
    assert(!clock_gettime(CLOCK_MONOTONIC,&t));
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
#endif
}

static int fixed(Fixture *f,const AWRef *sender,uint32_t count,AWOutput *o) {
    if(sender->id!=f->sender.id || sender->generation!=f->sender.generation ||
       sender->iface!=f->sender.iface || sender->version!=4 ||
       !count || count>CAP || o->capacity<count*FRAME) return -1;
    for(uint32_t i=0;i<count;i++) {
        const AWWordSpan *v=&f->spans[i];
        if(v->index!=EVENT(motion) || v->count!=3 || !v->values) return -1;
        uintptr_t src=(uintptr_t)v->values,dst=(uintptr_t)o->data;
        if(src<dst+count*FRAME && dst<src+12) return -1;
    }
    for(uint32_t i=0;i<count;i++) {
        const uint32_t *v=f->spans[i].values;
        const uint32_t event[]={sender->id,(FRAME<<16)|2u,v[0],v[1],v[2]};
        memcpy(o->data+FRAME*i,event,FRAME);
    }
    o->size=count*FRAME;
    o->fd_count=0;
    f->events+=count;
    f->bytes+=o->size;
    return 0;
}

static void verify(Fixture *f,unsigned count) {
    assert(!memcmp(f->data[0],f->data[1],FRAME*count));
    for(unsigned k=0;k<2;k++)
        assert(f->out[k].size==FRAME*count && !f->out[k].fd_count);
    for(unsigned i=0;i<count;i++) {
        AWEvent ev;
        assert(!aw_decode(f->rx,f->data[1]+FRAME*i,(count-i)*FRAME,NULL,0,&ev));
        assert(ev.index==EVENT(motion) && ev.count==3 && ev.size==FRAME && !ev.fd_count);
        assert(!memcmp(&ev.sender,&f->receiver,sizeof ev.sender));
        for(unsigned j=0;j<3;j++) assert(ev.args[j].value==f->words[i][j]);
    }
    AWStats tx,rx;
    assert(!aw_stats(f->tx,&tx) && !aw_stats(f->rx,&rx));
    assert(tx.sent==f->events && tx.bytes_out==f->bytes && !tx.fds_out);
    f->decoded+=count;
    assert(rx.received==f->decoded && rx.bytes_in==FRAME*f->decoded && !rx.fds_in);
}

static void pair(Fixture *f,unsigned count,unsigned trial,unsigned repeat,uint64_t *elapsed) {
    for(unsigned k=0;k<2;k++)
        f->out[k]=(AWOutput){.data=f->data[k],.capacity=count*FRAME};
    for(unsigned k=0;k<2;k++) {
        unsigned side=k^(trial&1);
        uint64_t begin=now();
        for(unsigned j=0;j<repeat;j++) {
            AWRef sender=f->sender;
            int rc=side?aw_encode_words(f->tx,f->schema,&sender,f->spans,count,&f->out[1])
                       :fixed(f,&sender,count,&f->out[0]);
            assert(!rc);
            atomic_signal_fence(memory_order_seq_cst);
        }
        elapsed[side]=now()-begin;
    }
    verify(f,count);
}

static void refuse(Fixture *f,AWRef r,uint32_t count,unsigned capacity,int status,int control) {
    AWStats pre,post;
    uint8_t copy[sizeof f->data[0]];
    AWOutput out={.data=f->data[0],.capacity=capacity,.size=7,.fd_count=1,.fds={99}};
    AWOutput saved;
    memcpy(&saved,&out,sizeof saved);
    memcpy(copy,out.data,sizeof copy);
    assert(!aw_stats(f->tx,&pre));
    if(control) assert(fixed(f,&r,count,&out)<0);
    assert(aw_encode_words(f->tx,f->schema,&r,f->spans,count,&out)==status);
    assert(!aw_stats(f->tx,&post) && !memcmp(&pre,&post,sizeof pre));
    assert(!memcmp(&saved,&out,sizeof out) && !memcmp(copy,out.data,sizeof copy));
}

static void errors(Fixture *f) {
    AWRef r=f->sender;
    r.generation++;
    refuse(f,r,N,4000,AW_STALE,1);
    r=f->sender;
    refuse(f,r,0,4000,AW_INVALID,1);
    refuse(f,r,CAP+1,sizeof f->data[0],AW_LIMIT,1);
    refuse(f,r,N,3999,AW_SIZE,1);
    AWWordSpan *last=f->spans+N-1,ok=*last;
    *last=(AWWordSpan){EVENT(motion),2,ok.values};
    refuse(f,r,N,4000,AW_TYPE,1);
    *last=(AWWordSpan){EVENT(enter),4,ok.values};
    refuse(f,r,N,4000,AW_TYPE,1);
    *last=(AWWordSpan){EVENT(frame),0,NULL};
    refuse(f,r,N,4000,AW_VERSION,1);
    *last=(AWWordSpan){EVENT(motion),3,(uint32_t *)(void *)f->data[0]};
    refuse(f,r,N,4000,AW_ALIAS,1);
    // A late format or version error wins over capacity and alias failures.
    refuse(f,r,N,3999,AW_SIZE,0);
    AWWordSpan saved=f->spans[0];
    f->spans[0]=*last;
    *last=(AWWordSpan){EVENT(frame),0,NULL};
    refuse(f,r,N,1,AW_VERSION,0);
    f->spans[0]=saved;
    *last=ok;
    AWWordSpan *mid=f->spans+N/2;
    saved=*mid;
    mid->values=NULL;
    refuse(f,r,N,4000,AW_INVALID,0);
    mid->index=UINT32_MAX;
    refuse(f,r,N,4000,AW_TYPE,0);
    *mid=saved;
}

int main(int argc,char **argv) {
    assert(argc==1 || (argc==2 && !strcmp(argv[1],"--repeat")));
    unsigned repeat=argc==1?1:64;
    Fixture f={.schema=awp_wayland_schema()};
    assert(aw_abi()==1 && f.schema && f.schema->abi==1);
    f.tx=aw_open(f.schema,AW_SERVER,32);
    f.rx=aw_open(f.schema,AW_CLIENT,32);
    assert(f.tx && f.rx);
    assert(!aw_import(f.tx,17,"wl_pointer",4,&f.sender));
    assert(!aw_import(f.rx,17,"wl_pointer",4,&f.receiver));
    for(unsigned i=0;i<=CAP;i++) f.spans[i]=(AWWordSpan){EVENT(motion),3,f.words[i]};
    f.words[0][0]=UINT32_MAX;
    f.words[0][1]=UINT32_MAX-127;
    f.words[0][2]=255;
    uint64_t samples[RUNS][2],times[2];
    pair(&f,1,0,1,times);
    pair(&f,CAP,0,1,times);
    errors(&f);
    for(unsigned t=0;t<WARM+RUNS;t++) {
        for(uint32_t i=0;i<N;i++) {
            f.words[i][0]=t*N+i+1;
            f.words[i][1]=(i+1)*512;
            f.words[i][2]=(i+1)*256;
        }
        pair(&f,N,t,repeat,times);
        if(t>=WARM) memcpy(samples[t-WARM],times,sizeof times);
    }
    assert(f.decoded==43457 && f.events==1+CAP+repeat*N*(WARM+RUNS) && f.bytes==FRAME*f.events);
    aw_close(f.tx);
    aw_close(f.rx);
    puts("trial,count,c_ns,aw_ns");
    for(unsigned i=0;i<RUNS;i++)
        printf("%u,%u,%"PRIu64",%"PRIu64"\n",i,N*repeat,samples[i][0],samples[i][1]);
}
