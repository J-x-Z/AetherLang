#include "input.generated.h"
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned checks;
#define CHECK(x) do { ++checks; if (!(x)) { \
    fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
#define N(a) ((uint32_t)(sizeof(a) / sizeof((a)[0])))

static void validate(void) {
    CHECK(ain_abi() == AIN_ABI && sizeof(AINEvent) == 224 && sizeof(AINPacket) == 240);
    CHECK(sizeof(AINBatch) == 16 && sizeof(AINPlan) == 128 && sizeof(AINStats) == 64);
    CHECK(ain_validate(NULL) == AIN_INVALID);
    const uint16_t allowed[] = {
        0, 1, 1, 6, 14, 0x71, 0x1c7, 7, 0x71, 0x71, 0x400, 0x1e70, 0x180, 0x181, 0x1000, 0
    };
    AINEvent e = {0};
    for (uint32_t k = 0; k < N(allowed); ++k) {
        for (uint32_t p = 0; p <= AIN_DONE+1; ++p) {
            e.kind = k; e.phase = p;
            CHECK(ain_validate(&e) == ((allowed[k] & (1u<<p)) ? AIN_OK : AIN_INVALID));
        }
    }
    e = (AINEvent){.kind=AIN_TEXT, .phase=AIN_COMMIT, .length=AIN_TEXT_BYTES};
    CHECK(!ain_validate(&e)); /* U+0000 is a scalar, not a terminator. */
    e.length++;
    CHECK(ain_validate(&e)==AIN_RANGE);
    const unsigned char invalid[][4] = {
        {0x80}, {0xc0,0x80}, {0xed,0xa0,0x80}, {0xf4,0x90,0x80,0x80}, {0xf0,0x90,0x80}
    };
    const unsigned lengths[] = {1,2,3,4,3};
    for (unsigned i=0;i<N(invalid);++i) {
        memcpy(e.text,invalid[i],4);e.length=lengths[i];
        CHECK(ain_validate(&e)==AIN_FORMAT);
    }
    e.length=0; e.flags=AIN_MORE;
    CHECK(ain_validate(&e)==AIN_INVALID);
    e.flags=8; CHECK(ain_validate(&e)==AIN_INVALID);
    e.flags=0; e.surface=1; CHECK(ain_validate(&e)==AIN_INVALID);
    e.surface=0; e.generation=1; CHECK(ain_validate(&e)==AIN_INVALID);
    e.generation=0;e.kind=AIN_RELATIVE;e.phase=AIN_UPDATE;e.length=1;
    CHECK(ain_validate(&e)==AIN_INVALID);
}

static void reduction(void) {
    AINPlan plan;
    AINPacket out[8];
    AINBatch b;
    CHECK(ain_plan(&plan,UINT64_C(1000000001))==AIN_RANGE);
    CHECK(!ain_plan(&plan,2));
    AINEvent v[5];
    for (uint32_t i=0;i<N(v);++i) {
        v[i]=(AINEvent){.time_ns=50+i,.surface=13,.generation=42,.kind=AIN_MOTION,
                        .x=i,.flags=AIN_MERGEABLE};
    }
    CHECK(!ain_batch(&plan,v,5,out,8,&b));
    CHECK(b.consumed==5 && b.packets==2 && b.merged==3 && b.groups==1);
    CHECK(out[0].first_ns==50 && out[0].event.time_ns==52 && out[0].sources==3);
    CHECK(out[0].event.x==2 && out[1].event.x==4);
    CHECK(ain_batch(&plan,v,5,out,1,&b)==AIN_FULL && b.consumed==3 && b.merged==2);
    CHECK(!ain_batch(&plan,v+3,2,out,1,&b) && out[0].sources==2);
    plan.mode[AIN_KEY]=AIN_SUM;
    CHECK(ain_batch(&plan,v,5,out,8,&b)==AIN_INVALID && b.consumed==0);
    plan.mode[AIN_KEY]=AIN_KEEP; plan.route[AIN_TOUCH]=0;
    CHECK(ain_batch(&plan,v,5,out,8,&b)==AIN_INVALID);
    CHECK(!ain_plan(&plan,0));
    CHECK(!ain_batch(&plan,v,5,out,8,&b) && b.packets==5);
    CHECK(!ain_plan(&plan,100));
    AINEvent second=v[1];
#define DIFFERENT(set) do { v[1]=second; set; \
    CHECK(!ain_batch(&plan,v,2,out,8,&b) && b.packets==2); } while (0)
    DIFFERENT(v[1].surface++); DIFFERENT(v[1].generation++); DIFFERENT(v[1].device++);
    DIFFERENT(v[1].stream++); DIFFERENT(v[1].code++); DIFFERENT(v[1].modifiers++);
    DIFFERENT(v[1].flags=0); DIFFERENT(v[1].flags|=AIN_BARRIER); DIFFERENT(v[1].time_ns=49);
    DIFFERENT(v[1].kind=AIN_RELATIVE);
