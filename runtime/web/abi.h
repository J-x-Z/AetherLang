#pragma once
#include <stdint.h>
typedef struct {
    uint8_t *input, *prior, *output;
    uint32_t length, previous, capacity, op, seed, tick, first, items, budget;
    uint32_t written, saved;
} WebRequest;
enum { AW_INVALID=401, AW_LIMIT=402, AW_VERSION=403, AW_UNSUPPORTED=404,
       AW_CORRUPT=405, AW_NUMERIC=406, AW_STALE=407, AW_CLOSED=408 };
#ifdef AW_MAIN
extern int32_t aw_main(void);
static int32_t aether_run(WebRequest *r) {
    if (r->capacity<4 || r->length || r->previous || r->op) return AW_INVALID;
    *(int32_t *)r->output=aw_main();
    r->written=4;
    return 0;
}
#else
extern int32_t aether_run(WebRequest *);
#endif
