/* The timer and both indirect destinations are shared by every language. */
#define _POSIX_C_SOURCE 200809L
#include <QueueKit.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

typedef uint32_t (*Step)(uint32_t, uint32_t);

__attribute__((noinline))
static uint32_t other(uint32_t x, uint32_t op) { return x + op; }

/* The callable must not be constant-propagated before profile collection. */
__attribute__((used, noinline))
uint32_t dispatch(Step fn, uint32_t x, uint32_t op) { return fn(x, op); }

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    uint32_t x = (uint32_t)strtoul(argv[1], NULL, 10);
    uint32_t count = (uint32_t)strtoul(argv[2], NULL, 10);
    uint32_t flip = (uint32_t)strtoul(argv[3], NULL, 10);
    uint64_t start = now();
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t op = (i & 31u) == 1 ? 5 : (i & 31u) == 2 ? 7 : 17;
        Step fn = (((i & 1023u) != 0) ^ flip) ? aq_step : other;
        x = dispatch(fn, x ^ i, op);
    }
    printf("%u %llu\n", x, (unsigned long long)(now() - start));
    return 0;
}
