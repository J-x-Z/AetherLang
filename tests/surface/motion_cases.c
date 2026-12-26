// Compare repeated batches with scalar encoding for the complete generated
// fixed-word surface and the largest permitted extension message.
#include "protocol.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#ifdef NDEBUG
#error assertions required
#endif

enum { CAP=AW_MAX_WORD_MESSAGES, MAX_BYTES=CAP*(8+AW_MAX_ARGS*4) };
static void exercise(const AWSchema *p,uint32_t index) {
    const AWMessage *m=p->message_table+index;
    const AWInterface *owner=p->interface_table+m->owner;
    const uint32_t side=m->direction==AW_REQUEST?AW_CLIENT:AW_SERVER;
    AWConnection *tx=aw_open(p,side,8),*rx=aw_open(p,side==AW_CLIENT?AW_SERVER:AW_CLIENT,8);
    AWRef sender,peer;
    assert(tx && rx && m->flags==AW_WORDS);
    assert(!aw_import(tx,17,owner->name,owner->version,&sender));
    assert(!aw_import(rx,17,owner->name,owner->version,&peer));
    _Alignas(8) uint8_t packet[MAX_BYTES+2],expected[8+AW_MAX_ARGS*4];
    uint32_t args[CAP][AW_MAX_ARGS];
    AWWordSpan spans[CAP];
    unsigned frame=8+4*m->count;
    memset(packet,0x5e,sizeof packet);
    for(uint32_t i=0;i<CAP;i++) {
        uint32_t *values=args[(i*29)&(CAP-1)];
        for(uint32_t j=0;j<m->count;j++) values[j]=0xfad0311bu^(i*7919u+j*277u);
        spans[i]=(AWWordSpan){index,m->count,m->count?values:NULL};
    }
    const uint32_t sizes[]={1,2,7,255,256};
    for(size_t j=0;j<sizeof sizes/sizeof sizes[0];j++) {
        const uint32_t count=sizes[j];
        _Alignas(8) AWOutput out={.data=packet+1,.capacity=count*frame,.size=11,.fd_count=29};
        const uint8_t after=packet[1+count*frame];
        assert(!aw_encode_words(tx,p,&sender,spans,count,&out));
        assert(out.size==count*frame && !out.fd_count && packet[0]==0x5e && packet[out.size+1]==after);
        for(uint32_t i=0;i<count;i++) {
            AWArg fields[AW_MAX_ARGS];
            for(uint32_t k=0;k<m->count;k++) fields[k]=aw_scalar(spans[i].values[k]);
            AWOutput item={.data=expected,.capacity=frame};
            assert(!aw_encode(tx,p,index,&sender,fields,m->count,&item));
            uint8_t *at=out.data+i*frame;
            assert(item.size==frame && !memcmp(expected,at,frame));
            AWEvent ev;
            assert(!aw_decode(rx,at,out.size-i*frame,NULL,0,&ev));
            assert(ev.index==index && ev.size==frame && !ev.fd_count && ev.count==m->count);
            for(uint32_t k=0;k<m->count;k++) assert(ev.args[k].value==fields[k].value);
        }
    }
    AWStats a,b;
    assert(!aw_stats(tx,&a) && !aw_stats(rx,&b));
    assert(a.sent==2*b.received && a.bytes_out==2*b.bytes_in && !a.fds_out);
    aw_close(tx);
    aw_close(rx);
}

static void overlaps(const AWSchema *p) {
    AWConnection *tx=aw_open(p,AW_SERVER,8);
    AWRef r;
    assert(tx && !aw_import(tx,17,"wl_pointer",4,&r));
    enum { M=AWP_wayland_wl_pointer_event_motion };
    _Alignas(8) uint8_t storage[104],saved[104];
    uint32_t words[3]={1,2,3};
    AWWordSpan list[4]={{M,3,words},{M,3,words},{M,3,words}};
    memset(storage,0x55,sizeof storage);
    for(int off=-12;off<=60;off+=4) {
        // Offset -12 and 60 touch only the end of the source/destination.
        AWOutput out={.data=storage+16,.capacity=60,.size=7,.fd_count=9};
        list[1].values=(const uint32_t *)(const void *)(out.data+off);
        AWStats before,after;
        memcpy(saved,storage,sizeof storage);
        assert(!aw_stats(tx,&before));
        int rc=aw_encode_words(tx,p,&r,list,3,&out);
        if(off==-12 || off==60) {
            assert(!rc && out.size==60 && !out.fd_count);
        } else {
            assert(rc==AW_ALIAS && out.size==7 && out.fd_count==9);
            assert(!memcmp(saved,storage,sizeof storage));
            assert(!aw_stats(tx,&after) && !memcmp(&before,&after,sizeof before));
        }
    }
    AWOutput out={.data=storage,.capacity=60,.size=99,.fd_count=5};
    list[1].values=&out.size;
    assert(aw_encode_words(tx,p,&r,list,3,&out)==AW_ALIAS && out.size==99 && out.fd_count==5);
    list[1].values=words;
    out.data=(uint8_t *)(void *)&out;
    assert(aw_encode_words(tx,p,&r,list,3,&out)==AW_ALIAS && out.size==99);
    out.data=(uint8_t *)(void *)list;
    assert(aw_encode_words(tx,p,&r,list,3,&out)==AW_ALIAS);
    out.data=storage;
    list[1].index=AWP_wayland_wl_pointer_event_axis;
    assert(!aw_encode_words(tx,p,&r,list,3,&out));
    uint32_t tag;
    memcpy(&tag,storage+24,4);
    assert(tag==((20u<<16)|p->message_table[list[1].index].opcode));
    assert(!aw_retire(tx,&r));
    assert(aw_encode_words(tx,p,&r,list,3,&out)==AW_OBJECT);
    aw_close(tx);
}

int main(void) {
    const AWSchema *p=awp_wayland_schema();
    unsigned eligible=0;
    for(unsigned i=0;i<p->messages;i++) if(p->message_table[i].flags==AW_WORDS) {
        exercise(p,i);
        eligible++;
    }
    overlaps(p);
    const AWInterface owner={"ext",1,0,1,1,0};
    const AWMessage m={"wide",0,AW_REQUEST,0,1,0,AW_WORDS,0,32,0,128};
    AWField fields[32];
    for(unsigned k=0;k<32;k++) fields[k]=(AWField){.type=AW_UINT,.offset=4*k};
    const uint32_t dispatch[]={0};
    const AWSchema ext={AW_ABI,1,1,32,&owner,&m,fields,dispatch};
    exercise(&ext,0);
    printf("%u\n",eligible);
}
