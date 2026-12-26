/* Exercise the exported C ABI, including synchronous CPU execution. */
#include "gfx_graph.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define OK(call) assert((call) == 0)
#define USE(g,p,r,m) OK(ag_graph_use((g),(p),(r),(m)))
#define MIB UINT64_C(1048576)

static void reject(AGGraph *g, uint32_t flags, uint64_t budget, int32_t reason) {
    assert(!ag_graph_compile(g, flags, budget));
    assert(ag_graph_error(g) == reason);
}

typedef struct {
    uint32_t src[4], base[8], output[8], scratch[16], calls;
} Pixels;

static uint32_t *address(Pixels *ctx, AGPlan *p, uint32_t id) {
    if (id == 1) return ctx->src;
    if (id == 4) return ctx->base;
    if (id == 5) return ctx->output;
    uint64_t offset = ag_plan_offset(p, id);
    assert(offset < sizeof(ctx->scratch) && offset % 16 == 0);
    return &ctx->scratch[offset / 4];
}

static int32_t execute(void *context, AGPlan *p, uint32_t first, uint32_t count) {
    Pixels *ctx = context;
    ++ctx->calls;
    AGGraphBinding in, out;
    AGGraphCommand last;
    OK(ag_plan_command(p, first+count-1, &last));
    OK(ag_plan_binding(p, first, 0, &in));
    OK(ag_plan_binding(p, first+count-1, last.bindings-1, &out));
    assert(in.mode == AG_READ && out.mode == AG_WRITE);
    uint32_t *src = address(ctx, p, in.resource), *dst = address(ctx, p, out.resource);
    for (unsigned x = 0; x < 8; ++x) {
        uint32_t result = src[first ? x : x/2];
        for (unsigned i = first; i < first+count; ++i) {
            switch (ag_plan_tag(p, i)) {
            case 100: break;
            case 101: result += 7; break;
            case 102: result = (result + ctx->base[x]) / 2; break;
            default: return -41;
            }
        }
        dst[x] = result;
    }
    return 0;
}

static AGGraph *chain(unsigned kind) {
    AGGraph *g = ag_graph_new(8, 6, 16);
    unsigned flags[] = {AG_R_IMPORT, 0, 0, AG_R_IMPORT, AG_R_EXPORT};
    for (int i = 0; i < 5; ++i)
        assert(ag_graph_resource(g, AG_R_IMAGE, flags[i], i ? 32 : 16, 16) == i+1);
    for (int i = 0; i < 3; ++i) {
        int p = ag_graph_pass(g, kind, 7, i ? AG_P_ELEMENTWISE : AG_P_GEOMETRY, 100+i);
        assert(p == i+1);
        USE(g, p, p, AG_READ);
        if (i == 2) USE(g, p, 4, AG_READ);
        USE(g, p, i == 2 ? 5 : p+1, AG_WRITE);
    }
    return g;
}

static void fusion(void) {
    for (unsigned kind = AG_PASS_RENDER; kind <= AG_PASS_COMPUTE; ++kind) {
        AGGraph *g = chain(kind);
        AGPlan *reference = ag_graph_compile(g, 0, 64);
        AGPlan *fused = ag_graph_compile(g, AG_FUSE, 1);
        assert(ag_plan_groups(reference) == 3 && ag_plan_groups(fused) == 1);
        assert(ag_plan_bytes(reference) == 64 && ag_plan_bytes(fused) == 0);
        assert(ag_plan_unaliased(fused) == 64);
        AGGraphInfo info;
        OK(ag_plan_info(fused, 2, &info));
        assert(info.eliminated && ag_plan_offset(fused, 2) == AG_NO_OFFSET);
        assert(ag_plan_wait(fused, 1, 2) == 0 && ag_plan_wave(fused, 2) == 0);
        Pixels a = {.src = {5, 11, 13, 17}, .base = {7, 10, 3, 42, 20, 8, 1, 0}};
        Pixels b = a;
        OK(ag_plan_execute(reference, execute, &a));
        OK(ag_plan_execute(fused, execute, &b));
        assert(a.calls == 3 && b.calls == 1 && !memcmp(a.output, b.output, sizeof(a.output)));
        for (unsigned x = 0; x < 8; ++x) assert(b.output[x] == (b.src[x/2]+7+b.base[x])/2);
        OK(ag_graph_tag(g, 2, 999));
        AGPlan *abort = ag_graph_compile(g, 0, 0);
        a.calls = 0;
        assert(ag_plan_execute(abort, execute, &a) == -41 && a.calls == 2);
        assert(ag_plan_tag(fused, 1) == 101);
        ag_plan_drop(abort);
        ag_plan_drop(reference);
        ag_plan_drop(fused);
        ag_graph_drop(g);
    }

    AGGraph *g = chain(AG_PASS_COMPUTE);
    assert(ag_graph_pass(g, AG_PASS_COPY, 3, AG_P_SIDE_EFFECT, 0) == 4);
    USE(g, 4, 2, AG_READ);
    AGPlan *p = ag_graph_compile(g, AG_FUSE, 0);
    assert(ag_plan_group(p, 0) != ag_plan_group(p, 1));
    assert(ag_plan_offset(p, 2) != AG_NO_OFFSET);
    ag_plan_drop(p);
    ag_graph_drop(g);

    g = chain(AG_PASS_COMPUTE);
    OK(ag_graph_edge(g, 2, 3));
    OK(ag_graph_pipeline(g, 1, 3, 1, 7, 12, 8));
    p = ag_graph_compile(g, AG_FUSE, 0);
    assert(ag_plan_groups(p) == 3);
    ag_plan_drop(p);
    ag_graph_drop(g);
}

