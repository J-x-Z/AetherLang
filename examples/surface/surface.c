/* The IDs below are local resource-table keys. The embedding application owns
   all platform objects and only signals acquire/complete after observing them. */
#include "asurface.h"
#include <stdio.h>
#define CHECK(x) do { int rc = (x); if (rc != 0) { fprintf(stderr, "%s returned %d\n", #x, rc); return 1; } } while (0)

int main(void) {
    ASurfaceRuntime *r = asurf_new(8, 16, 8);
    if (!r || asurf_abi() != ASURF_ABI) return 1;
    ASurfaceRef window, resource = {91, 4};
    CHECK(asurf_create(r, 77, ASURF_TOPLEVEL, NULL, 0, &window));
    ASurfaceState state;
    CHECK(asurf_get_state(r, &window, ASURF_PENDING, &state));
    state.logical_width = 800;
    state.logical_height = 600;
    state.physical_width = 1200;
    state.physical_height = 900;
    state.fractional_scale = 180;
    state.geometry = (ASurfaceRect){20, 30, 800, 600};
    CHECK(asurf_state(r, &window, &state));
    ASurfaceRect update = {4, 6, 40, 20};
    CHECK(asurf_attach(r, &window, &resource, 123));
    CHECK(asurf_damage(r, &window, &update, ASURF_LOGICAL));
    CHECK(asurf_request_frame(r, &window, 42));
    ASurfaceReceipt tx;
    CHECK(asurf_commit(r, &window, &tx));
    CHECK(asurf_acquire(r, tx.ticket, 123));
    ASurfaceFrame frame;
    CHECK(asurf_frame(r, tx.ticket, &frame));
    if (!frame.ready || frame.damage.count != 1 || frame.damage.rects[0].x != 6 ||
        frame.damage.rects[0].y != 9 || frame.damage.rects[0].width != 60 ||
        frame.damage.rects[0].height != 30) return 2;

    /* The host has now consumed and displayed the buffer. */
    CHECK(asurf_present(r, tx.transaction, 1000000));
    ASurfaceCallbacks callbacks;
    CHECK(asurf_callbacks(r, tx.ticket, &callbacks));
    if (callbacks.count != 1 || callbacks.ids[0] != 42) return 3;
    CHECK(asurf_complete(r, tx.ticket));
    ASurfaceRelease release;
    CHECK(asurf_release(r, tx.ticket, &release));
    if (!release.emit || release.buffer.id != 91 || release.buffer.generation != 4) return 4;
    CHECK(asurf_retire(r, tx.ticket));
    CHECK(asurf_destroy(r, &window));
    CHECK(asurf_drop(r));
    printf("surface=%llu damage=%ux%u callback=%llu released=%llu\n",
           (unsigned long long)window.id, frame.damage.rects[0].width, frame.damage.rects[0].height,
           (unsigned long long)callbacks.ids[0], (unsigned long long)release.buffer.id);
    return 0;
}
