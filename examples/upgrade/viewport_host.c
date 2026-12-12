// Compile viewport_frame.aeth with --emit-obj and link this host with that
// object and -lm. tests/viewport.py exercises both backends.
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>

#include "viewport_frame.h"
typedef AetherRect Rect;
typedef AetherPoint Point;
typedef AetherFrameInput FrameInput;
typedef AetherFrameOutput FrameOutput;

static int equal(Rect a, Rect b) {
    return a.x == b.x && a.y == b.y && a.width == b.width && a.height == b.height;
}

int main(void) {
    FrameInput in = {.logical = {0, 0, 1280, 720}, .display = {-1920, -200, 1920, 1080}};
    FrameOutput out = {0};
    int hits = 0;
    // Replay a moving 40x31 widget on a secondary monitor. Each input is
    // presented twice while the renderer alternates full and reduced buffers.
    for (int step = 0; step < 120; ++step) {
        in.widget = (Rect){100 + step, 20, 40, 31};
        in.dirty = (Rect){99 + step, 20, 41, 31};
        double left = -1920 + (100 + step) * 1.5;
        Point events[] = {{left, -170}, {left + 60, -170}, {left + 0.75, -169.25}, {0, -170}};
        in.pointer = events[step % 4];
        for (int reduced = 0; reduced < 2; ++reduced) {
            in.buffer = reduced ? (Rect){0, 0, 853, 512} : in.logical;
            assert(aether_viewport_frame(&in, &out) == 0);
            assert(out.inside == (step % 4 != 3));
            assert(out.hit == (step % 2 == 0));
            if (step % 4 == 2) {
                assert(out.logical_pointer.x == 100.5 + step && out.logical_pointer.y == 20.5);
            }
            int x = (int)floor(left - 1.5);
            Rect screen = {x, -170, (int)ceil(left + 60) - x, 47};
            assert(equal(out.display_damage, screen));
            int x0 = (int)floor((99 + step) * 853.0 / 1280.0);
            int x1 = (int)ceil((140 + step) * 853.0 / 1280.0);
            Rect buffer = reduced ? (Rect){x0, 14, x1 - x0, 23} : in.dirty;
            assert(equal(out.buffer_damage, buffer));
            hits += out.hit;
        }
    }
    // A transient zero-sized buffer during a resize must not replace the
    // last usable output. The host can present it until a valid frame arrives.
    out.hit = 77;
    in.buffer.width = 0;
    assert(aether_viewport_frame(&in, &out) == 1 && out.hit == 77);
    assert(aether_viewport_frame(NULL, &out) == 1 && out.hit == 77);
    assert(aether_viewport_frame(&in, NULL) == 1);
    AetherDamageBatch batch = {0};
    Rect updates[17];
    for (int i = 0; i < 17; ++i) updates[i] = (Rect){3 * i, 0, 1, 1};
    assert(aether_viewport_collect(&in.logical, NULL, 0, &batch) == 0 && batch.count == 0);
    assert(aether_viewport_collect(&in.logical, updates, 16, &batch) == 0 && batch.count == 16);
    assert(equal(batch.rects[15], updates[15]));
    assert(aether_viewport_collect(&in.logical, updates, 17, &batch) == 0 && batch.count == 1);
    assert(equal(batch.rects[0], in.logical));
    updates[2].height = -1;
    assert(aether_viewport_collect(&in.logical, updates, 3, &batch) == 1);
    assert(batch.count == 1 && equal(batch.rects[0], in.logical));
    assert(aether_viewport_collect(&in.logical, NULL, 1, &batch) == 1);
    printf("frames=240 hits=%d\n", hits);
    return 0;
}
