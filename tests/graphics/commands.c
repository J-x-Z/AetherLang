/* ABI validation, including cache retention, batching and fallback boundaries. */
#include "gfx_commands.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#define N(a) ((uint32_t)(sizeof(a) / sizeof((a)[0])))
#define BIND(id) {.op=AG_CMD_BIND, .a=(id)}
#define SUBMIT(q) {.op=AG_CMD_SUBMIT, .flags=AG_CMD_LOCAL, .a=(q)}
#define WORK {.op=AG_CMD_DISPATCH, .a=3, .b=1, .c=2, .d=3, .e=8}
#define BEGIN {.op=AG_CMD_BEGIN, .flags=AG_CMD_LOCAL, .a=2, .b=5}
#define END {.op=AG_CMD_END, .flags=AG_CMD_LOCAL, .a=2, .b=5}
#define DRAW {.op=AG_CMD_DRAW, .a=3, .b=1}

static AGCmdPlan *compile(const AGCmd *src, uint32_t count) {
    AGCmdPlan *p = NULL;
    assert(ag_cmd_compile(src, count, AG_CMD_OPTIMIZE, &p) == 0);
    assert(p && ag_cmd_inputs(p) == count && ag_cmd_count(p) <= count);
    return p;
}

static void batches(void) {
    AGCmd src[] = {BIND(9), BIND(9), WORK, SUBMIT(1), BIND(9), WORK, SUBMIT(1)};
    AGCmdPlan *p = compile(src, N(src));
    AGCmd out[7];
    assert(ag_cmd_count(p) == 6 && ag_cmd_submits(p) == 1);
    assert(ag_cmd_expand(p, NULL, 0, out, 7) == 0);
    assert(out[2].op == AG_CMD_BARRIER && out[3].op == AG_CMD_BIND && out[3].a == 9);
    assert(ag_cmd_origin(p, 3) == 4 && ag_cmd_reason(p, 4) == AG_CMD_KEEP);
    assert(ag_cmd_reason(p, 1) == AG_CMD_DUP_BIND && ag_cmd_reason(p, 3) == AG_CMD_MERGE_SUBMIT);
    ag_cmd_drop(p);

    src[6].a = 2;
    p = compile(src, N(src));
    assert(ag_cmd_submits(p) == 2);
    ag_cmd_drop(p);
    src[6].a = 1;
    src[3].flags = 0;
    p = compile(src, N(src));
    assert(ag_cmd_submits(p) == 2);
    ag_cmd_drop(p);
    src[3].flags = AG_CMD_LOCAL;
    src[4] = (AGCmd){.op=AG_CMD_BARRIER}; /* No independent pipeline bind. */
    p = compile(src, N(src));
    assert(ag_cmd_submits(p) == 2);
    ag_cmd_drop(p);

    AGCmd render[] = {BEGIN, BIND(3), DRAW, END, BEGIN, BIND(3), DRAW, END};
    p = compile(render, N(render));
    assert(ag_cmd_count(p) == 6 && ag_cmd_reason(p, 3) == AG_CMD_MERGE_RENDER);
    assert(ag_cmd_reason(p, 5) == AG_CMD_KEEP);
    ag_cmd_drop(p);
    render[6].flags = AG_CMD_OPAQUE;
    p = compile(render, N(render));
    assert(ag_cmd_count(p) == 8 && ag_cmd_reason(p, 6) == AG_CMD_FALLBACK);
    ag_cmd_drop(p);
}

static void state(void) {
    AGCmd seq[] = {
        {.op=AG_CMD_STATE, .a=1, .b=4},
        {.op=AG_CMD_VARIANT, .a=7, .b=1, .c=4, .d=9},
        {.op=AG_CMD_DESCRIPTOR, .a=3, .b=77},
        {.op=AG_CMD_DESCRIPTOR, .a=3, .b=77},
        {.op=AG_CMD_BARRIER}, {.op=AG_CMD_BARRIER},
        WORK, SUBMIT(1)
    };
    AGCmdPlan *p = compile(seq, N(seq));
    AGCmd item;
    assert(ag_cmd_get(p, 1, NULL, 0, &item) == 0 && item.op == AG_CMD_BIND && item.a == 9);
    assert(ag_cmd_reason(p, 1) == AG_CMD_SPECIALIZED);
    assert(ag_cmd_reason(p, 3) == AG_CMD_DUP_DESCRIPTOR);
    assert(ag_cmd_reason(p, 5) == AG_CMD_MERGE_BARRIER);
    ag_cmd_drop(p);
    seq[5] = (AGCmd){.op=AG_CMD_STATE, .a=1, .b=5};
    p = compile(seq, N(seq));
    assert(ag_cmd_get(p, 1, NULL, 0, &item) == 0 && item.a == 7);
    ag_cmd_drop(p);

    AGCmd values[] = {
        {.op=AG_CMD_CLEAR, .flags=AG_CMD_LOCAL, .a=1, .b=42},
        {.op=AG_CMD_CLEAR, .flags=AG_CMD_LOCAL, .a=1, .b=42},
        {.op=AG_CMD_COPY, .flags=AG_CMD_LOCAL, .a=1, .b=2},
        {.op=AG_CMD_COPY, .flags=AG_CMD_LOCAL, .a=1, .b=2},
        {.op=AG_CMD_CLEAR, .flags=AG_CMD_LOCAL, .a=1, .b=13},
        {.op=AG_CMD_COPY, .flags=AG_CMD_LOCAL, .a=1, .b=2},
        {.op=AG_CMD_EXTERNAL, .a=88, .f=99},
        {.op=AG_CMD_COPY, .flags=AG_CMD_LOCAL, .a=1, .b=2},
        {.op=AG_CMD_CLEAR, .a=1, .b=13},
        {.op=AG_CMD_CLEAR, .a=1, .b=13},
    };
    p = compile(values, N(values));
    assert(ag_cmd_count(p) == 8);
    assert(ag_cmd_reason(p, 1) == AG_CMD_DUP_CLEAR && ag_cmd_reason(p, 3) == AG_CMD_DUP_COPY);
    assert(ag_cmd_reason(p, 5) == AG_CMD_KEEP && ag_cmd_reason(p, 7) == AG_CMD_KEEP);
    assert(ag_cmd_reason(p, 9) == AG_CMD_KEEP);
    ag_cmd_drop(p);
}

