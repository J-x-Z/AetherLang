/* Test only. Redirect just the generated module's allocator calls. Excludes
 * runtime, system and allocator metadata from requested live heap bytes. */
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <inttypes.h>
#include <string.h>

typedef union { size_t size; max_align_t align; } Prefix;
static uint64_t left, calls, live, peak;
void replay_arm(uint64_t position) { left = position; }
uint64_t replay_live(void) { return live; }

void *replay_realloc(void *pointer, size_t n) {
    ++calls;
    if ((left && !--left) || n > SIZE_MAX - sizeof(Prefix)) return NULL;
    Prefix *base = pointer ? (Prefix *)pointer - 1 : NULL;
    size_t previous = base ? base->size : 0;
    Prefix *p = realloc(base, sizeof(Prefix) + n);
    if (!p) return NULL;
    p->size = n;
    live = live - previous + n;
    if (live > peak) peak = live;
    return p + 1;
}

void *replay_malloc(size_t n) { return replay_realloc(NULL, n); }
void *replay_calloc(size_t count, size_t size) {
    if (size && count > SIZE_MAX / size) return NULL;
    void *p = replay_malloc(count * size);
    if (p) memset(p, 0, count * size);
    return p;
}

void replay_free(void *pointer) {
    if (!pointer) return;
    Prefix *base = (Prefix *)pointer - 1;
    if (base->size > live) abort();
    live -= base->size;
    free(base);
}

__attribute__((destructor)) static void report(void) {
    fprintf(stderr, "replay_heap %" PRIu64 " %" PRIu64 " %" PRIu64 "\n", peak, calls, live);
    if (live || !calls) abort();
}
