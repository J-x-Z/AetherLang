#include "asurface.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned checks;
#define CHECK(expr) do { checks++; if (!(expr)) { \
    fprintf(stderr, "%s:%d failed: %s\n", __FILE__, __LINE__, #expr); exit(1); } } while (0)
#define OK(expr) CHECK((expr)==ASURF_OK)
#define ERR(expr, code) CHECK((expr)==ASURF_##code)

static ASurfaceRef create(ASurfaceRuntime *r, uint64_t id, uint32_t role,
                          const ASurfaceRef *parent, uint32_t flags) {
    ASurfaceRef s;
    OK(asurf_create(r,id,role,parent,flags,&s));
    CHECK(s.id==id && s.generation);
    return s;
}

static ASurfaceState setup(ASurfaceRuntime *r, ASurfaceRef s) {
    ASurfaceState a;
    OK(asurf_get_state(r,&s,ASURF_PENDING,&a));
    CHECK(a.buffer_scale==1 && a.fractional_scale==120 && a.input.full==1 && !a.opaque.full);
    a.logical_width=960; a.logical_height=540;
    a.physical_width=1920; a.physical_height=1080;
    a.geometry=(ASurfaceRect){-8,5,960,540};
    a.buffer_scale=2; a.fractional_scale=240;
    a.color_space=22; a.pixel_format=0x34325241; a.alpha_mode=ASURF_ALPHA_PREMULTIPLIED;
    a.extension_kind=5; a.extension_version=17; a.extension_bytes=64;
    for (unsigned i=0;i<64;i++) a.extension[i]=(uint8_t)(i*47u);
    a.opaque.count=1; a.opaque.rects[0]=(ASurfaceRect){4,4,8,8};
    a.input.full=0; a.input.count=1; a.input.rects[0]=(ASurfaceRect){20,30,40,50};
    OK(asurf_state(r,&s,&a));
    return a;
}

static ASurfaceReceipt commit(ASurfaceRuntime *r, ASurfaceRef s) {
    ASurfaceReceipt tx;
    OK(asurf_commit(r,&s,&tx));
    CHECK(tx.ticket!=0);
    return tx;
}

static ASurfaceFrame snapshot(ASurfaceRuntime *r, uint64_t ticket) {
    ASurfaceFrame f;
    OK(asurf_frame(r,ticket,&f));
    CHECK(f.ticket==ticket);
    return f;
}

static unsigned refs(ASurfaceRuntime *r, ASurfaceRef key) {
    uint32_t n=99;
    OK(asurf_refs(r,&key,&n));
    return n;
}

static ASurfaceRelease finish(ASurfaceRuntime *r, uint64_t t) {
    ASurfaceRelease release;
    if (!snapshot(r,t).complete) OK(asurf_complete(r,t));
    OK(asurf_release(r,t,&release));
    OK(asurf_retire(r,t));
    return release;
}

static ASurfaceStats stats(ASurfaceRuntime *r) {
    ASurfaceStats value;
    OK(asurf_stats(r,&value));
    return value;
}

static void close_runtime(ASurfaceRuntime *r) {
    ASurfaceStats v=stats(r);
    CHECK(!v.surfaces && !v.buffers && !v.frames && v.reserved_bytes>0);
    CHECK(v.commits==v.presented+v.discarded && v.released==v.commits);
    OK(asurf_drop(r));
}

static void identity(void) {
    CHECK(asurf_abi()==ASURF_ABI);
    CHECK(!asurf_new(0,1,1) && !asurf_new(2,65536,1) && !asurf_new(1,4,0));
    ASurfaceRuntime *r=asurf_new(64,3,3);
    CHECK(r);
    ASurfaceRef w[64], invalid={4,0};
    ERR(asurf_create(r,0,ASURF_TOPLEVEL,NULL,0,&w[0]),INVALID);
    ERR(asurf_create(r,1,ASURF_SUBSURFACE,NULL,0,&w[0]),INVALID);
    ERR(asurf_create(r,1,ASURF_POPUP,&invalid,0,&w[0]),STALE);
    w[0]=create(r,UINT64_MAX,ASURF_WAYLAND,NULL,0);
    ERR(asurf_create(r,w[0].id,ASURF_TOPLEVEL,NULL,0,&w[1]),BUSY);
    ERR(asurf_role(r,w,ASURF_SUBSURFACE,w,0),INVALID);
    OK(asurf_role(r,w,ASURF_TOPLEVEL,NULL,0));
    ERR(asurf_role(r,w,ASURF_POPUP,NULL,0),STATE);
    for (unsigned i=1;i<64;i++) w[i]=create(r,(uint64_t)i*64,ASURF_SUBSURFACE,w+i-1,0);
    ASurfaceRef extra;
    ERR(asurf_create(r,300,ASURF_SUBSURFACE,w+63,0,&extra),LIMIT);
    ERR(asurf_create(r,300,ASURF_WINDOWS,NULL,0,&extra),FULL);
    ERR(asurf_destroy(r,w),BUSY);
    ERR(asurf_drop(r),BUSY);
    ASurfaceReceipt child=commit(r,w[63]);
    ASurfaceReceipt root=commit(r,w[0]);
    CHECK(root.members==2 && snapshot(r,child.ticket).transaction==root.transaction);
    OK(asurf_present(r,root.transaction,0));
    finish(r,root.ticket); finish(r,child.ticket);
    for (unsigned i=64;i>0;i--) OK(asurf_destroy(r,w+i-1));
    for (unsigned role=ASURF_WINDOWS;role<=ASURF_OFFSCREEN;role++) {
        ASurfaceRef fresh=create(r,w[0].id,role,NULL,0);
        CHECK(fresh.generation>w[0].generation);
        ERR(asurf_destroy(r,w),STALE);
        OK(asurf_destroy(r,&fresh));
    }
    close_runtime(r);
}

static void backpressure(void) {
    ASurfaceRuntime *r=asurf_new(1,2,1);
    ASurfaceRef s=create(r,1,ASURF_WAYLAND,NULL,0), a={7,1}, b={7,2}, bad={8,0};
    ASurfaceReceipt out={5,4,3,2,1}, unchanged=out;
    ERR(asurf_attach(r,&s,&bad,0),INVALID);
    OK(asurf_attach(r,&s,&a,0));
    OK(asurf_request_frame(r,&s,100));
    ERR(asurf_commit(r,&s,&out),RANGE);
    CHECK(!memcmp(&out,&unchanged,sizeof out) && refs(r,a)==0);
    ASurfaceState state=setup(r,s), wrong=state;
    wrong.transform=8; ERR(asurf_state(r,&s,&wrong),INVALID);
    wrong=state; wrong.extension_bytes=65; ERR(asurf_state(r,&s,&wrong),INVALID);
    wrong=state; wrong.opaque.count=9; ERR(asurf_state(r,&s,&wrong),INVALID);
    wrong=state; wrong.buffer_scale=0; ERR(asurf_state(r,&s,&wrong),INVALID);
    ASurfaceReceipt tx=commit(r,s);
    ASurfaceFrame f=snapshot(r,tx.ticket);
    CHECK(!memcmp(&state,&f.state,sizeof state) && f.callback_count==1);
    ERR(asurf_request_frame(r,&s,100),BUSY);
    OK(asurf_attach(r,&s,&b,0)); OK(asurf_request_frame(r,&s,101));
    ERR(asurf_commit(r,&s,&out),FULL);
    CHECK(!memcmp(&out,&unchanged,sizeof out) && refs(r,a)==1 && refs(r,b)==0);
    OK(asurf_present(r,tx.transaction,1));
    OK(asurf_complete(r,tx.ticket));
    ASurfaceRelease release;
    OK(asurf_release(r,tx.ticket,&release));
    CHECK(release.emit==1 && refs(r,a)==0 && refs(r,b)==0);
    ERR(asurf_retire(r,tx.ticket),BUSY);
    ASurfaceReceipt second=commit(r,s);
    f=snapshot(r,second.ticket);
    CHECK(f.buffer.generation==2 && f.callback_count==1 && !(f.flags&ASURF_CHANGED));
    ASurfaceCallbacks cb;
    ERR(asurf_callbacks(r,second.ticket,&cb),BUSY);
    OK(asurf_callbacks(r,tx.ticket,&cb)); CHECK(cb.count==1 && cb.ids[0]==100);
    ERR(asurf_callbacks(r,tx.ticket,&cb),EMPTY);
    OK(asurf_callbacks(r,second.ticket,&cb)); CHECK(cb.ids[0]==101);
    OK(asurf_detach(r,&s));
    ERR(asurf_commit(r,&s,&out),FULL);
    CHECK(!memcmp(&out,&unchanged,sizeof out));
    OK(asurf_retire(r,tx.ticket));
    ASurfaceReceipt detach=commit(r,s);
    CHECK(detach.ticket!=tx.ticket);
    ERR(asurf_frame(r,tx.ticket,&f),STALE);
    ERR(asurf_complete(r,tx.ticket),STALE);
    ERR(asurf_frame(r,UINT64_MAX,&f),STALE);
    f=snapshot(r,detach.ticket);
    CHECK((f.flags&ASURF_DETACHED) && !f.buffer.id);
    ERR(asurf_present(r,detach.transaction,4),BUSY);
    OK(asurf_present(r,second.transaction,2));
    OK(asurf_present(r,detach.transaction,4));
    CHECK(!finish(r,detach.ticket).emit && finish(r,second.ticket).emit);
    CHECK(stats(r).peak_frames==2);
    OK(asurf_destroy(r,&s));close_runtime(r);
}

static void shared(void) {
    ASurfaceRuntime *r=asurf_new(3,8,4);
    ASurfaceRef x=create(r,7,ASURF_TOPLEVEL,NULL,0);
    ASurfaceRef y=create(r,10,ASURF_POPUP,&x,0);
    ASurfaceRef b={UINT64_C(0x1100000001),UINT64_C(0x2200000002)}, next={b.id,b.generation+1};
    setup(r,x);setup(r,y);
    OK(asurf_attach(r,&x,&b,1001)); ASurfaceReceipt a=commit(r,x);
    OK(asurf_attach(r,&x,&b,1002)); ASurfaceReceipt c=commit(r,x);
    OK(asurf_attach(r,&y,&b,0)); ASurfaceReceipt d=commit(r,y);
    OK(asurf_attach(r,&y,&next,0)); ASurfaceReceipt e=commit(r,y);
    CHECK(refs(r,b)==3 && refs(r,next)==1);
    ERR(asurf_acquire(r,a.ticket,1002),SYNC);
    ERR(asurf_complete(r,a.ticket),SYNC);
    ERR(asurf_present(r,a.transaction,12),SYNC);
    OK(asurf_acquire(r,a.ticket,1001)); ERR(asurf_acquire(r,a.ticket,1001),STATE);
    OK(asurf_complete(r,a.ticket)); ERR(asurf_complete(r,a.ticket),STATE);
    ASurfaceRelease rel={{99,98},97,96}, before=rel;
    ERR(asurf_release(r,a.ticket,&rel),BUSY);
    CHECK(!memcmp(&rel,&before,sizeof rel));
    OK(asurf_present(r,a.transaction,12)); ERR(asurf_present(r,a.transaction,12),STATE);
    OK(asurf_discard(r,c.transaction)); /* abandon before the acquire fence */
    OK(asurf_present(r,d.transaction,15)); OK(asurf_present(r,e.transaction,17));
    ERR(asurf_release(r,d.ticket,&rel),BUSY);
    CHECK(finish(r,d.ticket).remaining==2);
    CHECK(finish(r,e.ticket).emit==1 && refs(r,b)==2);
    CHECK(finish(r,a.ticket).remaining==1);
    OK(asurf_complete(r,c.ticket));OK(asurf_release(r,c.ticket,&rel));
    CHECK(rel.emit && !rel.remaining && rel.buffer.id==b.id && rel.buffer.generation==b.generation);
    ERR(asurf_release(r,c.ticket,&rel),STATE); OK(asurf_retire(r,c.ticket));
    ASurfaceReceipt unchanged=commit(r,y);
    ASurfaceFrame f=snapshot(r,unchanged.ticket);
    CHECK(f.buffer.generation==next.generation && !(f.flags&ASURF_ATTACHED) && refs(r,next)==0);
    OK(asurf_present(r,unchanged.transaction,18));CHECK(!finish(r,unchanged.ticket).emit);
    CHECK(stats(r).buffer_releases==2 && stats(r).acquire_waits==1);
    OK(asurf_destroy(r,&y));OK(asurf_destroy(r,&x));close_runtime(r);
}

static void synchronized_tree(void) {
    ASurfaceRuntime *r=asurf_new(5,10,3);
    ASurfaceRef parent=create(r,1,ASURF_TOPLEVEL,NULL,0);
    ASurfaceRef child=create(r,6,ASURF_SUBSURFACE,&parent,0);
    ASurfaceRef nested=create(r,11,ASURF_SUBSURFACE,&child,ASURF_DESYNC);
    ASurfaceRef free_child=create(r,16,ASURF_SUBSURFACE,&parent,ASURF_DESYNC);
    ASurfaceRef x={9,1},y={20,1};
    ASurfaceState state=setup(r,child), current;
    setup(r,nested);
    ASurfaceRect box={1,2,4,5};
    OK(asurf_damage(r,&child,&box,ASURF_LOGICAL));
    OK(asurf_attach(r,&child,&x,37)); OK(asurf_request_frame(r,&child,1));
    ASurfaceReceipt a=commit(r,child);
    CHECK(a.phase==ASURF_CACHED && !a.transaction && !a.members);
    ASurfaceCallbacks callbacks;
    ERR(asurf_callbacks(r,a.ticket,&callbacks),BUSY);
    ERR(asurf_present(r,a.ticket,40),STATE);
    ERR(asurf_complete(r,a.ticket),STATE);
    OK(asurf_acquire(r,a.ticket,37));
    OK(asurf_request_frame(r,&child,2)); box.x=32;
    OK(asurf_damage(r,&child,&box,ASURF_PHYSICAL));
    ASurfaceReceipt b=commit(r,child);
    CHECK(b.superseded==a.ticket && b.phase==ASURF_CACHED && refs(r,x)==1);
    ASurfaceFrame f=snapshot(r,a.ticket);
    CHECK(f.phase==ASURF_DISCARDED && f.complete && f.callback_count==0);
    CHECK(!finish(r,a.ticket).emit && refs(r,x)==1);
    f=snapshot(r,b.ticket);
    CHECK(f.damage.count==2 && f.callback_count==2 && f.ready && f.acquire==37);
    CHECK((f.flags&ASURF_MERGED) && (f.flags&ASURF_ATTACHED) && f.parent.id==parent.id);
    OK(asurf_get_state(r,&child,ASURF_COMMITTED,&current));CHECK(!current.physical_width);
    state.geometry.x=100;OK(asurf_state(r,&child,&state)); /* newer pending change */
    OK(asurf_attach(r,&nested,&y,87));
    ASurfaceReceipt c=commit(r,nested);
    CHECK(c.phase==ASURF_CACHED);
    ASurfaceReceipt other=commit(r,free_child);
    CHECK(other.members==1);
    OK(asurf_present(r,other.transaction,20));finish(r,other.ticket);
    ASurfaceReceipt tx=commit(r,parent);
    CHECK(tx.ticket==tx.transaction && tx.members==3);
    uint64_t tickets[3]={99,99,99}; uint32_t count=0;
    OK(asurf_batch(r,tx.transaction,NULL,0,&count)); CHECK(count==3);
    ERR(asurf_batch(r,tx.transaction,tickets,2,&count),FULL);
    CHECK(count==3 && tickets[0]==99 && tickets[1]==99);
    OK(asurf_batch(r,tx.transaction,tickets,3,&count));
    CHECK(tickets[0]==tx.ticket && tickets[1]==b.ticket && tickets[2]==c.ticket);
    ERR(asurf_present(r,b.ticket,22),STATE);
    ERR(asurf_present(r,tx.transaction,22),SYNC);
    for(unsigned i=0;i<count;i++) {
        f=snapshot(r,tickets[i]);
        CHECK(f.transaction==tx.transaction && f.phase==ASURF_COMMITTED && !f.presented_ns);
    }
    OK(asurf_get_state(r,&child,ASURF_COMMITTED,&current));CHECK(current.geometry.x==-8);
    OK(asurf_get_state(r,&child,ASURF_PENDING,&current));CHECK(current.geometry.x==100);
    OK(asurf_acquire(r,c.ticket,87)); OK(asurf_present(r,tx.transaction,99));
    CHECK(snapshot(r,c.ticket).presented_ns==99);
    ERR(asurf_batch(r,tx.transaction,tickets,3,&count),STATE);
    OK(asurf_callbacks(r,b.ticket,&callbacks));
    CHECK(callbacks.count==2 && callbacks.ids[0]==1 && callbacks.ids[1]==2);
    CHECK(callbacks.surface.id==child.id && callbacks.surface.generation==child.generation);
    finish(r,tx.ticket);CHECK(finish(r,b.ticket).emit && finish(r,c.ticket).emit);

    /* Switching out of inherited synchronization releases even a cached
       grandchild with no explicit commit on its direct parent. */
    ASurfaceReceipt waiting=commit(r,nested), latched;
    OK(asurf_sync(r,&child,0,&latched));
    CHECK(latched.ticket==waiting.ticket && latched.members==1);
    OK(asurf_present(r,latched.transaction,100));finish(r,latched.ticket);
    ASurfaceReceipt direct=commit(r,child);
    CHECK(direct.members==1 && snapshot(r,direct.ticket).state.geometry.x==100);
    OK(asurf_present(r,direct.transaction,101));finish(r,direct.ticket);
    OK(asurf_sync(r,&child,1,&latched)); CHECK(!latched.ticket);
    OK(asurf_attach(r,&child,&x,0));
    ASurfaceReceipt first=commit(r,child);
    OK(asurf_attach(r,&child,&y,111));
    ASurfaceReceipt second=commit(r,child);
    CHECK(second.superseded==first.ticket && refs(r,x)==1 && refs(r,y)==1);
    CHECK(finish(r,first.ticket).emit && refs(r,y)==1);
    OK(asurf_sync(r,&child,0,&latched)); CHECK(latched.ticket==second.ticket);
    OK(asurf_discard(r,latched.transaction)); CHECK(finish(r,latched.ticket).emit);
    CHECK(stats(r).merged==2);
    OK(asurf_destroy(r,&free_child));OK(asurf_destroy(r,&nested));
    OK(asurf_destroy(r,&child));OK(asurf_destroy(r,&parent));close_runtime(r);
}

static void stale_objects(void) {
    ASurfaceRuntime *r=asurf_new(2,4,2);
    ASurfaceRef old=create(r,2,ASURF_TOPLEVEL,NULL,0);
    ASurfaceRef child=create(r,4,ASURF_SUBSURFACE,&old,0), x={9,3}, y={9,4};
    setup(r,old);setup(r,child);
    OK(asurf_attach(r,&old,&x,0));OK(asurf_request_frame(r,&old,777));
    ASurfaceReceipt a=commit(r,old);
    OK(asurf_attach(r,&child,&x,123));
    for (unsigned i=0;i<8;i++) OK(asurf_request_frame(r,&child,10+i));
    ERR(asurf_request_frame(r,&child,90),FULL);
    ASurfaceReceipt cached=commit(r,child);
    ERR(asurf_request_frame(r,&child,92),FULL);
    OK(asurf_destroy(r,&child));
    ASurfaceFrame f=snapshot(r,cached.ticket);
    CHECK((f.flags&ASURF_ORPHAN) && f.phase==ASURF_DISCARDED && f.complete);
    CHECK(finish(r,cached.ticket).remaining==1);
    OK(asurf_request_frame(r,&old,99)); OK(asurf_destroy(r,&old));
    ASurfaceRef fresh=create(r,2,ASURF_TOPLEVEL,NULL,0);
    CHECK(fresh.generation!=old.generation);
    setup(r,fresh);
    ERR(asurf_attach(r,&old,&y,0),STALE);
    OK(asurf_attach(r,&fresh,&y,0)); OK(asurf_request_frame(r,&fresh,777));
    ASurfaceReceipt b=commit(r,fresh);
    ASurfaceCallbacks cb, before;
    memset(&cb,0xb3,sizeof cb); before=cb;
    ERR(asurf_callbacks(r,a.ticket,&cb),STALE);
    CHECK(!memcmp(&before,&cb,sizeof cb));
    OK(asurf_present(r,b.transaction,57));
    OK(asurf_callbacks(r,b.ticket,&cb));CHECK(cb.surface.generation==fresh.generation && cb.ids[0]==777);
    CHECK(snapshot(r,a.ticket).flags&ASURF_ORPHAN);
    OK(asurf_present(r,a.transaction,42));
    CHECK(finish(r,a.ticket).buffer.generation==3 && refs(r,y)==1);
    OK(asurf_destroy(r,&fresh));
    CHECK(finish(r,b.ticket).buffer.generation==4);
    CHECK(stats(r).cancelled==10 && stats(r).callbacks==1);
    close_runtime(r);
}

static void geometry(void) {
    ASurfaceRuntime *r=asurf_new(1,2,1);
    ASurfaceRef s=create(r,1,ASURF_OFFSCREEN,NULL,0), b={4,1};
    ASurfaceState a=setup(r,s), current;
    a.logical_width=7; a.logical_height=5;
    a.fractional_scale=180; a.buffer_scale=1;
    const ASurfaceRect expected[]={{0,1,7,6},{1,0,6,7},{4,1,7,6},{1,4,6,7},
                                   {4,1,7,6},{1,4,6,7},{0,1,7,6},{1,0,6,7}};
    for (unsigned t=0;t<8;t++) {
        a.transform=t; a.physical_width=(t&1)?8:11; a.physical_height=(t&1)?11:8;
        ASurfaceRect logical={-1,1,5,3}, physical={(int)a.physical_width-2,(int)a.physical_height-1,40,8};
        OK(asurf_damage(r,&s,&logical,ASURF_LOGICAL)); /* before final scale */
        OK(asurf_damage(r,&s,&logical,ASURF_LOGICAL));
        OK(asurf_damage(r,&s,&physical,ASURF_PHYSICAL));
        OK(asurf_state(r,&s,&a));
        OK(asurf_attach(r,&s,&b,0));
        ASurfaceReceipt tx=commit(r,s);
        ASurfaceFrame f=snapshot(r,tx.ticket);
        CHECK(f.damage.count==2 && !f.damage.full);
        CHECK(!memcmp(&f.damage.rects[0],&expected[t],sizeof logical));
        CHECK(f.damage.rects[1].width==2 && f.damage.rects[1].height==1);
        CHECK(f.state.extension[63]==a.extension[63] && !memcmp(&a,&f.state,sizeof a));
        OK(asurf_present(r,tx.transaction,t));CHECK(finish(r,tx.ticket).emit);
    }
    for (unsigned j=0;j<9;j++) {
        ASurfaceRect q={(int)(j%3),(int)(j/3),1,1};
        OK(asurf_damage(r,&s,&q,ASURF_LOGICAL));
    }
    ASurfaceReceipt overflow=commit(r,s);
    ASurfaceFrame f=snapshot(r,overflow.ticket);
    CHECK(f.damage.full && !f.damage.count && (f.flags&ASURF_DAMAGE_FALLBACK));
    OK(asurf_present(r,overflow.transaction,17)); finish(r,overflow.ticket);
    a.transform=0;
    a.logical_width=a.logical_height=INT32_MAX;
    a.physical_width=a.physical_height=INT32_MAX;
    ASurfaceRect huge={INT32_MIN,INT32_MIN,UINT32_MAX,UINT32_MAX};
    OK(asurf_state(r,&s,&a)); OK(asurf_damage(r,&s,&huge,ASURF_LOGICAL));
    ASurfaceReceipt large=commit(r,s); f=snapshot(r,large.ticket);
    CHECK(f.damage.count==1 && f.damage.rects[0].width==INT32_MAX && f.damage.rects[0].height==INT32_MAX);
    OK(asurf_present(r,large.transaction,18));finish(r,large.ticket);
    OK(asurf_detach(r,&s)); OK(asurf_request_frame(r,&s,3));
    a.geometry.x=88; OK(asurf_state(r,&s,&a)); OK(asurf_cancel(r,&s));
    OK(asurf_get_state(r,&s,ASURF_PENDING,&current)); CHECK(current.geometry.x==-8);
    ASurfaceReceipt last=commit(r,s);
    f=snapshot(r,last.ticket);
    CHECK(!f.callback_count && !(f.flags&ASURF_DETACHED) && !f.damage.count && !f.damage.full);
    OK(asurf_present(r,last.transaction,19));finish(r,last.ticket);
    CHECK(stats(r).cancelled==1 && stats(r).full_damage==1);
    OK(asurf_destroy(r,&s));close_runtime(r);
}

int main(void) {
    identity(); backpressure(); shared(); synchronized_tree(); stale_objects(); geometry();
    printf("{\"checks\":%u,\"transforms\":8,\"depth\":64,\"state_bytes\":%zu,\"frame_bytes\":%zu}\n",
           checks,sizeof(ASurfaceState),sizeof(ASurfaceFrame));
    return 0;
}
