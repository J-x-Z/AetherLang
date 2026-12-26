/* Build pixels.aeth with --emit-obj. Link this host with that object and
 * -Iruntime/graphics. The caller owns the storage until pool destruction. */
#include "gfx_pool.h"
#include "gfx_transfer.h"
#include <stddef.h>
#include <stdio.h>
#include <string.h>

typedef struct { uint32_t owner; uint64_t lease; uint32_t stride; } PixelTarget;
_Static_assert(offsetof(PixelTarget, lease) == 8 && offsetof(PixelTarget, stride) == 16,
               "expected the 64-bit graphics ABI");
extern uint64_t pixels_target_size(void);
extern int32_t pixels_convert(void *, const AGTransferEndpoint *, const PixelTarget *,
                              const AGTransferRequest *, AGTransferPlan *);

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "pixels.c line %d failed\n", __LINE__); return 1; } } while (0)

int main(void) {
    /* Two pixels plus one untouched padding word in each row, R in bits 0..7. */
    uint32_t rgba[] = {0x04030201, 0x807f00ff, 0, 0x000eff00, 0x12345678, 0};
    const uint32_t bgra[] = {0x04010203, 0x80ff007f, 0xabababab, 0x0000ff0e, 0x12785634, 0xabababab};
    uint32_t arena[6];
    memset(arena, 0xab, sizeof arena);
    CHECK(pixels_target_size() == sizeof(PixelTarget));
    void *pool = ag_pool_new((uint8_t *)arena, sizeof arena, sizeof arena, 1, 17);
    CHECK(pool != NULL);
    PixelTarget dst = {.owner=5, .stride=3};
    CHECK(ag_pool_alloc(pool, sizeof arena, 4, 9, &dst.lease) == AG_POOL_OK);
    AGTransferEndpoint src = {
        .object=1, .generation=2, .bytes=sizeof rgba, .valid_through=9, .kind=AG_X_CPU_PRIVATE,
        .format=AG_X_RGBA, .stride=3, .alignment=4, .access=AG_X_READ, .owner=5, .mapped=rgba
    };
    AGTransferRequest job = {
        .frame=9, .src_generation=2, .dst_generation=dst.lease, .owner=5,
        .caps=AG_X_CAN_CPU, .width=2, .height=2, .w=2, .h=2
    };
    AGTransferPlan plan;
    memset(&plan, 0xcd, sizeof plan);
    /* Failure after mapping releases the borrow and preserves both outputs. */
    src.bytes = 19;
    CHECK(pixels_convert(pool, &src, &dst, &job, &plan) == AG_X_BOUNDS);
    CHECK(ag_pool_stat(pool, AG_POOL_MAPS) == 0);
    for (size_t i = 0; i < sizeof plan; ++i) CHECK(((uint8_t *)&plan)[i] == 0xcd);
    for (size_t i = 0; i < 6; ++i) CHECK(arena[i] == 0xabababab);
    src.bytes = sizeof rgba;
    CHECK(ag_pool_map(pool, dst.lease) == (uint8_t *)arena);
    CHECK(pixels_convert(pool, &src, &dst, &job, &plan) == AG_X_WAIT);
    CHECK(ag_pool_unmap(pool, dst.lease) == AG_POOL_OK);

    CHECK(pixels_convert(pool, &src, &dst, &job, &plan) == AG_X_OK);
    CHECK(plan.path == AG_X_CPU_FORMAT && plan.copied_bytes == 16 && plan.spans == 2);
    CHECK(plan.params[6] == 3 && plan.pixels == 4 && !memcmp(arena, bgra, sizeof arena));

    /* An external reader pins the bytes until the last release. */
    CHECK(ag_pool_retain(pool, dst.lease) == AG_POOL_OK);
    CHECK(ag_pool_retire(pool, dst.lease) == AG_POOL_OK);
    CHECK(ag_pool_stat(pool, AG_POOL_DEFERRED) == 1 && ag_pool_destroy(pool) == AG_POOL_BUSY);
    CHECK(ag_pool_release(pool, dst.lease) == AG_POOL_OK);
    CHECK(ag_pool_release(pool, dst.lease) == AG_POOL_STALE);
    uint64_t next = 0;
    CHECK(ag_pool_alloc(pool, sizeof arena, 4, 10, &next) == AG_POOL_OK && next != dst.lease);
    CHECK(pixels_convert(pool, &src, &dst, &job, &plan) == AG_X_STALE);
    CHECK(ag_pool_retire(pool, next) == AG_POOL_OK);
    CHECK(ag_pool_stat(pool, AG_POOL_RECLAIMED) == 2 && ag_pool_stat(pool, AG_POOL_USED) == 0);
    CHECK(ag_pool_destroy(pool) == AG_POOL_OK);
    printf("BGRA %llu bytes, %u spans, %zu byte target, two leases reclaimed\n",
           (unsigned long long)plan.copied_bytes, plan.spans, sizeof(PixelTarget));
    return 0;
}
