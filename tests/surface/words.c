/* Differential check against identical descriptor tables with no fast-path bit.
 * No damage or commit is discarded. One batch has 16 damage messages and commit. */
#define _POSIX_C_SOURCE 200809L
#include "protocol.h"
#include "awayland_io.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define ID(name) AWP_wayland_wl_surface_request_##name
enum { DAMAGE=16, N=DAMAGE+1, BYTES=24*DAMAGE+8 };
typedef struct {
    const AWSchema *schema;
    AWConnection *client,*server;
    AWRef sender;
    AWArg args[DAMAGE][4];
    uint32_t words[DAMAGE][4];
    AWWordSpan span[N];
    uint8_t packet[BYTES+2];
} Channel;

static void setup(Channel *q,const AWSchema *p,uint32_t version) {
    q->schema=p;
    q->client=aw_open(p,AW_CLIENT,8);
    q->server=aw_open(p,AW_SERVER,8);
    assert(q->client && q->server);
    AWRef peer;
    assert(!aw_import(q->client,2,"wl_surface",version,&q->sender));
    assert(!aw_import(q->server,2,"wl_surface",version,&peer));
    for (int i=0;i<DAMAGE;i++) {
        uint32_t *v=q->words[i];
        v[0]=(uint32_t)(i-2); v[1]=i*16; v[2]=640; v[3]=16;
        for(int j=0;j<4;j++) q->args[i][j]=aw_scalar(v[j]);
        q->span[i]=(AWWordSpan){ID(damage_buffer),4,v};
    }
    q->span[DAMAGE]=(AWWordSpan){ID(commit),0,NULL};
    memset(q->packet,0x55,sizeof q->packet);
}
static void drop(Channel *q) {
    aw_close(q->client);aw_close(q->server);
}
static void pack(Channel *q,int batch) {
    AWOutput out={.data=q->packet+1,.capacity=BYTES};
    if (batch) {
        assert(!aw_encode_words(q->client,q->schema,&q->sender,q->span,N,&out));
        assert(out.size==BYTES && !out.fd_count);
    } else {
        for(int i=0;i<N;i++) {
            assert(!aw_encode(q->client,q->schema,q->span[i].index,&q->sender,
                              i==DAMAGE?NULL:q->args[i],q->span[i].count,&out));
            assert(!out.fd_count);
            out.data+=out.size; out.capacity-=out.size;
        }
        assert(!out.capacity);
    }
}
static void event(const AWEvent *e,int i) {
    assert(e->index==(i==DAMAGE?ID(commit):ID(damage_buffer)) && e->sender.id==2 && !e->fd_count);
    assert(e->count==(i==DAMAGE?0:4));
    if(i!=DAMAGE) {
        assert(e->args[0].value==(uint32_t)(i-2) && e->args[1].value==(uint32_t)i*16);
        assert(e->args[2].value==640 && e->args[3].value==16);
    }
    for(unsigned j=0;j<32;j++) {
        const AWArg *a=&e->args[j];
        assert(!a->size && !a->data && !a->version && !a->generation);
        if(j>=e->count) assert(!a->value);
    }
}
static void unpack(Channel *q,int inspect) {
    uint32_t at=0;
    AWEvent e;
    for(int i=0;i<N;i++) {
        if(inspect) memset(&e,0xa5,sizeof e);
        assert(!aw_decode(q->server,q->packet+1+at,BYTES-at,NULL,0,&e));
        if(inspect) event(&e,i);
        at+=e.size;
    }
    assert(at==BYTES);
}
static void reject(Channel *q,int want) {
    AWStats pre,post;
    unsigned char packet[BYTES+2];
    AWOutput out={.data=q->packet+1,.capacity=BYTES,.size=999,.fd_count=7};
    memcpy(packet,q->packet,sizeof packet);
    assert(!aw_stats(q->client,&pre));
    assert(aw_encode_words(q->client,q->schema,&q->sender,q->span,N,&out)==want);
    assert(!aw_stats(q->client,&post) && !memcmp(&pre,&post,sizeof pre));
    assert(!memcmp(packet,q->packet,sizeof packet) && out.size==999 && out.fd_count==7);
}
static int32_t visit(void *count,const AWEvent *e) {
    int *pos=count;
    event(e,(*pos)++ % N);
    return 0;
}
static void socket_check(Channel *q) {
    int pair[2],seen=0;uint32_t used=0;
    assert(!socketpair(AF_UNIX,SOCK_STREAM,0,pair));
    AWStream *c=aws_open(q->client,pair[0]),*s=aws_open(q->server,pair[1]);
    assert(c && s);
    AWWordSpan saved=q->span[DAMAGE];
    q->span[DAMAGE].index=ID(destroy);
    assert(aws_send_words(c,q->schema,&q->sender,q->span,N)==AW_TYPE);
    q->span[DAMAGE]=saved;
    int queued=0,rc;
    while(!(rc=aws_send_words(c,q->schema,&q->sender,q->span,N))) queued++;
    assert(rc==AW_AGAIN && queued>0);
    for(int k=0;k<1024 && seen<queued*N;k++){
        rc=aws_flush(c);assert(rc==AW_OK || rc==AW_AGAIN);
        rc=aws_dispatch(s,128,visit,&seen,&used);assert(rc==AW_OK || rc==AW_AGAIN);
    }
    assert(seen==queued*N);
    assert(!aws_send_words(c,q->schema,&q->sender,q->span,N));
    assert(!aws_flush(c) && !aws_dispatch(s,N,visit,&seen,&used));
    assert(seen==(queued+1)*N && used==N);
    aws_close(s);aws_close(c);
    close(pair[0]);close(pair[1]);
}
static void boundaries(Channel *q) {
    AWWordSpan saved=q->span[DAMAGE];
    for (int i=0;i<3;i++) {
        const uint32_t bad[]={ID(destroy),ID(frame),ID(attach)};
        q->span[DAMAGE].index=bad[i];
        reject(q,AW_TYPE);
    }
    q->span[DAMAGE]=saved;
    q->span[DAMAGE].count=1;
    reject(q,AW_TYPE);
    q->span[DAMAGE]=saved;
    q->sender.generation++;
    reject(q,AW_STALE);
    q->sender.generation--;
    const uint32_t *words=q->span[0].values;
    q->span[0].values=(const uint32_t *)(const void *)(q->packet+8);
    reject(q,AW_ALIAS);
    q->span[0].values=words;
    AWOutput out={.data=q->packet+1,.capacity=BYTES-1};
    assert(aw_encode_words(q->client,q->schema,&q->sender,q->span,N,&out)==AW_SIZE);
    assert(aw_encode_words(q->client,q->schema,&q->sender,q->span,0,&out)==AW_INVALID);
    assert(aw_encode_words(q->client,q->schema,&q->sender,q->span,AW_MAX_WORD_MESSAGES+1,&out)==AW_LIMIT);
    AWWordSpan max[AW_MAX_WORD_MESSAGES];
    for(unsigned i=0;i<AW_MAX_WORD_MESSAGES;i++) max[i]=q->span[DAMAGE];
    uint8_t exact[8*AW_MAX_WORD_MESSAGES];
    out=(AWOutput){.data=exact,.capacity=sizeof exact};
    assert(!aw_encode_words(q->client,q->schema,&q->sender,max,AW_MAX_WORD_MESSAGES,&out));
    assert(out.size==sizeof exact);
    AWEvent ev,before;
    memset(&ev,0xa5,sizeof ev);memcpy(&before,&ev,sizeof ev);
    for(unsigned i=0;i<24;i++) {
        assert(aw_decode(q->server,q->packet+1,i,NULL,0,&ev)==AW_MORE);
        assert(!memcmp(&before,&ev,sizeof ev));
    }
    /* Extra received descriptors are still pending for later frames. */
    assert(aw_decode(q->server,q->packet+1,BYTES,(const int32_t *)(void *)&ev,1,&ev)==AW_ALIAS);
    assert(!memcmp(&before,&ev,sizeof ev));
    assert(q->packet[0]==0x55 && q->packet[BYTES+1]==0x55);
}
static uint64_t now(void) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_MONOTONIC,&t));
    return UINT64_C(1000000000)*(uint64_t)t.tv_sec+(uint64_t)t.tv_nsec;
}
int main(void) {
    const AWSchema *schema=awp_wayland_schema();
    assert(schema && schema->abi==1);
    AWSchema generic=*schema;
    AWMessage *table=malloc(schema->messages*sizeof *table);
    assert(table);
    memcpy(table,schema->message_table,schema->messages*sizeof *table);
    for (uint32_t i=0;i<schema->messages;i++) table[i].flags&=~AW_WORDS;
    generic.message_table=table;
    Channel base={0},native={0},old={0};
    setup(&base,&generic,4);setup(&native,schema,4);setup(&old,schema,3);
    reject(&old,AW_VERSION);drop(&old);
    reject(&base,AW_TYPE);
    pack(&base,0);unpack(&base,1);
    for (int i=0;i<2;i++) {
        pack(&native,i);unpack(&native,1);
        assert(!memcmp(native.packet,base.packet,sizeof base.packet));
    }
    boundaries(&native);socket_check(&native);
    puts("trial,variant,operation,iterations,total_ns");
    for (int i=-24;i<240;i++) {
        for (int step=0;step<3;step++) {
            int v=((i+24)%3+(i%2?2-step:step))%3;
            Channel *q=v?&native:&base;
            int n=256;
            uint64_t b=now();
            for(int j=0;j<n;j++) pack(q,v==2);
            uint64_t d=now()-b;
            if (i>=0) printf("%d,%d,encode,%d,%" PRIu64 "\n",i,v,n,d);
            if (v!=2) {
                b=now();
                for(int j=0;j<n;j++) unpack(q,0);
                d=now()-b;
                if (i>=0) printf("%d,%d,decode,%d,%" PRIu64 "\n",i,v,n,d);
            }
            assert(!memcmp(native.packet,base.packet,sizeof base.packet));
        }
    }
    unpack(&native,1);drop(&native);drop(&base);free(table);
}
