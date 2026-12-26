/* Cross the generated C API into the Aether implementation with distinct
 * registries and intentionally unaligned wire buffers. */
#include "protocol.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#define OK(expr) assert((expr)==AW_OK)
#define P(name) awp_wayland_##name
#define F(name) AWP_wayland_##name

static AWRef lookup(AWConnection *c,uint32_t id) {
    AWRef value;
    OK(aw_lookup(c,id,&value));
    return value;
}
static AWBytes text(const char *p) {
    AWBytes b={(const uint8_t*)p,(uint32_t)strlen(p)};
    return b;
}
static AWStats stats(AWConnection *c) {
    AWStats s;
    OK(aw_stats(c,&s));
    return s;
}
static void check_failure(AWConnection *c,const AWOutput *frame,int expected) {
    AWEvent e,copy;
    memset(&e,0x55,sizeof e);
    memcpy(&copy,&e,sizeof e);
    AWStats before=stats(c);
    assert(aw_decode(c,frame->data,frame->size,frame->fds,frame->fd_count,&e)==expected);
    AWStats after=stats(c);
    assert(!memcmp(&e,&copy,sizeof e) && !memcmp(&before,&after,sizeof after));
}
static void deliver(AWConnection *c,AWOutput *out,AWEvent *event) {
    for (uint32_t k=0;k<out->size;++k)
        assert(aw_decode(c,out->data,k,out->fds,out->fd_count,event)==AW_MORE);
    OK(aw_decode(c,out->data,out->size,out->fds,out->fd_count,event));
    assert(event->size==out->size && event->fd_count==out->fd_count);
}
static int32_t imported(void *user,const AWEvent *e) {
    assert(e->index==F(ap_paint_request_import) && e->count==8);
    assert(e->args[0].value==4 && e->args[0].generation);
    assert(e->args[1].value==5 && e->args[1].version==1);
    assert(e->args[2].value==19 && e->args[3].size==2 && !memcmp(e->args[3].data,"hi",2));
    assert(e->args[4].size==3 && !memcmp(e->args[4].data,"a\0b",3));
    assert(e->args[5].value==512 && (int32_t)e->args[6].value==-7 && e->args[7].value==3);
    *(int *)user+=1;
    return 0;
}
static void churn(const AWSchema *p,AWOutput *out) {
    AWConnection *c=aw_open(p,AW_CLIENT,6),*s=aw_open(p,AW_SERVER,6);
    assert(c && s);
    AWRef d=lookup(c,1),sd=lookup(s,1),last={0};
    AWEvent e;
    /* All IDs have the same initial hash bucket. Erasing a middle entry
     * must not make the remainder of that cluster unreachable. */
    for (unsigned round=0;round<10000;++round) {
        uint32_t base=17+16*(round%11);
        for (unsigned j=0;j<5;++j) {
            OK(P(wl_display_request_sync)(c,&d,out,base+16*j));
            OK(aw_decode(s,out->data,out->size,0,0,&e));
        }
        assert(P(wl_display_request_sync)(c,&d,out,2)==AW_LIMIT);
        const unsigned order[]={2,0,4,1,3};
        for (unsigned j=0;j<5;++j) {
            uint32_t id=base+16*order[j];
            AWRef cb=lookup(s,id);
            assert(cb.generation!=last.generation);
            last=cb;
            OK(P(wl_callback_event_done)(s,&cb,out,round));
            OK(aw_decode(c,out->data,out->size,0,0,&e));
            assert(P(wl_display_request_sync)(c,&d,out,id)==AW_OBJECT);
            OK(P(wl_display_event_delete_id)(s,&sd,out,id));
            OK(aw_decode(c,out->data,out->size,0,0,&e));
        }
    }
    assert(stats(c).sent==50000 && stats(s).sent==100000);
    assert(stats(c).live==1 && stats(s).live==1 && !stats(c).retired && !stats(s).retired);
    aw_close(c);aw_close(s);
}

