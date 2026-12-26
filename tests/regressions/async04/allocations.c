/* Measure only allocation calls issued by the generated task program. */
#include <stdio.h>
#include <stdlib.h>

static size_t allocations, live;

static void report(void) {
    printf("allocations=%zu live=%zu\n", allocations, live);
    if (live) abort();
}

void *async_checked_malloc(size_t size) {
    const char *oom = getenv("AETH_TEST_ASYNC_OOM");
    if (oom && oom[0] == '1') return NULL;
    if (!allocations && atexit(report) != 0) abort();
    void *pointer = malloc(size);
    if (!pointer) abort();
    ++allocations;
    ++live;
    return pointer;
}

void async_checked_free(void *pointer) {
    if (!pointer || !live) abort();
    --live;
    free(pointer);
}
