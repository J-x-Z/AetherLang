// Standalone SDK example. Pass kernels/gfx_image.spv and optionally --measure.
// One portable capture, two command plans, and three image operations.
#include "gfx_replay.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { W=64, H=37, PIXELS=W*H, STAGES=3, BINDS=64, QUEUE=17 };
#define REQUIRE(expr) do { if (!(expr)) { fprintf(stderr, "replay:%d failed %s\n", __LINE__, #expr); exit(1); } } while (0)
#define OK(call) do { int32_t rc = (call); if (rc) { fprintf(stderr, "replay:%d %s -> %d\n", __LINE__, #call, rc); exit(1); } } while (0)

typedef struct {
    ag_vk_context *context;
    ag_vk_buffer *arena;
    ag_vk_pipeline *kernel;
    ag_vk_view views[STAGES+1];
    AGCmdPlan *plan;
} Host;

static uint64_t capture(uint8_t **bytes) {
    AGCmd commands[STAGES*(BINDS+4)];
    uint32_t used = 0;
    for (uint32_t pass = 0; pass < STAGES; ++pass) {
        for (uint32_t i = 0; i < BINDS; ++i)
            commands[used++] = (AGCmd){.op=AG_CMD_BIND, .a=0};
        commands[used++] = (AGCmd){.op=AG_CMD_DISPATCH, .flags=AG_CMD_PARAM,
            .a=pass, .b=pass, .c=0, .d=pass+1, .e=PIXELS};
        commands[used++] = (AGCmd){.op=AG_CMD_BARRIER};
        commands[used++] = (AGCmd){.op=AG_CMD_BARRIER};
        // No externally visible fence or other queue waits at these boundaries.
        commands[used++] = (AGCmd){.op=AG_CMD_SUBMIT, .flags=AG_CMD_LOCAL, .a=QUEUE};
    }
    const uint32_t args[STAGES] = {0,1,0};
    uint64_t size = ag_cmd_capture(commands, used, args, STAGES, NULL, 0);
    REQUIRE(size && (*bytes = malloc(size)) != NULL);
    REQUIRE(ag_cmd_capture(commands, used, args, STAGES, *bytes, size) == size);
    return size;
}

static uint32_t input(uint32_t pixel, uint32_t round) {
    return pixel*0x9e3779b9u + 0x80601020u + 37u*round;
}
static uint32_t swap_rb(uint32_t p) {
    return (p & 0xff00ff00u) | ((p >> 16) & 255u) | ((p & 255u) << 16);
}

static void execute(Host *host, uint32_t optimized, uint32_t round, const char *phase) {
    static const uint32_t blocks[2][AG_VK_PARAMS] = {
        {1,W,H,W,W,H,W,W,0,0,W,H}, // READ_BGRA
        {0,W,H,W,W,H,W,W,0,0,W,H}  // copy
    };
    const ag_vk_bindings table = {&host->kernel, host->views, blocks, 1, STAGES+1, 2, QUEUE};
    const uint32_t replace[STAGES] = {0,0,0};
    const uint32_t *args = round & 1 ? replace : NULL;
    uint32_t *words = ag_vk_contents(host->arena);
    REQUIRE(words);
    for (uint32_t i = 0; i < PIXELS; ++i) words[i] = input(i, round);
    memset(words+PIXELS, 0, STAGES*PIXELS*sizeof *words);
    ag_vk_replay_result result;
    int32_t rc = ag_vk_replay(host->context, host->plan, &table, args, args ? STAGES : 0, &result);
    if (rc) {
        fprintf(stderr, "phase=%u command=%u submissions=%u status=%s\n",
                result.phase, result.command, result.submissions, ag_vk_strerror(rc));
        exit(1); // In particular, never resubmit a partially executed plan.
    }
    REQUIRE(result.phase == AG_REPLAY_DONE && result.dispatches == STAGES);
    words = ag_vk_contents(host->arena);
    REQUIRE(words);
    for (uint32_t i = 0; i < PIXELS; ++i) {
        uint32_t p = input(i, round);
        REQUIRE(words[i] == p);
        REQUIRE(words[PIXELS+i] == swap_rb(p));
        REQUIRE(words[PIXELS*2+i] == (args ? p : swap_rb(p)));
        REQUIRE(words[PIXELS*3+i] == (args ? swap_rb(p) : p));
    }
    if (phase) {
        printf("phase=%s variant=%s round=%u commands=%u binds=%u descriptors=%u dispatches=%u "
               "barriers=%u automatic=%u submissions=%u completed=%u cpu_ns=%" PRIu64
               " gpu_ns=%" PRIu64 " gpu_samples=%u elapsed_ns=%" PRIu64 " pixels=%u\n",
               phase, optimized ? "optimized" : "raw", round, result.commands, result.pipeline_binds,
               result.descriptor_binds, result.dispatches, result.barriers, result.automatic_barriers,
               result.submissions, result.completions, result.cpu_ns, result.gpu_ns,
               result.gpu_samples, result.elapsed_ns, PIXELS);
    }
}

int main(int argc, char **argv) {
    if (argc != 2 && !(argc == 3 && !strcmp(argv[2], "--measure"))) {
        fprintf(stderr, "usage: vulkan_replay gfx_image.spv [--measure]\n");
        return 1;
    }
    REQUIRE(ag_vk_abi() == AG_VK_ABI);
    FILE *fp = fopen(argv[1], "rb");
    REQUIRE(fp && !fseek(fp, 0, SEEK_END));
    long length = ftell(fp);
    REQUIRE(length > 0 && length <= 16*1024*1024);
    rewind(fp);
    void *shader = malloc((size_t)length);
    REQUIRE(shader && fread(shader, 1, (size_t)length, fp) == (size_t)length);
    fclose(fp);
    uint8_t *bytes;
    uint64_t size = capture(&bytes);
    Host hosts[2] = {0};
    ag_vk_host native;
    for (unsigned i = 0; i < 2; ++i) {
        Host *h = hosts+i;
        OK(ag_cmd_replay(bytes, size, i ? AG_CMD_OPTIMIZE : 0, &h->plan));
        OK(ag_vk_open(i ? &native : NULL, STAGES, STAGES, &h->context));
        if (!i) {
            OK(ag_vk_get_host(h->context, &native));
            ag_vk_caps caps;
            OK(ag_vk_get_caps(h->context, &caps));
            printf("%s\n", caps.name);
        }
        OK(ag_vk_prepare(h->context, shader, (uint64_t)length, &h->kernel));
        OK(ag_vk_alloc(h->context, (STAGES+1)*PIXELS*4, &h->arena));
        for (unsigned j = 0; j <= STAGES; ++j)
            h->views[j] = (ag_vk_view){h->arena, j*PIXELS, PIXELS};
    }
    free(bytes);
    free(shader);
    // First calls use dedicated fresh frame pools. Driver shader caches are shared.
    execute(hosts, 0, 0, "first");
    execute(hosts+1, 1, 0, "first");
    uint32_t rounds = argc == 3 ? 31 : 1;
    for (uint32_t round = 1; round <= rounds; ++round) {
        for (uint32_t pass = 0; pass < 2; ++pass) {
            uint32_t mode = (round+pass) & 1;
            execute(hosts+mode, mode, round, "warm");
        }
    }
    // Release the borrowed context before the context owning the native queue.
    for (int i = 1; i >= 0; --i) {
        ag_cmd_drop(hosts[i].plan);
        ag_vk_release(hosts[i].kernel);
        ag_vk_release(hosts[i].arena);
        ag_vk_release(hosts[i].context);
    }
    return 0;
}
