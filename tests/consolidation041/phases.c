/* Timing shim for private instrumented copies of the single-threaded frontend.
 * Nested calls of one kind are counted but not double-charged. Different
 * kinds can nest, so never add their inclusive durations together. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint64_t cons_clock(void);
enum { PHASES = 10 };
struct counters { unsigned depth, count; uint64_t start, elapsed; };
static struct counters rows[PHASES];

void phase_open(int k) {
    if ((unsigned)k >= PHASES) abort();
    struct counters *r = &rows[k];
    r->count++;
    if (!r->depth++) r->start = cons_clock();
}
void phase_close(int k) {
    if ((unsigned)k >= PHASES || rows[k].depth == 0) abort();
    struct counters *r = &rows[k];
    if (!--r->depth) r->elapsed += cons_clock() - r->start;
}
void phase_report(void) {
    for (int i = 0; i < PHASES; ++i) {
        if (rows[i].depth) abort();
        printf("%d %u %llu\n", i, rows[i].count, (unsigned long long)rows[i].elapsed);
    }
}
