// Freestanding aggregate initialization may call this symbol even at -O0.
#include <stddef.h>

void *memset(void *destination, int value, size_t size) {
    unsigned char *bytes = destination;
    for (size_t i = 0; i < size; ++i)
        bytes[i] = (unsigned char)value;
    return destination;
}

// Strictly aligned targets may lower record traffic to these freestanding
// symbols even when no library calls exist in the original source.
#include <stdint.h>

void *memcpy(void *restrict destination, const void *restrict source, size_t size) {
    unsigned char *out = destination;
    const unsigned char *in = source;
    for (size_t i = 0; i < size; ++i)
        out[i] = in[i];
    return destination;
}

void *memmove(void *destination, const void *source, size_t size) {
    unsigned char *out = destination;
    const unsigned char *in = source;
    if ((uintptr_t)out > (uintptr_t)in) {
        while (size) {
            --size;
            out[size] = in[size];
        }
    } else if (out != in) {
        for (size_t i = 0; i < size; ++i)
            out[i] = in[i];
    }
    return destination;
}
