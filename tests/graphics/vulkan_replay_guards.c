// A bad record in the last batch must never execute a valid prefix.
#include "gfx_replay.h"
#include <stdio.h>
#include <stdlib.h>

#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "replay-guards:%d failed %s\n", __LINE__, #expr); exit(1); } } while (0)
enum { WORDS=64 };
static int32_t replay(ag_vk_context *c, const ag_vk_bindings *table, const AGCmd *commands,
                      uint32_t count, ag_vk_replay_result *result) {
    AGCmdPlan *plan;
    CHECK(!ag_cmd_compile(commands, count, 0, &plan));
    int32_t status = ag_vk_replay(c, plan, table, NULL, 0, result);
    ag_cmd_drop(plan);
    return status;
}

int main(int argc, char **argv) {
    CHECK(argc == 2);
    FILE *file = fopen(argv[1], "rb");
    CHECK(file && !fseek(file, 0, SEEK_END));
    long bytes = ftell(file);
    CHECK(bytes > 0 && bytes <= 16*1024*1024);
    rewind(file);
    void *data = malloc((size_t)bytes);
    CHECK(data && fread(data, 1, (size_t)bytes, file) == (size_t)bytes);
    fclose(file);
    ag_vk_context *c;
    ag_vk_pipeline *k;
    ag_vk_buffer *b;
    CHECK(!ag_vk_open(NULL, 2, 2, &c));
    uint32_t constants[2] = {1,WORDS};
    CHECK(!ag_vk_specialize(c, data, (uint64_t)bytes, constants, 2, &k));
    free(data);
    CHECK(!ag_vk_alloc(c, WORDS*3*4, &b));
    uint32_t *words = ag_vk_contents(b);
    CHECK(words);
    for (unsigned i = 0; i < WORDS*3; ++i) words[i] = i < WORDS ? 0x12345678u : 0xabcdef00u;
    ag_vk_view views[] = {{b,0,WORDS},{b,WORDS,WORDS},{b,WORDS*2,WORDS},{b,WORDS*3,1}};
    const uint32_t p[][AG_VK_PARAMS] = {
        {1,WORDS,1,WORDS,WORDS,1,WORDS,WORDS,0,0,WORDS,1},
        {0,WORDS,1,WORDS,WORDS,1,WORDS,WORDS,0,0,WORDS,1}
    };
    ag_vk_bindings table = {&k, views, p, 1, 4, 2, 0};
    AGCmd commands[] = {
        {.op=AG_CMD_BIND}, {.op=AG_CMD_DISPATCH, .d=1, .e=WORDS}, {.op=AG_CMD_SUBMIT},
        {.op=AG_CMD_BIND}, {.op=AG_CMD_DISPATCH, .d=2, .e=WORDS}, {.op=AG_CMD_SUBMIT}
    };
    struct Test { uint32_t index; AGCmd bad; int32_t status; };
    const struct Test cases[] = {
        {3, {.op=AG_CMD_EXTERNAL}, AG_VK_UNSUPPORTED},
        {3, {.op=AG_CMD_BIND, .flags=AG_CMD_OPAQUE}, AG_VK_UNSUPPORTED},
        {3, {.op=AG_CMD_BIND, .a=1}, AG_VK_BOUNDS},
        {3, {.op=AG_CMD_BARRIER}, AG_VK_STATE},
        {4, {.op=AG_CMD_DISPATCH, .e=WORDS, .d=4}, AG_VK_BOUNDS},
        {4, {.op=AG_CMD_DISPATCH, .e=WORDS, .d=3}, AG_VK_BOUNDS},
        {4, {.op=AG_CMD_DISPATCH, .e=WORDS, .d=2, .a=2}, AG_VK_BOUNDS},
        {4, {.op=AG_CMD_DISPATCH, .e=WORDS, .d=2, .flags=AG_CMD_PARAM}, AG_VK_BOUNDS},
        {4, {.op=AG_CMD_DISPATCH, .e=WORDS, .d=0}, AG_VK_ALIAS},
        {5, {.op=AG_CMD_SUBMIT, .a=1}, AG_VK_UNSUPPORTED},
        {5, {.op=AG_CMD_BARRIER}, AG_VK_STATE}
    };
    ag_vk_replay_result r;
    const size_t count = sizeof cases / sizeof cases[0];
    for (size_t i = 0; i < count; ++i) {
        AGCmd saved = commands[cases[i].index];
        commands[cases[i].index] = cases[i].bad;
        CHECK(replay(c, &table, commands, 6, &r) == cases[i].status);
        CHECK(r.phase == AG_REPLAY_RECORD && !r.attempts && !r.submissions);
        commands[cases[i].index] = saved;
    }
    ag_vk_stats stats;
    CHECK(!ag_vk_get_stats(c, &stats) && !stats.submissions && !stats.in_flight);
    CHECK(ag_vk_contents(b) == words);
    for (unsigned i = WORDS; i < WORDS*3; ++i) CHECK(words[i] == 0xabcdef00u);
    // A valid command with an incompatible specialization fails on the GPU.
    // Earlier work stays committed and neither submission is repeated.
    commands[4].a = 1;
    CHECK(replay(c, &table, commands, 6, &r) == AG_VK_FAULT);
    CHECK(r.phase == AG_REPLAY_WAIT && r.command == 4 && r.fault_dispatch == 1 && r.fault == 1);
    CHECK(r.submissions == 2 && r.attempts == 2 && r.completions == 2);
    CHECK(!ag_vk_get_stats(c, &stats) && stats.submissions == 2 && !stats.in_flight);
    CHECK(ag_vk_contents(b) == words);
    for (unsigned i = WORDS; i < WORDS*2; ++i) CHECK(words[i] == 0x12785634u);
    for (unsigned i = WORDS*2; i < WORDS*3; ++i) CHECK(words[i] == 0xabcdef00u);
    printf("rejected_before_submit=%zu submitted_on_rejection=0 fault_command=%u "
           "fault_batch_dispatch=%u post_fault_submissions=%u\n",
           count, r.command, r.fault_dispatch, r.submissions);
    ag_vk_release(k);
    ag_vk_release(b);
    ag_vk_release(c);
    return 0;
}
