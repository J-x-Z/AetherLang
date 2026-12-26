/* Native client. Compile against ac_device.h plus a composite device library.
 * Run: ./device BACKEND /path/provider /path/add.adk /path/mul.adk */
#include "ac_device.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "device.c:%d: %s\n", __LINE__, #expr); exit(1); \
} } while (0)

static unsigned char *image(const char *path, uint64_t *length) {
    FILE *f = fopen(path, "rb");
    CHECK(f && !fseek(f, 0, SEEK_END));
    long len = ftell(f);
    CHECK(len > 0 && len <= 16777296 && !fseek(f, 0, SEEK_SET));
    *length = (uint64_t)len;
    unsigned char *data = malloc(*length);
    CHECK(data && fread(data, 1, *length, f) == *length && !fclose(f));
    return data;
}

static uint64_t chain(void *s, int mul, uint32_t n) {
    ACDStats before, after;
    CHECK(!acd_stats(s, &before));
    uint32_t *x = malloc(n * 4), *y = malloc(n * 4), *result = malloc(n * 4);
    CHECK(x && y && result);
    for (uint32_t i = 0; i < n; i++) {
        x[i] = 0x9e3779b9u * i + n;
        y[i] = 0xf35aa0b1u * i + 17u;
    }
    int a = acd_alloc(s, ACD_U32, n), b = acd_alloc(s, ACD_U32, n);
    int tmp = acd_alloc(s, ACD_U32, n), out = acd_alloc(s, ACD_U32, n);
    CHECK(a >= 0 && b >= 0 && tmp >= 0 && out >= 0);
    CHECK(!acd_upload(s, a, x, n) && !acd_upload(s, b, y, n));
    CHECK(!acd_submit(s, 0, a, b, tmp, n));
    CHECK(!acd_stats(s, &after) && after.pending == 1 && after.buffers == 4);
    CHECK(acd_read(s, tmp, result, n) == ACD_BUSY);
    CHECK(acd_free(s, b) == ACD_BUSY && acd_unload(s, mul) == ACD_BUSY);
    CHECK(!acd_wait(s));
    CHECK(!acd_submit(s, mul, tmp, b, out, n) && !acd_wait(s));
    CHECK(!acd_submit(s, 0, out, a, tmp, n) && !acd_wait(s));
    CHECK(!acd_stats(s, &after) && !after.pending && !after.failure);
    CHECK(after.downloaded_bytes == before.downloaded_bytes);
    CHECK(after.uploaded_bytes - before.uploaded_bytes == 8 * n);
    CHECK(after.passes - before.passes == 3 && after.waits - before.waits == 3);
    CHECK(after.transfer_submits == before.transfer_submits);
    CHECK(!acd_read(s, tmp, result, n));
    uint64_t sum = 0;
    for (uint32_t i = 0; i < n; i++) {
        CHECK(result[i] == (x[i] + y[i]) * y[i] + x[i]);
        sum += result[i];
    }
    CHECK(!acd_free(s, a) && !acd_free(s, b) && !acd_free(s, tmp) && !acd_free(s, out));
    CHECK(!acd_stats(s, &after) && after.used_bytes == before.used_bytes && !after.buffers);
    CHECK(after.downloaded_bytes - before.downloaded_bytes == 4 * n);
    free(x); free(y); free(result);
    return sum;
}

int main(int argc, char **argv) {
    CHECK(argc == 5 && acd_abi() == 1 && sizeof(ACDStats) == 88);
    int backend = atoi(argv[1]);
    int32_t err = 1;
    uint64_t length;
    unsigned char *adk = image(argv[3], &length);
    void *s = acd_open(backend, argv[2], 8u << 20, adk, length, &err);
    if (!s) fprintf(stderr, "acd_open: %d\n", err);
    CHECK(s && !err);
    free(adk);
    adk = image(argv[4], &length);
    int mul = acd_load(s, adk, length);
    CHECK(mul == 1);
    free(adk);
    const uint32_t sizes[] = {1, 63, 64, 65, 129, 4097, 65537};
    uint64_t sum = 0;
    for (unsigned i = 0; i < sizeof(sizes)/sizeof(*sizes); i++) sum += chain(s, mul, sizes[i]);
    ACDStats a;
    CHECK(!acd_unload(s, mul) && !acd_stats(s, &a) && a.kernels == 1);
    printf("{\"checksum\":%" PRIu64 ",\"peak_bytes\":%" PRIu64 ",\"passes\":%" PRIu64
           ",\"waits\":%" PRIu64 ",\"uploaded\":%" PRIu64 ",\"downloaded\":%" PRIu64
           ",\"transfer_submits\":%" PRIu64 ",\"transfer_bytes\":%" PRIu64 "}\n",
           sum, a.peak_bytes, a.passes, a.waits, a.uploaded_bytes, a.downloaded_bytes,
           a.transfer_submits, a.transfer_bytes);
    acd_close(s);
    return 0;
}
