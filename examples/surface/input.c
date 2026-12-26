/* First run aether-input emit input.aip --name demo --out input.generated.h. */
#include "input.generated.h"
#include <inttypes.h>
#include <stdio.h>

typedef struct Seat {
    int64_t dx;
    unsigned key_down, calls, packets;
    uint64_t focus;
} Seat;

static void receive(void *ctx, const AINPacket *packets, uint32_t count) {
    Seat *seat = ctx;
    ++seat->calls;
    seat->packets += count;
    for (uint32_t i = 0; i < count; ++i) {
        const AINEvent *e = &packets[i].event;
        if (e->kind == AIN_FOCUS) seat->focus = e->phase == AIN_ENTER ? e->surface : 0;
        if (e->surface != seat->focus || e->generation != 1) continue;
        if (e->kind == AIN_RELATIVE) seat->dx += e->x;
        if (e->kind == AIN_KEY && e->code == 30) seat->key_down = e->phase != AIN_UP;
    }
}

int main(void) {
    const ain_demo_handlers sinks = {
        .on_pointer = receive, .on_keyboard = receive, .on_touch = receive,
        .on_tablet = receive, .on_gamepad = receive, .on_gesture = receive,
        .on_lifecycle = receive
    };
    AINEvent events[] = {
        {.kind=AIN_FOCUS, .phase=AIN_ENTER},
        {.kind=AIN_RELATIVE, .x=9, .flags=AIN_MERGEABLE},
        {.kind=AIN_RELATIVE, .x=-2, .flags=AIN_MERGEABLE},
        {.kind=AIN_KEY, .phase=AIN_DOWN, .code=30},
        {.kind=AIN_KEY, .phase=AIN_UP, .code=30},
        {.kind=AIN_FRAME, .phase=AIN_DONE}
    };
    uint32_t count = sizeof events / sizeof events[0];
    for (uint32_t i = 0; i < count; ++i) {
        events[i].time_ns = 1000 + 100*i;
        events[i].surface = 77;
        events[i].generation = 1;
    }
    Seat seat = {0};
    AINQueue *q = ain_new(8, AIN_SERIAL);
    AINPacket scratch[8];
    AINBatch batch;
    uint32_t accepted;
    if (!q || ain_push(q, events, count, &accepted) != AIN_OK || accepted != count) return 1;
    if (ain_demo_dispatch(q, 8, scratch, 8, &sinks, &seat, &batch) != AIN_OK) return 1;
    if (ain_drop(q) != AIN_OK || batch.consumed != count) return 1;
    printf("focus=%" PRIu64 " dx=%" PRId64 " key_down=%u packets=%u calls=%u\n",
           seat.focus, seat.dx, seat.key_down, seat.packets, seat.calls);
    return 0;
}