static void templates(void) {
    AGCmdCache *cache = ag_cmd_cache_new(2);
    assert(cache && !ag_cmd_cache_new(0) && !ag_cmd_cache_new(17));
    AGCmd seq[] = {
        {.op=AG_CMD_STATE, .flags=AG_CMD_PARAM, .a=4, .b=1},
        {.op=AG_CMD_STATE, .flags=AG_CMD_PARAM, .a=4, .b=1},
        BIND(2), WORK, SUBMIT(3)
    };
    seq[3].flags = AG_CMD_PARAM;
    seq[3].a = 0;
    AGCmdPlan *a = NULL, *b = NULL, *c = NULL;
    assert(ag_cmd_cached(cache, seq, N(seq), 1, &a) == 0);
    assert(ag_cmd_reason(a, 1) == AG_CMD_DUP_STATE && ag_cmd_parameters(a) == 2);
    assert(ag_cmd_cached(cache, seq, N(seq), 1, &b) == 0 && a == b);
    ag_cmd_drop(b);
    assert(ag_cmd_cached(cache, seq, N(seq), 0, &b) == 0 && a != b);
    assert(ag_cmd_count(b) == 5);
    seq[2].a = 90;
    assert(ag_cmd_cached(cache, seq, N(seq), 1, &c) == 0 && a != c);
    assert(ag_cmd_cache_hits(cache) == 1);
    ag_cmd_cache_drop(cache);
    uint32_t params[] = {70, 55};
    AGCmd dst[4] = {{.op=99}};
    assert(ag_cmd_expand(a, params, 2, dst, 3) == AG_CMD_BOUNDS && dst[0].op == 99);
    assert(ag_cmd_expand(a, params, 1, dst, 4) == AG_CMD_BOUNDS && dst[0].op == 99);
    assert(ag_cmd_expand(a, params, 2, dst, 4) == 0);
    assert(dst[0].b == 55 && dst[1].a == 2 && dst[2].a == 70);
    params[0] = 15;
    assert(ag_cmd_get(a, 2, params, 2, dst) == 0 && dst[0].a == 15);
    assert(ag_cmd_get(c, 1, params, 2, dst) == 0 && dst[0].a == 90);
    assert(ag_cmd_origin(c, 99) == UINT32_MAX && ag_cmd_reason(b, 99) == UINT32_MAX);
    ag_cmd_drop(a);
    ag_cmd_drop(b);
    ag_cmd_drop(c);
}

static void capture(void) {
    AGCmd seq[] = {BIND(1), WORK, SUBMIT(3)};
    seq[1].flags = AG_CMD_PARAM;
    seq[1].a = 0;
    uint32_t param = 23;
    uint8_t raw[125] = {0};
    uint64_t n = ag_cmd_capture(seq, 3, &param, 1, NULL, 0);
    assert(n == 124 && !ag_cmd_capture(seq, 3, NULL, 0, NULL, 0));
    assert(ag_cmd_capture(seq, 3, &param, 1, raw+1, n-1) == n && !raw[1]);
    assert(ag_cmd_capture(seq, 3, &param, 1, raw+1, n) == n && !memcmp(raw+1, "AGC1", 4));
    AGCmdPlan *p = NULL;
    for (uint64_t len = 0; len < n; ++len)
        assert(ag_cmd_replay(raw+1, len, 1, &p) == AG_CMD_FORMAT && !p);
    assert(ag_cmd_replay(raw+1, n, 1, &p) == 0);
    AGCmd dst;
    memset(raw, 0, sizeof(raw));
    assert(ag_cmd_get(p, 1, NULL, 0, &dst) == 0 && dst.a == 23 && dst.flags == 0);
    assert(ag_cmd_replay(raw, sizeof(raw), 1, &p) == AG_CMD_FORMAT);
    assert(ag_cmd_count(p) == 3); /* Failure did not replace the old reference. */
    ag_cmd_drop(p);
    p = NULL;
    assert(ag_cmd_compile(NULL, 0, 1, &p) == 0 && ag_cmd_expand(p, NULL, 0, NULL, 0) == 0);
    ag_cmd_drop(p);
    assert(ag_cmd_compile(seq, 65537, 1, &p) == AG_CMD_FULL);
    seq[1].a = UINT32_MAX;
    assert(ag_cmd_compile(seq, 3, 1, &p) == AG_CMD_BOUNDS);
    AGCmd malformed[] = {BEGIN, BEGIN, END};
    assert(ag_cmd_compile(malformed, N(malformed), 1, &p) == AG_CMD_BAD_STATE);
    assert(ag_cmd_compile(malformed, 1, 1, &p) == AG_CMD_BAD_STATE);
    assert(ag_cmd_compile(malformed+2, 1, 1, &p) == AG_CMD_BAD_STATE);
}

int main(void) {
    batches();
    state();
    templates();
    capture();
    puts("commands ABI, state, batches, templates, capture and invalid records passed");
}