static void fusion_boundaries(void) {
    for (int test = 0; test < 6; ++test) {
        AGGraph *g = ag_graph_new(3, 2, 4);
        int middle = test == 0 ? AG_R_EXPORT : test == 1 ? AG_R_DEDICATED : 0;
        int output = test == 2 ? AG_R_IMPORT | AG_R_EXPORT : AG_R_EXPORT;
        assert(ag_graph_resource(g, AG_R_TEXTURE, AG_R_IMPORT, 128, 16) == 1);
        assert(ag_graph_resource(g, AG_R_TEXTURE, middle, 128, 16) == 2);
        assert(ag_graph_resource(g, AG_R_TEXTURE, output, 128, 16) == 3);
        assert(ag_graph_pass(g, AG_PASS_RENDER, 0, AG_P_ELEMENTWISE, 1) == 1);
        int kind = test == 3 ? AG_P_GEOMETRY : AG_P_ELEMENTWISE;
        assert(ag_graph_pass(g, AG_PASS_RENDER, test == 4, kind, 2) == 2);
        USE(g, 1, 1, AG_READ);
        USE(g, 1, 2, AG_WRITE);
        USE(g, 2, 2, AG_READ);
        USE(g, 2, 3, test == 2 ? AG_WRITE | AG_PARTIAL : AG_WRITE);
        if (test == 5) OK(ag_graph_bound(g, 2, 256));
        AGPlan *p = ag_graph_compile(g, AG_FUSE, 0);
        assert(ag_plan_groups(p) == 2);
        ag_plan_drop(p);
        ag_graph_drop(g);
    }
}

static void views(void) {
    AGGraph *g = ag_graph_new(6, 5, 8);
    assert(ag_graph_resource(g, AG_R_BUFFER, 0, 64, 16) == 1);
    assert(ag_graph_view(g, 1, 0, 32, 5) == 2);
    assert(ag_graph_view(g, 1, 32, 32, 6) == 3);
    assert(ag_graph_view(g, 1, 24, 16, 7) == 4);
    assert(ag_graph_view(g, 1, 62, UINT64_MAX, 1) == AG_BOUNDS);
    assert(ag_graph_view(g, 2, 0, 1, 1) == AG_INVALID);
    OK(ag_graph_layout(g, 1, 11, 12, 32, 8, 3, 4));
    OK(ag_graph_location(g, 1, 2, 3, 4));
    for (int i = 5; i <= 6; ++i) assert(ag_graph_resource(g, AG_R_IMAGE, AG_R_EXPORT, 32, 16) == i);
    for (int i = 1; i <= 5; ++i) assert(ag_graph_pass(g, AG_PASS_COMPUTE, i, 0, i) == i);
    USE(g, 1, 2, AG_WRITE);
    USE(g, 2, 3, AG_WRITE);
    OK(ag_graph_bind(g, 3, 4, AG_READ, 21));
    USE(g, 3, 5, AG_WRITE);
    USE(g, 4, 1, AG_WRITE);
    USE(g, 5, 1, AG_READ);
    USE(g, 5, 6, AG_WRITE);
    OK(ag_graph_sync(g, 4, 5, AG_TIMELINE, UINT64_MAX));
    AGPlan *p = ag_graph_compile(g, 0, 64);
    assert(ag_plan_count(p) == 5);
    assert(ag_plan_dependency(p, 1, 2) == 0);
    assert(ag_plan_dependency(p, 1, 3) == AG_RAW && ag_plan_dependency(p, 2, 3) == AG_RAW);
    assert(ag_plan_dependency(p, 3, 4) == AG_WAR && ag_plan_dependency(p, 1, 4) == AG_WAW);
    assert(ag_plan_dependency(p, 4, 5) == (AG_RAW | AG_EXPLICIT));
    assert(ag_plan_wait(p, 1, 3) == AG_SEMAPHORE && ag_plan_wait(p, 4, 5) == AG_TIMELINE);
    assert(ag_plan_signal(p, 4, 5) == UINT64_MAX);
    assert(ag_plan_offset(p, 4) == 24 && ag_plan_first(p, 4) == 2 && ag_plan_last(p, 1) == 4);
    AGGraphInfo info;
    OK(ag_plan_info(p, 4, &info));
    assert(info.root == 1 && info.start == 24 && info.subresource == 7 && info.bytes == 16);
    assert(info.format == 11 && info.layout == 12 && info.stride == 32 && info.precision == 8);
    assert(info.color == 3 && info.alpha == 4 && info.device == 2 && info.space == 3 && info.owner == 4);
    AGGraphBinding b;
    OK(ag_plan_binding(p, 2, 0, &b));
    assert(b.descriptor == 21 && b.resource == 4 && b.mode == AG_READ);
    assert(ag_plan_binding(p, 2, 2, &b) == AG_BOUNDS);
    char small[10] = {0};
    uint64_t n = ag_graph_dump(g, NULL, 0);
    assert(n == ag_graph_dump(g, small, 9) && !strcmp(small, "graph fr") && small[9] == 0);
    char *text = malloc(n+1);
    assert(n == ag_graph_dump(g, text, n+1) && n == strlen(text));
    assert(strstr(text, "descriptor=21") && strstr(text, "value=18446744073709551615"));
    free(text);
    OK(ag_graph_enable(g, 2, 0));
    reject(g, 0, 0, AG_UNINITIALIZED);
    ag_graph_drop(g);
    assert(ag_plan_count(p) == 5);
    ag_plan_drop(p);
}