#undef DIFFERENT
    v[1]=second;
    v[0].flags=AIN_BARRIER|AIN_MERGEABLE;
    CHECK(!ain_batch(&plan,v,2,out,8,&b) && b.packets==2);
    v[0].flags=AIN_MERGEABLE;
    for (unsigned i=0;i<2;i++) {
        v[i].kind=AIN_RELATIVE;v[i].x=-5;v[i].y=4;v[i].z=9;v[i].w=-3;
    }
    CHECK(!ain_batch(&plan,v,2,out,1,&b) && b.packets==1);
    const AINEvent *e=&out[0].event;
    CHECK(e->x==-10 && e->y==8 && e->z==18 && e->w==-6);
    v[1].z=INT64_MAX;
    CHECK(!ain_batch(&plan,v,2,out,8,&b) && b.packets==2 && e->x==-5 && e->z==9);
    v[1].z=0;v[1].w=INT64_MIN;
    CHECK(!ain_batch(&plan,v,2,out,8,&b) && b.packets==2 && e->w==-3);
    v[0].w=INT64_MAX;
    CHECK(!ain_batch(&plan,v,2,out,8,&b) && b.packets==1 && e->w==-1);
    for (unsigned i=0;i<4;i++) {
        v[i].kind=AIN_SCROLL;v[i].phase=i==0?AIN_BEGIN:i==3?AIN_END:AIN_UPDATE;
    }
    CHECK(!ain_batch(&plan,v,4,out,8,&b) && b.packets==3 && out[1].sources==2);
    v[3].kind=0;
    memset(out,0x77,sizeof out);
    CHECK(ain_batch(&plan,v,4,out,1,&b)==AIN_INVALID && b.consumed==0 && out[0].route==0x77777777);
}

static void pressure(unsigned mode) {
    AINQueue *q=ain_new(2,mode), *other=ain_new(1,mode);
    CHECK(q && other);
    AINPacket scratch[2];
    AINBatch b;
    uint32_t accepted;
    AINEvent in[3]={
        {.kind=AIN_KEY,.phase=AIN_DOWN}, {.kind=AIN_KEY,.phase=AIN_REPEAT},
        {.kind=AIN_KEY,.phase=AIN_UP}
    };
    in[1].phase=AIN_UPDATE;
    CHECK(ain_push(q,in,3,&accepted)==AIN_INVALID && accepted==0);
    CHECK(ain_take(q,&ain_demo_plan,2,scratch,2,&b)==AIN_EMPTY && !b.packets);
    in[1].phase=AIN_REPEAT;
    CHECK(ain_push(q,in,3,&accepted)==AIN_FULL && accepted==2);
    CHECK(ain_push(q,in+2,1,&accepted)==AIN_FULL && accepted==0);
    CHECK(ain_drop(q)==AIN_BUSY);
    CHECK(!ain_push(other,in+2,1,&accepted) && accepted==1);
    CHECK(!ain_take(other,&ain_demo_plan,1,scratch,1,&b) && scratch->event.phase==AIN_UP);
    CHECK(!ain_drop(other));
    CHECK(ain_take(q,&ain_demo_plan,2,scratch,1,&b)==AIN_FULL && b.consumed==1);
    CHECK(scratch->event.phase==AIN_DOWN);
    CHECK(!ain_push(q,in+2,1,&accepted) && accepted==1);
    CHECK(!ain_take(q,&ain_demo_plan,1,scratch,2,&b) && scratch->event.phase==AIN_REPEAT);
    CHECK(!ain_take(q,&ain_demo_plan,1,scratch,2,&b) && scratch->event.phase==AIN_UP);
    AINStats s;
    CHECK(!ain_stats(q,&s) && s.pressure==2 && s.capacity==2 && s.mode==mode);
    CHECK(s.consumed==3 && s.submitted==3 && s.packets==3 && !s.merged);
    CHECK(!ain_drop(q));
}

typedef struct Log {
    AINEvent *expected;
    uint32_t cursor, calls;
} Log;

/* Distinct function pointers catch a route that is sent to the wrong sink. */
#define SINK(name,id) static void name(void *ctx,const AINPacket *p,uint32_t n) { \
    Log *log=ctx; ++log->calls; CHECK(n>0); \
    for (uint32_t i=0;i<n;++i) { \
        CHECK(p[i].route==id && p[i].sources==1 && p[i].first_ns==p[i].event.time_ns); \
        CHECK(!memcmp(&p[i].event,&log->expected[log->cursor++],sizeof(AINEvent))); \
    } \
}
SINK(pointer,1) SINK(keyboard,2) SINK(touch,3) SINK(tablet,4)
SINK(gamepad,5) SINK(gesture,6) SINK(lifecycle,7)

