// Independent scalar test runtime for QIR examples (at most 3q).
// The generated LLVM IR is linked and executed, not interpreted as text.
#include <assert.h>
#include <complex.h>
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

extern int64_t aether_entry(void);
static double complex state[8];
static unsigned results, written, outputs, reads, resets, rotations;
static double uniform;

static unsigned wire(void *q) {
    assert((uintptr_t)q < 3);
    return 1u << (uintptr_t)q;
}

void __quantum__rt__initialize(void *env) {
    assert(!env);
    memset(state, 0, sizeof(state));
    state[0] = 1;
    results = written = outputs = reads = resets = rotations = 0;
}

static void mix(unsigned bit, unsigned when, double complex a, double complex b,
                double complex c, double complex d) {
    for (unsigned i = 0; i < 8; i++) {
        if ((i & bit) || (i & when) != when)
            continue;
        const double complex x = state[i], y = state[i | bit];
        state[i] = a * x + b * y;
        state[i | bit] = c * x + d * y;
    }
}

void __quantum__qis__h__body(void *q) {
    const double s = sqrt(0.5);
    mix(wire(q), 0, s, s, s, -s);
}

void __quantum__qis__x__body(void *q) {
    mix(wire(q), 0, 0, 1, 1, 0);
}

void __quantum__qis__y__body(void *q) {
    mix(wire(q), 0, 0, -I, I, 0);
}

void __quantum__qis__z__body(void *q) {
    mix(wire(q), 0, 1, 0, 0, -1);
}

void __quantum__qis__cz__body(void *c, void *q) {
    assert(c != q);
    mix(wire(q), wire(c), 1, 0, 0, -1);
}

void __quantum__qis__swap__body(void *a, void *b) {
    assert(a != b);
    const unsigned x = wire(a), y = wire(b);
    for (unsigned i = 0; i < 8; i++) {
        if (!(i & x) && !(i & y)) {
            double complex tmp = state[i | x];
            state[i | x] = state[i | y];
            state[i | y] = tmp;
        }
    }
}

void __quantum__qis__cnot__body(void *c, void *q) {
    assert(c != q);
    mix(wire(q), wire(c), 0, 1, 1, 0);
}

void __quantum__qis__rx__body(double angle, void *q) {
    const double x = cos(angle / 2), y = sin(angle / 2);
    mix(wire(q), 0, x, -I * y, -I * y, x);
    rotations++;
}

void __quantum__qis__ry__body(double angle, void *q) {
    const double x = cos(angle / 2), y = sin(angle / 2);
    mix(wire(q), 0, x, -y, y, x);
    rotations++;
}

void __quantum__qis__rz__body(double angle, void *q) {
    mix(wire(q), 0, cexp(-I * angle / 2), 0, 0, cexp(I * angle / 2));
    rotations++;
}

static bool measure(void *q) {
    const unsigned bit = wire(q);
    double p[2] = {0, 0};
    for (unsigned i = 0; i < 8; i++)
        p[!!(i & bit)] += creal(conj(state[i]) * state[i]);
    assert(fabs(p[0] + p[1] - 1) < 1e-12);
    const bool value = uniform >= p[0];
    assert(p[value] > 0);
    for (unsigned i = 0; i < 8; i++)
        state[i] = !!(i & bit) == value ? state[i] / sqrt(p[value]) : 0;
    return value;
}

void __quantum__qis__mz__body(void *q, void *r) {
    const unsigned mask = wire(r);
    results = (results & ~mask) | (measure(q) ? mask : 0);
    written |= mask;
}

void __quantum__qis__reset__body(void *q) {
    if (measure(q))
        __quantum__qis__x__body(q);
    resets++;
}

bool __quantum__rt__read_result(void *r) {
    assert(written & wire(r));
    reads++;
    return (results & wire(r)) != 0;
}

void __quantum__rt__result_record_output(void *r, const char *label) {
    assert((uintptr_t)r == outputs && (written & wire(r)));
    const char *labels[] = {"c0", "c1", "c2"};
    assert(label && outputs < 3 && !strcmp(label, labels[outputs]));
    outputs++;
}

int main(int argc, char **argv) {
    assert(argc == 2 && (!strcmp(argv[1], "2") || !strcmp(argv[1], "3")));
    const unsigned expected = argv[1][0] - '0';
    for (unsigned k = 0; k < 2; ++k) {
        uniform = k ? 0.875 : 0.125;
        if (aether_entry() != 0 || outputs != expected)
            return 1;
        printf("bits=%u reads=%u resets=%u rotations=%u\n", results, reads, resets, rotations);
    }
    return 0;
}
