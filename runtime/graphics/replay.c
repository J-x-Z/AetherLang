// Tape records carry portable IDs. Nothing reaches the queue until the last
// operation, every dynamic view and every submission boundary are validated.
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif
#include "gfx_replay.h"
#include <stdlib.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <time.h>
#endif

static uint64_t timestamp(int cpu) {
#ifdef _WIN32
    if (cpu) {
        FILETIME start, end, kernel, user;
        if (!GetThreadTimes(GetCurrentThread(), &start, &end, &kernel, &user)) return 0;
        return (((uint64_t)kernel.dwHighDateTime << 32) + kernel.dwLowDateTime +
                ((uint64_t)user.dwHighDateTime << 32) + user.dwLowDateTime)*100;
    }
    LARGE_INTEGER ticks, frequency;
    QueryPerformanceCounter(&ticks);
    QueryPerformanceFrequency(&frequency);
    return (uint64_t)((double)ticks.QuadPart*1e9/frequency.QuadPart);
#else
    struct timespec t;
    if (clock_gettime(cpu ? CLOCK_THREAD_CPUTIME_ID : CLOCK_MONOTONIC, &t)) return 0;
    return (uint64_t)t.tv_sec*1000000000u + t.tv_nsec;
#endif
}

static int32_t record(ag_vk_frame *f, const AGCmd *cmd, const ag_vk_bindings *b) {
    if (cmd->f || cmd->flags) return AG_VK_UNSUPPORTED;
    if (cmd->op == AG_CMD_DISPATCH) {
        if (cmd->a >= b->block_count || cmd->b >= b->view_count ||
            cmd->c >= b->view_count || cmd->d >= b->view_count) return AG_VK_BOUNDS;
        return ag_vk_dispatch(f, NULL, b->blocks[cmd->a], b->views[cmd->b],
                              b->views[cmd->c], b->views[cmd->d], cmd->e);
    }
    if (cmd->b || cmd->c || cmd->d || cmd->e) return AG_VK_UNSUPPORTED;
    if (cmd->op == AG_CMD_BIND) {
        if (cmd->a >= b->pipeline_count) return AG_VK_BOUNDS;
        return ag_vk_bind_force(f, b->pipelines[cmd->a]);
    }
    if (cmd->op == AG_CMD_BARRIER && !cmd->a) return ag_vk_barrier(f);
    return AG_VK_UNSUPPORTED;
}

static void count_batch(ag_vk_replay_result *r, const ag_vk_timing *t) {
    ++r->completions;
    r->dispatches += t->dispatches;
    r->pipeline_binds += t->pipeline_binds;
    r->descriptor_binds += t->descriptor_binds;
    r->barriers += t->barriers;
    r->automatic_barriers += t->automatic_barriers;
    if (t->gpu_ns) {
        r->gpu_ns += t->gpu_ns;
        ++r->gpu_samples;
    }
}

int32_t ag_vk_replay(ag_vk_context *c, AGCmdPlan *plan, const ag_vk_bindings *b,
                     const uint32_t *args, uint32_t n, ag_vk_replay_result *out) {
    if (!out) return AG_VK_ARGUMENT;
    uint64_t wall = timestamp(0), cpu = timestamp(1);
    *out = (ag_vk_replay_result){.phase=AG_REPLAY_RECORD, .command=UINT32_MAX};
    if (!c || !plan || !b || !b->pipelines || !b->views || !b->blocks)
        return out->status = AG_VK_ARGUMENT;
    uint32_t count = ag_cmd_count(plan);
    out->commands = count;
    if (!count || count > 65536) return out->status = AG_VK_BOUNDS;
    AGCmd small[256];
    AGCmd *commands = count <= 256 ? small : malloc(count*sizeof *commands);
    if (!commands) return out->status = AG_VK_MEMORY;
    ag_vk_frame *frames[64] = {0};
    uint32_t ends[64], batches = 0, dispatches = 0;
    out->command_status = ag_cmd_expand(plan, args, n, commands, count);
    if (out->command_status) {
        out->status = AG_VK_BOUNDS;
        goto cleanup;
    }
    for (uint32_t i = 0; i < count; ++i) {
        const AGCmd *cmd = commands+i;
        out->command = i;
        if (batches >= 64) { out->status = AG_VK_BOUNDS; goto cleanup; }
        if (cmd->op == AG_CMD_SUBMIT) {
            if ((cmd->flags & ~AG_CMD_LOCAL) || cmd->a != b->queue_id ||
                cmd->b || cmd->c || cmd->d || cmd->e || cmd->f) {
                out->status = AG_VK_UNSUPPORTED;
                goto cleanup;
            }
            if (!dispatches) { out->status = AG_VK_STATE; goto cleanup; }
            ends[batches++] = i;
            dispatches = 0;
        } else {
            if (!frames[batches]) {
                out->status = ag_vk_begin(c, &frames[batches]);
                if (out->status) goto cleanup;
            }
            out->status = record(frames[batches], cmd, b);
            if (out->status) goto cleanup;
            if (cmd->op == AG_CMD_DISPATCH) ++dispatches;
        }
    }
    if (!batches || ends[batches-1] != count-1) { out->status = AG_VK_STATE; goto cleanup; }

    // Queue all accepted submissions before waiting. Never replay a partial
    // prefix on failure. Earlier accepted batches must still be drained.
    out->command = UINT32_MAX;
    for (uint32_t i = 0; i < batches; ++i) {
        out->phase = AG_REPLAY_SUBMIT;
        ++out->attempts;
        out->status = ag_vk_submit(frames[i]);
        if (out->status) {
            out->command = ends[i];
            out->native_error = ag_vk_last_result(c);
            break;
        }
        ++out->submissions;
    }
    for (uint32_t i = 0; i < out->submissions; ++i) {
        ag_vk_timing t = {0};
        int32_t status = ag_vk_wait(frames[i], &t);
        if (t.dispatches) count_batch(out, &t);
        if (status && !out->status) {
            out->status = status;
            out->phase = AG_REPLAY_WAIT;
            out->native_error = t.native_error;
            out->command = ends[i];
            out->fault = t.fault;
            out->fault_dispatch = t.fault_dispatch;
            if (t.fault_dispatch) {
                uint32_t found = 0;
                for (uint32_t j = i ? ends[i-1]+1 : 0; j < ends[i]; ++j) {
                    if (commands[j].op == AG_CMD_DISPATCH && ++found == t.fault_dispatch) {
                        out->command = j;
                        break;
                    }
                }
            }
        }
    }
    if (!out->status) out->phase = AG_REPLAY_DONE;
cleanup:
    for (uint32_t i = 0; i < 64 && frames[i]; ++i) ag_vk_release(frames[i]);
    if (commands != small) free(commands);
    out->cpu_ns = timestamp(1) - cpu;
    out->elapsed_ns = timestamp(0) - wall;
    return out->status;
}
