/* Inspect only the test-owned buffer immediately before free, never after. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static uint8_t *watched;
static size_t n;
static unsigned fills, releases;
int32_t secret_test_fill(uint8_t *p, uint64_t length) {
    if ((watched && p != watched) || length != 257) return 61;
    watched = p;
    n = (size_t)length;
    ++fills;
    return fread(p, 1, n, stdin) == n && p[0] != 0 ? 0 : 62;
}

void secret_test_free(void *p) {
    if (p && p == watched) {
        const volatile uint8_t *bytes = p;
        for (size_t i=0; i<n; ++i) if (bytes[i]) exit(63);
        ++releases;
        watched = NULL;
    }
    free(p);
}

int32_t secret_test_done(void) {
    return watched || fills != 5 || releases != 4 ? 64 : 0;
}
