#include "asurface_plan.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned checks;
#define CHECK(x) do { ++checks; if (!(x)) { \
    fprintf(stderr,"line %d: %s\n",__LINE__,#x); exit(1); } } while (0)
#define OK(x) CHECK((x)==0)

static ASurfacePlanConfig config(uint32_t t,uint32_t w,uint32_t h) {
    return (ASurfacePlanConfig){{5,9},{7,5,7,5,1,120,t,83,2,ASURF_ALPHA_OPAQUE},
                               9,w,h,ASPLAN_BGRA8,ASPLAN_RGBA8,2};
}
static ASurfacePlanInput current(const ASurfacePlanConfig *c) {
    return (ASurfacePlanInput){.surface=c->surface,.buffer={13,4},.ticket=1,.transaction=1,
        .phase=ASURF_COMMITTED,.ready=1,.flags=ASURF_ATTACHED,.layout=c->layout};
}
static void finish(ASurfacePlan *p,ASurfacePlanInput *in,ASurfacePlanTarget *t,
                   const ASurfacePlanStep *step) {
    in->phase=ASURF_PRESENTED;in->complete=1;
    OK(asurf_plan_ack(p,step,in));
    t->base_ticket=in->ticket++;
    in->transaction=in->ticket;in->phase=ASURF_COMMITTED;in->complete=0;
}

/* Independent destination -> source oracle for every single dirty source pixel.
   Also verify the compiled affine coefficients against the same coordinates. */
static void coordinates(uint32_t transform,uint32_t w,uint32_t h) {
    ASurfacePlanConfig c=config(transform,w,h);
    ASurfacePlan *p=NULL;
    OK(asurf_plan_new(&c,&p));
    ASurfacePlanInput in=current(&c);
    ASurfacePlanTarget t={{88,3},16,0};
    ASurfacePlanStep s;
    OK(asurf_plan_stage(p,&in,&t,&s));
    CHECK((s.flags&ASPLAN_FULL) && s.pixels==w*h);
    finish(p,&in,&t,&s);
    in.damage.count=1;
    for (unsigned v=0;v<5;v++) for (unsigned u=0;u<7;u++) {
        in.damage.rects[0]=(ASurfaceRect){(int)u,(int)v,1,1};
        OK(asurf_plan_stage(p,&in,&t,&s));
        unsigned touched=0;
        CHECK(s.count<=1);
        for (uint32_t y=0;y<h;y++) for (uint32_t x=0;x<w;x++) {
            unsigned a=transform>=4?w-1-x:x;
            unsigned sx=a,sy=y;
            switch (transform&3) {
                case 0: sx=(a*7+3)/w;sy=(y*5+2)/h;break;
                case 1: sx=6-y;sy=a;break;
                case 2: sx=6-a;sy=4-y;break;
                case 3: sx=y;sy=4-a;break;
            }
            if (transform) {
                ASurfacePlanKernel k=s.kernel;
                CHECK(((int)x*k.xx+(int)y*k.xy+k.tx)==(int)sx*65536);
                CHECK(((int)x*k.yx+(int)y*k.yy+k.ty)==(int)sy*65536);
            }
            ASurfaceRect r=s.clips[0];
            int inside=s.count && x-(unsigned)r.x<r.width && y-(unsigned)r.y<r.height;
            CHECK(inside==(sx==u && sy==v));
            touched+=inside;
        }
        CHECK(touched==s.pixels && (s.action==ASPLAN_KEEP)==(!touched));
        finish(p,&in,&t,&s);
    }
    OK(asurf_plan_drop(p));
}

static void invariants(void) {
    ASurfacePlan *p=NULL;
    ASurfacePlanConfig c=config(1,7,5);
    CHECK(asurf_plan_new(&c,&p)==ASPLAN_FALLBACK && !p);
    c=config(0,7,5); c.target_color_space++;
    CHECK(asurf_plan_new(&c,&p)==ASPLAN_FALLBACK);
    c=config(0,7,5);c.layout.alpha_mode=ASURF_ALPHA_UNSPECIFIED;
    CHECK(asurf_plan_new(&c,&p)==ASPLAN_FALLBACK);
    c=config(0,7,5);c.source_format=55;
    CHECK(asurf_plan_new(&c,&p)==ASPLAN_FALLBACK);
    c=config(0,7,5);c.stride=UINT32_MAX;
    CHECK(asurf_plan_new(&c,&p)==ASURF_RANGE);
    c=config(0,7,5);
    OK(asurf_plan_new(&c,&p));
    ASurfacePlanTarget t={{88,3},16,0};
    ASurfacePlanInput in=current(&c);
    ASurfacePlanStep s,stale;
#define STAGE() asurf_plan_stage(p,&in,&t,&s)
    in.ready=0;CHECK(STAGE()==ASURF_SYNC);
    in.ready=1;in.phase=ASURF_CACHED;CHECK(STAGE()==ASURF_STATE);
    in.phase=ASURF_COMMITTED;in.flags|=ASURF_ORPHAN;CHECK(STAGE()==ASURF_STALE);
    in.flags=ASURF_ATTACHED;in.surface.generation++;CHECK(STAGE()==ASURF_STALE);
    in.surface=c.surface;in.extension_kind=3;CHECK(STAGE()==ASPLAN_FALLBACK);
    in.extension_kind=0;in.layout.fractional_scale=150;CHECK(STAGE()==ASPLAN_FALLBACK);
    in.layout=c.layout;in.layout.pixel_format++;CHECK(STAGE()==ASPLAN_FALLBACK);
    in.layout=c.layout;in.flags=0;CHECK(STAGE()==ASPLAN_FALLBACK);
    in.flags=ASURF_ATTACHED;
    OK(STAGE());stale=s;
    CHECK(asurf_plan_drop(p)==ASURF_BUSY && STAGE()==ASURF_BUSY);
    CHECK(asurf_plan_ack(p,&s,&in)==ASURF_BUSY);
    OK(asurf_plan_abort(p,&s));
    OK(STAGE());CHECK(asurf_plan_abort(p,&stale)==ASURF_STALE);
    stale=s;stale.clips[0].width++;
    CHECK(asurf_plan_check(p,&stale)==ASURF_STALE);
    finish(p,&in,&t,&s);
    uint64_t ticket=in.ticket;
    in.ticket=t.base_ticket;CHECK(STAGE()==ASURF_STALE);in.ticket=ticket;
    ++t.epoch;OK(STAGE());stale=s;
    OK(asurf_plan_unstage(p,&s));--t.epoch;
    in.flags=0;
    OK(STAGE());CHECK(asurf_plan_check(p,&stale)==ASURF_STALE);CHECK(s.action==ASPLAN_KEEP && !s.pixels && !(s.flags&ASPLAN_ATTACHED));
    finish(p,&in,&t,&s);
    in.damage.full=1;CHECK(STAGE()==ASPLAN_FALLBACK);
    in.flags=ASURF_ATTACHED;in.damage.full=0;
    OK(STAGE());CHECK(s.flags&ASPLAN_FULL);finish(p,&in,&t,&s);
    in.damage.full=1;OK(STAGE());CHECK(s.flags&ASPLAN_FULL);finish(p,&in,&t,&s);
    in.damage=(ASurfaceRegion){.count=1,.rects={{-1,0,1,1}}};
    CHECK(STAGE()==ASURF_RANGE);
    in.damage=(ASurfaceRegion){.count=4,.rects={{1,1,2,1},{4,1,1,1},{3,1,1,1},{6,4,1,1}}};
    OK(STAGE());CHECK(s.count==2 && s.pixels==5 && (s.flags&ASPLAN_JOINED));
    finish(p,&in,&t,&s);
    in.damage=(ASurfaceRegion){.count=2,.rects={{1,1,3,2},{2,2,2,2}}};
    OK(STAGE());CHECK(s.count==2 && s.pixels==10);
    finish(p,&in,&t,&s);
    in.damage=(ASurfaceRegion){0};
    t.texture.generation++;OK(STAGE());CHECK(s.flags&ASPLAN_FULL);finish(p,&in,&t,&s);
    t.epoch++;OK(STAGE());CHECK(s.flags&ASPLAN_FULL);finish(p,&in,&t,&s);
    t.epoch--;CHECK(STAGE()==ASURF_STALE);t.epoch++;
    in.buffer.generation++;OK(STAGE());CHECK(s.flags&ASPLAN_FULL);finish(p,&in,&t,&s);
    t.base_ticket--;OK(STAGE());CHECK(s.flags&ASPLAN_FULL);
    in.phase=ASURF_DISCARDED;in.complete=1;OK(asurf_plan_ack(p,&s,&in));
    t.base_ticket=in.ticket++;in.transaction=in.ticket;in.phase=ASURF_COMMITTED;in.complete=0;
    OK(STAGE());CHECK(s.flags&ASPLAN_FULL);finish(p,&in,&t,&s);
    in.buffer=(ASurfaceRef){0};in.flags=ASURF_DETACHED;
    OK(STAGE());CHECK(s.action==ASPLAN_HIDE && !s.pixels);finish(p,&in,&t,&s);
    in.flags=0;OK(STAGE());CHECK(s.action==ASPLAN_CONTROL);finish(p,&in,&t,&s);
    OK(asurf_plan_drop(p));
#undef STAGE
}

static void transaction(void) {
    ASurfaceRuntime *rt=asurf_new(2,6,2);
    ASurfaceRef parent,child,buffer={88,7};
    OK(asurf_create(rt,502,ASURF_TOPLEVEL,NULL,0,&parent));
    OK(asurf_create(rt,503,ASURF_SUBSURFACE,&parent,0,&child));
    ASurfacePlanMember members[2]={0};
    ASurfaceRef keys[]={parent,child};
    for (unsigned i=0;i<2;i++) {
        ASurfaceState state;
        OK(asurf_get_state(rt,keys+i,ASURF_PENDING,&state));
        state.physical_width=state.logical_width=7;
        state.physical_height=state.logical_height=5;
        state.pixel_format=7;state.alpha_mode=ASURF_ALPHA_OPAQUE;
        OK(asurf_state(rt,keys+i,&state));
        ASurfacePlanConfig c={keys[i],asurf_plan_layout(&state),7,7,5,ASPLAN_BGRA8,ASPLAN_BGRA8,0};
        OK(asurf_plan_new(&c,&members[i].plan));
        members[i].target=(ASurfacePlanTarget){{60+i,1},91,0};
    }
    for (unsigned pass=0;pass<3;++pass) {
        for (unsigned i=0;i<2;++i) {
            /* Last parent commit owns no new read lease. A blocked child must
               not destroy the parent's unchanged attachment during preflight. */
            if (pass!=2 || i) OK(asurf_attach(rt,keys+i,&buffer,i?17:0));
            OK(asurf_request_frame(rt,keys+i,30+pass*2+i));
        }
        ASurfaceReceipt a,b;
        OK(asurf_commit(rt,&child,&b));CHECK(b.phase==ASURF_CACHED);
        OK(asurf_commit(rt,&parent,&a));CHECK(a.members==2);
        uint64_t tickets[2];
        uint32_t count=0;
        CHECK(asurf_plan_batch(rt,a.transaction,members,tickets,1,&count)==ASURF_FULL && count==2);
        CHECK(asurf_plan_batch(rt,a.transaction,members,tickets,2,&count)==ASURF_SYNC);
        CHECK(asurf_present(rt,a.transaction,30)==ASURF_SYNC);
        OK(asurf_acquire(rt,b.ticket,17));
        OK(asurf_plan_batch(rt,a.transaction,members,tickets,2,&count));
        CHECK(count==2 && tickets[0]==a.ticket && tickets[1]==b.ticket);
        for (unsigned i=0;i<2;i++) {
            ASurfacePlanStep *s=&members[i].step;
            CHECK(s->ticket==tickets[i] && s->transaction==a.transaction && s->callback_count==1);
            CHECK(s->action==(pass?ASPLAN_KEEP:ASPLAN_DRAW));
        }
        OK(asurf_present(rt,a.transaction,77));
        for (unsigned i=0;i<2;i++) {
            ASurfacePlanMember *m=members+i;
            ASurfaceCallbacks callbacks;
            OK(asurf_callbacks(rt,tickets[i],&callbacks));
            CHECK(callbacks.count==1 && callbacks.ids[0]==30+pass*2+i);
            ASurfaceRelease release;
            CHECK(asurf_release(rt,tickets[i],&release)==ASURF_BUSY);
            CHECK(asurf_plan_finish(rt,m->plan,&m->step)==ASURF_BUSY);
            OK(asurf_complete(rt,tickets[i]));
            OK(asurf_plan_finish(rt,m->plan,&m->step));
            OK(asurf_release(rt,tickets[i],&release));
            CHECK(release.emit==i && release.remaining==(pass==2?0:1-i));
            OK(asurf_retire(rt,tickets[i]));
            m->target.base_ticket=tickets[i];
        }
    }
    ASurfaceStats st;
    OK(asurf_stats(rt,&st));
    CHECK(!st.buffers && !st.frames && st.callbacks==6 && st.released==6 && st.buffer_releases==3);
    OK(asurf_plan_drop(members[0].plan));OK(asurf_plan_drop(members[1].plan));
    OK(asurf_destroy(rt,&child));OK(asurf_destroy(rt,&parent));OK(asurf_drop(rt));
}

int main(void) {
    CHECK(asurf_plan_abi()==ASURF_PLAN_ABI && sizeof(ASurfacePlanStep)==304);
    CHECK(sizeof(ASurfacePlanConfig)==80 && sizeof(ASurfacePlanInput)==248);
    invariants();
    for (unsigned t=0;t<8;t++) coordinates(t,(t&1)?5:7,(t&1)?7:5);
    coordinates(0,13,8);coordinates(0,2,3);coordinates(0,14,10);
    transaction();
    printf("{\"checks\":%u}\n",checks);
}