static void boundaries(void) {
    const ain_demo_handlers sinks={pointer,keyboard,touch,tablet,gamepad,gesture,lifecycle};
    AINEvent in[]={
        {.kind=AIN_FOCUS,.phase=AIN_ENTER}, {.kind=AIN_KEY,.phase=AIN_DOWN,.code=30},
        {.kind=AIN_IME,.phase=AIN_BEGIN}, {.kind=AIN_IME,.phase=AIN_PREEDIT,.text="ni",.length=2},
        {.kind=AIN_KEY,.phase=AIN_REPEAT,.code=30},
        {.kind=AIN_IME,.phase=AIN_PREEDIT,.text="nih",.length=3,.x=2,.y=3},
        {.kind=AIN_IME,.phase=AIN_DELETE,.x=3,.y=1},
        {.kind=AIN_IME,.phase=AIN_COMMIT,.text="你",.length=3},
        {.kind=AIN_IME,.phase=AIN_DONE}, {.kind=AIN_IME,.phase=AIN_END},
        {.kind=AIN_TEXT,.phase=AIN_COMMIT,.flags=AIN_MORE,.length=128},
        {.kind=AIN_TEXT,.phase=AIN_COMMIT,.text="好",.length=3},
        {.kind=AIN_IME,.phase=AIN_BEGIN}, {.kind=AIN_IME,.phase=AIN_CANCEL},
        {.kind=AIN_KEY,.phase=AIN_UP,.code=30},
        {.kind=AIN_FOCUS,.phase=AIN_LEAVE}, {.kind=AIN_FOCUS,.phase=AIN_ENTER},
        {.kind=AIN_TOUCH,.phase=AIN_BEGIN,.stream=0}, {.kind=AIN_TOUCH,.phase=AIN_BEGIN,.stream=1},
        {.kind=AIN_TOUCH,.phase=AIN_UPDATE,.stream=0}, {.kind=AIN_TOUCH,.phase=AIN_UPDATE,.stream=0},
        {.kind=AIN_TOUCH,.phase=AIN_CANCEL,.stream=0}, {.kind=AIN_TOUCH,.phase=AIN_END,.stream=1},
        {.kind=AIN_TABLET,.phase=AIN_ENTER}, {.kind=AIN_TABLET,.x=5,.z=30,.w=120},
        {.kind=AIN_TABLET,.x=7,.z=20,.w=110}, {.kind=AIN_TABLET,.phase=AIN_LEAVE},
        {.kind=AIN_GAMEPAD,.phase=AIN_DOWN}, {.kind=AIN_GAMEPAD,.code=5,.x=-9},
        {.kind=AIN_GAMEPAD,.phase=AIN_UP}, {.kind=AIN_GESTURE,.phase=AIN_BEGIN},
        {.kind=AIN_GESTURE,.x=2,.y=3,.z=100}, {.kind=AIN_GESTURE,.phase=AIN_END},
        {.kind=AIN_CURSOR,.phase=AIN_ENTER}, {.kind=AIN_BUTTON,.phase=AIN_DOWN},
        {.kind=AIN_BUTTON,.phase=AIN_UP}, {.kind=AIN_CURSOR,.phase=AIN_LEAVE},
        {.kind=AIN_FRAME,.phase=AIN_DONE}
    };
    memset(in[10].text,'a',128);
    for (uint32_t i=0;i<N(in);++i) {
        in[i].surface=55;in[i].generation=1+(i>=16);in[i].device=99;
        in[i].time_ns=i+55;in[i].flags|=AIN_MERGEABLE;
    }
    AINQueue *q=ain_new(64,AIN_SERIAL);
    AINPacket scratch[64];
    AINBatch b;
    uint32_t accepted;
    CHECK(!ain_push(q,in,N(in),&accepted) && accepted==N(in));
    Log log={.expected=in};
    ain_demo_handlers missing=sinks;missing.on_gamepad=NULL;
    CHECK(ain_demo_dispatch(q,64,scratch,64,&missing,&log,&b)==AIN_INVALID && b.consumed==0);
    CHECK(ain_demo_dispatch(q,64,scratch,1,&sinks,&log,&b)==AIN_FULL && b.consumed==1);
    CHECK(!ain_demo_dispatch(q,64,scratch,64,&sinks,&log,&b));
    CHECK(log.cursor==N(in) && log.calls==b.groups+1 && log.calls==9);
    CHECK(!ain_drop(q));
}

int main(void) {
    validate(); reduction();
    CHECK(!ain_new(0,AIN_SERIAL) && !ain_new(3,AIN_SPSC) && !ain_new(131072,AIN_MPSC));
    CHECK(!ain_new(1,0) && !ain_new(1,4));
    for (unsigned m=AIN_SERIAL;m<=AIN_MPSC;m++) pressure(m);
    boundaries();
    printf("{\"checks\":%u}\n",checks);
}