int main(void) {
    const AWSchema *p=P(schema)();
    assert(aw_abi()==AW_ABI && !aw_open(p,0,1) && !aw_open(p,AW_CLIENT,0));
    AWConnection *c=aw_open(p,AW_CLIENT,64),*s=aw_open(p,AW_SERVER,64);
    assert(c && s);
    uint8_t raw[65536]={0};
    AWOutput out={raw+1,65532,0,0,{0}};
    AWEvent e;
    AWRef d=lookup(c,1),sd=lookup(s,1),tmp;
    assert(d.generation==1 && d.iface==F(interface_wl_display));
    uint32_t v=55;
    OK(aw_negotiate(p,"ap_paint",7,&v));
    assert(v==2 && aw_negotiate(p,"ap_paint",0,&v)==AW_VERSION && v==2);
    assert(aw_negotiate(p,"absent",1,&v)==AW_TYPE);
    assert(P(wl_display_request_sync)(s,&sd,&out,2)==AW_TYPE);
    out.capacity=11;out.size=91;
    assert(P(wl_display_request_get_registry)(c,&d,&out,2)==AW_SIZE);
    assert(raw[1]==0 && out.size==91 && stats(c).live==1);
    out.capacity=65532;
    OK(P(wl_display_request_get_registry)(c,&d,&out,2));
    uint32_t reg[]={1,(12u<<16)|1u,2};
    assert(out.size==sizeof reg && !memcmp(out.data,reg,sizeof reg));
    deliver(s,&out,&e);
    check_failure(s,&out,AW_OBJECT);
    AWRef registry=lookup(c,2),sr=lookup(s,2);
    OK(P(wl_registry_event_global)(s,&sr,&out,91,text("ap_paint"),2));
    deliver(c,&out,&e);
    assert(e.args[0].value==91 && e.args[1].size==8 && e.args[2].value==2);
    AWBind bind={3,3,text("ap_paint")};
    assert(P(wl_registry_request_bind)(c,&registry,&out,91,bind)==AW_VERSION);
    bind.version=2;
    OK(P(wl_registry_request_bind)(c,&registry,&out,91,bind));
    assert(out.size==36);
    deliver(s,&out,&e);
    assert(e.args[1].value==3 && e.args[1].version==2 && e.args[1].size==8);
    AWRef paint=lookup(c,3),sp=lookup(s,3),surface;
    OK(aw_import(c,4,"wl_surface",1,&surface));
    OK(aw_import(s,4,"wl_surface",1,&tmp));
    assert(P(wl_surface_request_damage_buffer)(c,&surface,&out,1,2,3,4)==AW_VERSION);
    assert(P(wl_surface_request_attach)(c,&surface,&out,paint,0,0)==AW_TYPE);
    AWRef stale=surface;stale.generation+=1;
    AWBytes arr={(const uint8_t*)"a\0b",3};
    assert(P(ap_paint_request_import)(c,&paint,&out,stale,5,19,text("hi"),arr,512,-7,3)==AW_STALE);
    AWBytes bad={(const uint8_t*)"\xc0\x80",2};
    assert(P(ap_paint_request_import)(c,&paint,&out,surface,5,19,bad,arr,512,-7,3)==AW_FORMAT);
    assert(P(ap_paint_request_import)(c,&paint,&out,surface,5,-1,text("hi"),arr,512,-7,3)==AW_INVALID);
    assert(P(ap_paint_request_import)(c,&paint,&out,surface,AW_SERVER_ID,19,text("hi"),arr,512,-7,3)==AW_OBJECT);
    OK(P(ap_paint_request_import)(c,&paint,&out,surface,5,19,text("hi"),arr,512,-7,3));
    assert(out.size==44 && out.fd_count==1 && out.fds[0]==19);
    out.fd_count=0;check_failure(s,&out,AW_FDS);out.fd_count=1;
    out.data[22]=9;check_failure(s,&out,AW_FORMAT);out.data[22]=0;
    out.data[20]=0;check_failure(s,&out,AW_FORMAT);out.data[20]='h';
    memset(out.data+24,0xff,4);check_failure(s,&out,AW_SIZE);
    uint32_t n=3;memcpy(out.data+24,&n,4);
    out.data[23]=111;out.data[31]=111; /* arbitrary padding */
    deliver(s,&out,&e);
    int calls=0;
    awp_wayland_handlers handlers={0};
    handlers.user=&calls;handlers.on_ap_paint_request_import=imported;
    OK(P(dispatch)(&handlers,&e));assert(calls==1);
    assert(lookup(c,5).version==1 && lookup(s,5).version==1);
    AWRef image=lookup(c,5),si=lookup(s,5);
    OK(P(ap_image_event_presented)(s,&si,&out,71));
    uint8_t late[12];assert(out.size==12);memcpy(late,out.data,12);
    OK(P(ap_image_request_destroy)(c,&image,&out));
    deliver(s,&out,&e);
    assert(aw_decode(c,late,sizeof late,0,0,&e)==AW_IGNORED && e.size==12);
    assert(aw_lookup(c,5,&tmp)==AW_OBJECT && stats(c).retired==1);
    assert(P(wl_display_request_sync)(c,&d,&out,5)==AW_OBJECT);
    OK(P(wl_display_event_delete_id)(s,&sd,&out,5));
    deliver(c,&out,&e);
    check_failure(c,&out,AW_OBJECT);
    assert(P(ap_paint_event_image)(s,&sp,&out,11)==AW_OBJECT);
    OK(P(ap_paint_event_image)(s,&sp,&out,AW_SERVER_ID));
    deliver(c,&out,&e);
    si=lookup(s,AW_SERVER_ID);
    OK(P(ap_image_event_feedback)(s,&si,&out,arr));
    deliver(c,&out,&e);
    assert(aw_lookup(c,AW_SERVER_ID,&tmp)==AW_OBJECT && !stats(c).retired);
    AWRef nullref={0};AWBytes nil={0};
    OK(P(ap_paint_request_import)(c,&paint,&out,nullref,5,19,nil,nil,0,0,0));
    deliver(s,&out,&e);
    assert(!e.args[3].data && !e.args[3].size && !e.args[4].size);
    assert(lookup(c,5).generation!=image.generation);
    assert(P(ap_image_request_destroy)(c,&image,&out)==AW_STALE);
    AWBytes empty=text("");
    OK(P(ap_paint_event_failed)(s,&sp,&out,1,empty));
    deliver(c,&out,&e);
    assert(e.args[1].data && !e.args[1].size);
    AWBytes alias={out.data,1};out.data[0]='q';
    assert(P(ap_paint_event_failed)(s,&sp,&out,1,alias)==AW_ALIAS);
    memset(out.data,0,8);out.size=8;check_failure(c,&out,AW_SIZE);
    uint32_t hdr[]={1,8u<<16|0xffff};memcpy(out.data,hdr,8);
    check_failure(c,&out,AW_TYPE);
    OK(P(wl_display_event_error)(s,&sd,&out,paint,2,text("stopped")));
    deliver(c,&out,&e);
    assert((e.message->flags&AW_ERROR) && stats(c).failed && stats(s).failed);
    assert(P(wl_display_request_sync)(c,&d,&out,8)==AW_PROTOCOL);
    assert(aw_decode(s,0,0,0,0,&e)==AW_PROTOCOL);
    aw_close(s);aw_close(c);
    churn(p,&out);
    puts("{\"reuse_cycles\":50000,\"messages\":150000,\"live_after_churn\":1,\"dispatch\":true}");
    return 0;
}