static void snapshots(void) {
    AGGraph *g = ag_graph_new(2, 4, 6);
    assert(ag_graph_resource(g, AG_R_TEXTURE, 0, 32, 64) == 1);
    assert(ag_graph_resource(g, AG_R_TEXTURE, AG_R_HISTORY, 32, 64) == 2);
    OK(ag_graph_bound(g, 1, 128));
    OK(ag_graph_frame(g, 19));
    for (int i = 1; i <= 4; ++i) assert(ag_graph_pass(g, AG_PASS_COMPUTE, 0, 0, i) == i);
    USE(g, 1, 1, AG_WRITE);
    USE(g, 2, 1, AG_WRITE); /* kills the first write */
    USE(g, 3, 1, AG_WRITE | AG_PARTIAL);
    USE(g, 4, 1, AG_READ);
    USE(g, 4, 2, AG_READ | AG_WRITE);
    reject(g, 0, 127, AG_BUDGET);
    AGPlan *a = ag_graph_compile(g, 0, 128);
    assert(ag_plan_count(a) == 3 && ag_plan_pass(a, 0) == 2);
    assert(ag_plan_history(a, 2) == (AG_READ | AG_WRITE));
    assert(ag_plan_offset(a, 2) == AG_NO_OFFSET && ag_plan_bytes(a) == 128);
    assert((ag_plan_dependency(a, 2, 3) & (AG_RAW | AG_WAW)) == (AG_RAW | AG_WAW));
    AGPlan *hit = ag_graph_compile(g, 0, 128);
    assert(a == hit && ag_graph_hits(g) == 1);
    ag_plan_drop(hit);
    assert(ag_graph_resize(g, 1, 129) == AG_BOUNDS);
    OK(ag_graph_resize(g, 1, 123));
    OK(ag_graph_frame(g, 20));
    OK(ag_graph_tag(g, 4, 37));
    reject(g, 0, 127, AG_BUDGET);
    AGPlan *b = ag_graph_compile(g, 0, 128);
    assert(a != b && ag_graph_hits(g) == 2);
    assert(ag_plan_size(a, 1) == 32 && ag_plan_size(b, 1) == 123);
    assert(ag_plan_frame(a) == 19 && ag_plan_frame(b) == 20);
    assert(ag_plan_tag(a, 2) == 4 && ag_plan_tag(b, 2) == 37);
    OK(ag_graph_enable(g, 2, 0));
    AGPlan *c = ag_graph_compile(g, 0, 128);
    assert(ag_plan_pass(c, 0) == 1 && ag_graph_hits(g) == 2);
    OK(ag_graph_edge(g, 2, 4));
    reject(g, 0, 0, AG_DISABLED);
    OK(ag_graph_enable(g, 2, 1));
    OK(ag_graph_edge(g, 4, 2));
    reject(g, 0, 0, AG_CYCLE);
    ag_graph_drop(g);
    ag_plan_drop(a);
    ag_plan_drop(b);
    ag_plan_drop(c);
}

