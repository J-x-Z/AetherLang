/* Inspect only the test-owned buffer immediately before free, never after. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static unsigned fills;
#ifndef SECRET_TEST_DIRECT
static uint8_t *watched;
static size_t n;
static unsigned releases;
#endif
int32_t secret_test_fill(uint8_t *p, uint64_t length) {
    if (!p || length != 257) return 61;
#ifdef _WIN32
    /* Both test paths read binary frames. Disable CRLF and Ctrl-Z handling. */
    if (!fills && _setmode(_fileno(stdin), _O_BINARY) == -1) return 60;
#endif
#ifndef SECRET_TEST_DIRECT
    if (watched && p != watched) return 61;
    watched = p;
    n = (size_t)length;
#endif
    ++fills;
    return fread(p, 1, length, stdin) == length && p[0] != 0 ? 0 : 62;
}

#ifndef SECRET_TEST_DIRECT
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
#else
int32_t secret_test_done(void) {
    return fills != 5 ? 64 : 0;
}
#endif
