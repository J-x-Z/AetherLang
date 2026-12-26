#include "ac_host.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

static uint32_t count;
static uint64_t last_n;
static const void *last_x, *last_y;
static void *last_out;
static void trace(const void *x, const void *y, void *out, uint64_t n) {
    ++count;
    last_n = n;
    last_x = x;
    last_y = y;
    last_out = out;
}
static void add(const void *a, const void *b, void *output, uint64_t n) {
    const uint32_t *x = a, *y = b;
    uint32_t *out = output;
    for (uint64_t i = 0; i < n; ++i) out[i] = x[i]+y[i];
}

int main(void) {
    char json[AC_HOST_INFO_CAP], exact[AC_HOST_INFO_CAP+1];
    uint32_t bits = ac_host_features();
    int32_t len = ac_host_info(json, sizeof json);
    assert(len > 0 && (size_t)len == strlen(json));
    assert((size_t)len < sizeof json);
    memset(exact, '!', sizeof exact);
    assert(ac_host_info(NULL, sizeof json) < 0);
    assert(ac_host_info(exact, 0) < 0);
    assert(ac_host_info(exact, 1) < 0);
    assert(ac_host_info(exact, (uint32_t)len) < 0);
    for (size_t i = 0; i < sizeof exact; ++i) assert(exact[i] == '!');
    assert(ac_host_info(exact, (uint32_t)len+1) == len);
    assert(!strcmp(json, exact) && exact[len+1] == '!');
    assert(!(bits & AC_HOST_SVE2) || (bits & AC_HOST_SVE));
    assert(!(bits & (AC_HOST_AVX2 | AC_HOST_AVX512F | AC_HOST_F16C)) || (bits & AC_HOST_AVX));
    ac_host_invoke(NULL, NULL, NULL, NULL, 0);
    ac_host_invoke(trace, NULL, NULL, NULL, 0);
    assert(count == 1 && !last_x && !last_y && !last_out && !last_n);
    assert(ac_host_time(NULL, NULL, NULL, NULL, 0, 1) == UINT64_MAX);
    assert(ac_host_time(trace, NULL, NULL, NULL, 0, 0) == UINT64_MAX);
    assert(count == 1);
    const uint64_t wide = UINT64_C(0x100000003);
    assert(ac_host_time(trace, json+1, exact, exact, wide, 13) != UINT64_MAX);
    assert(count == 14 && last_x == json+1 && last_y == exact && last_out == exact && last_n == wide);
    assert(ac_host_time(trace, NULL, NULL, NULL, 0, 2) != UINT64_MAX);
    assert(count == 16 && !last_n);
    enum { N = 8193, REPS = 64 };
    static uint32_t x[N], y[N], out[N+1];
    for (uint32_t i = 0; i < N; ++i) {
        x[i] = UINT32_MAX-i;
        y[i] = 17*i+1;
    }
    out[N] = 0x71u;
    uint64_t ns = ac_host_time(add, x, y, out, N, REPS);
    assert(ns != UINT64_MAX && ns > 0 && out[N] == 0x71u);
    for (uint32_t i = 0; i < N; ++i) assert(out[i] == x[i]+y[i]);
    ac_host_invoke(add, x, y, x, N);
    assert(!memcmp(x, out, sizeof x));
    puts(json);
    printf("{\"mask\":%" PRIu32 ",\"bytes\":%" PRId32 ",\"n\":%d,\"reps\":%d,\"ns\":%" PRIu64 "}\n",
           bits, len, N, REPS, ns);
    return 0;
}