static void aliasing(void) {
    AGGraph *g = ag_graph_new(4, 4, 6);
    for (int i = 1; i <= 4; ++i) {
        int flags = i > 2 ? AG_R_EXPORT : 0;
        assert(ag_graph_resource(g, AG_R_BUFFER, flags, 65, 64) == i);
        assert(ag_graph_pass(g, AG_PASS_CPU, i > 2, 0, 0) == i);
    }
    USE(g, 1, 1, AG_WRITE);
    USE(g, 2, 1, AG_READ);
    USE(g, 2, 3, AG_WRITE);
    USE(g, 3, 2, AG_WRITE);
    USE(g, 4, 2, AG_READ);
    USE(g, 4, 4, AG_WRITE);
    AGPlan *p = ag_graph_compile(g, AG_LATENCY, 0);
    /* Ordered positions are insufficient to alias independent queues. */
    assert(ag_plan_bytes(p) == 193 && ag_plan_alignment(p) == 64);
    assert(ag_plan_offset(p, 1) != ag_plan_offset(p, 2));
    ag_plan_drop(p);
    p = ag_graph_compile(g, AG_MEMORY, 65);
    assert(ag_plan_bytes(p) == 65 && ag_plan_unaliased(p) == 193);
    assert(ag_plan_dependency(p, 2, 3) & AG_SERIAL);
    assert(ag_plan_wait(p, 2, 3) == AG_SEMAPHORE);
    ag_plan_drop(p);
    OK(ag_graph_edge(g, 2, 3));
    p = ag_graph_compile(g, 0, 65);
    assert(ag_plan_bytes(p) == 65 && ag_plan_offset(p, 2) == 0);
    ag_plan_drop(p);
    reject(g, AG_NO_ALIAS, 65, AG_BUDGET);
    OK(ag_graph_location(g, 2, 1, 0, 0));
    reject(g, 0, 65, AG_BUDGET);
    ag_graph_drop(g);

    for (int overflow = 0; overflow <= 1; ++overflow) {
        g = ag_graph_new(2, 1, 2);
        uint64_t active = overflow ? UINT64_MAX-3 : 491*MIB/10;
        assert(ag_graph_resource(g, AG_R_BUFFER, AG_R_DEDICATED, active, 256) == 1);
        assert(ag_graph_resource(g, AG_R_BUFFER, 0, 8*MIB, 256) == 2);
        assert(ag_graph_pass(g, AG_PASS_COPY, 0, AG_P_SIDE_EFFECT, 0) == 1);
        USE(g, 1, 1, AG_WRITE);
        USE(g, 1, 2, AG_WRITE);
        if (overflow) reject(g, 0, 0, AG_OVERFLOW);
        else {
            reject(g, 0, 50*MIB, AG_BUDGET);
            p = ag_graph_compile(g, 0, 58*MIB);
            assert(ag_plan_bytes(p) == ((active+255) & ~UINT64_C(255)) + 8*MIB);
            ag_plan_drop(p);
        }
        ag_graph_drop(g);
    }
}

static void invalid(void) {
    assert(!ag_graph_new(1025, 1, 1) && !ag_graph_new(1, 257, 1) && !ag_graph_new(1, 1, 4097));
    assert(!ag_graph_compile(NULL, 0, 0) && !ag_plan_count(NULL));
    AGGraph *g = ag_graph_new(2, 1, 2);
    assert(ag_graph_resource(g, 1, 0, 1, 3) == AG_INVALID);
    assert(ag_graph_pass(g, AG_PASS_COPY, 0, AG_P_ELEMENTWISE, 0) == AG_INVALID);
    assert(ag_graph_pass(g, AG_PASS_CPU, 0, AG_P_SIDE_EFFECT, 0) == 1);
    assert(ag_graph_edge(g, 1, 1) == AG_INVALID);
    assert(ag_graph_resource(g, AG_R_SAMPLER, AG_R_IMPORT, 8, 8) == 1);
    assert(ag_graph_resource(g, AG_R_IMAGE, AG_R_EXPORT, 8, 8) == 2);
    assert(ag_graph_resource(g, 1, 0, 1, 1) == AG_FULL);
    assert(ag_graph_use(g, 1, 1, AG_WRITE) == AG_INVALID);
    assert(ag_graph_use(g, 1, 2, AG_PARTIAL) == AG_INVALID);
    USE(g, 1, 1, AG_READ);
    USE(g, 1, 2, AG_WRITE | AG_PARTIAL);
    assert(ag_graph_use(g, 1, 2, AG_WRITE) == AG_FULL);
    reject(g, AG_POWER | AG_LATENCY, 0, AG_INVALID);
    reject(g, 0, 0, AG_UNINITIALIZED);
    ag_graph_drop(g);
}

int main(void) {
    fusion();
    fusion_boundaries();
    views();
    snapshots();
    aliasing();
    invalid();
    puts("graph ABI, CPU execution, hazards, DCE, dynamic bounds, history, alias and error paths passed");
    return 0;
}
