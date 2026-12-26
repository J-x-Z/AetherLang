#include <QueueKit.h>

/* Same entry and line offsets as the exported Aether function. */
uint32_t aq_step(uint32_t v, uint32_t op) {
    if (op == 17) return ((v << 11) | (v >> 21)) * 1664525u + 1013904223u;
    if (op == 5) return __builtin_bswap32(v);
    return v ^ op;
}
