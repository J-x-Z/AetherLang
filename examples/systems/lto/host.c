#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#ifndef BUILD_TAG
#define BUILD_TAG 71017
#endif
#ifdef REFERENCE
static uint32_t aq_version(void) { return 1; }
static uint32_t aq_step(uint32_t x, uint32_t op) {
    (void)op;
    return ((x << 11) | (x >> 21)) * 1664525u + 1013904223u;
}
static void aq_transform(uint32_t *p, uint32_t n, uint32_t salt) {
    for (uint32_t i = 0; i < n; ++i) p[i] = __builtin_bswap32(p[i] ^ salt) + 33u*i;
}
#else
#include <QueueKit.h>
#endif

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
enum { WORDS = 8191 };
int main(int argc, char **argv) {
    if (aq_version() != 1) return 2;
    uint32_t seed = argc > 1 ? (uint32_t)strtoul(argv[1], 0, 10) : 23;
    uint32_t count = argc > 2 ? (uint32_t)strtoul(argv[2], 0, 10) : 250000;
    uint32_t rounds = argc > 3 ? (uint32_t)strtoul(argv[3], 0, 10) : 128;
    uint32_t q[WORDS], x = seed;
#ifdef ROUTE
    x = aq_route(seed);
#endif
    for (uint32_t i = 0; i < WORDS; ++i) q[i] = seed ^ (i * 2654435761u);
    uint64_t t0 = now();
    for (uint32_t i = 0; i < count; ++i) x = aq_step(x ^ i, 17);
    uint64_t t1 = now();
    for (uint32_t r = 0; r < rounds; ++r) aq_transform(q, WORDS, seed + r);
    uint64_t t2 = now();
    uint32_t hash = 0;
    for (uint32_t i = 0; i < WORDS; ++i) hash = 31u*hash + q[i];
    printf("%u %u %u %llu %llu\n", BUILD_TAG, x, hash,
           (unsigned long long)(t1-t0), (unsigned long long)(t2-t1));
}
