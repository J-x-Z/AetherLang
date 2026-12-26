#include "gfx_vulkan.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "vulkan:%d failed %s\n", __LINE__, #expr); exit(1); } } while (0)
#define OK(call) do { int32_t rc = (call); if (rc) { fprintf(stderr, "vulkan:%d %s -> %d %s\n", __LINE__, #call, rc, ag_vk_strerror(rc)); exit(1); } } while (0)
enum { W=13, H=7, N=W*H };

static void *load(const char *path, uint64_t *length) {
    FILE *fp = fopen(path, "rb");
    CHECK(fp && !fseek(fp, 0, SEEK_END));
    long n = ftell(fp);
    CHECK(n > 0 && n < 16*1024*1024);
    *length = (uint64_t)n;
    rewind(fp);
    void *data = malloc((size_t)n);
    CHECK(data && fread(data, 1, (size_t)n, fp) == (size_t)n);
    fclose(fp);
    return data;
}

static uint32_t bgra(uint32_t p) {
    return (p & 0xff00ff00u) | ((p & 255u) << 16) | ((p >> 16) & 255u);
}

// Optional allocation failure test. Compile vulkan.c alone with
// -Drealloc=ag_test_grow, then compile this file with -DAG_TEST_GROW.
#ifdef AG_TEST_GROW
static int reject_growth;
void *ag_test_grow(void *pointer, size_t bytes) {
    if (reject_growth) { reject_growth = 0; return NULL; }
    return realloc(pointer, bytes);
}
#endif

static void test_many_binds(ag_vk_context *c, const void *code, uint64_t size,
                            ag_vk_buffer *buffer, uint32_t stride) {
    // One dispatch per frame, two distinct pipelines. Share both pipelines
    // with another recording, cancel it and drop all external handles early.
    ag_vk_pipeline *a, *b;
    const uint32_t constants[2] = {1, W};
    OK(ag_vk_prepare(c, code, size, &a));
    OK(ag_vk_specialize(c, code, size, constants, 2, &b));
    ag_vk_view src={buffer,0,N}, dst={buffer,stride,N};
    uint32_t params[AG_VK_PARAMS] = {1,W,H,W,W,H,W,W,0,0,W,H};
    ag_vk_frame *f, *other;
    OK(ag_vk_begin(c, &f));
    OK(ag_vk_bind(f, a));
#ifdef AG_TEST_GROW
    reject_growth = 1;
    CHECK(ag_vk_bind(f, b) == AG_VK_MEMORY && !reject_growth);
    OK(ag_vk_bind(f, a)); // Dedup must still see the previous binding.
#endif
    OK(ag_vk_bind(f, b));
    OK(ag_vk_bind_force(f, a));
    OK(ag_vk_bind_force(f, b));
    OK(ag_vk_begin(c, &other));
    OK(ag_vk_bind(other, b));
    OK(ag_vk_bind(other, a));
    ag_vk_release(other);
    OK(ag_vk_dispatch(f, NULL, params, src, src, dst, N));
    CHECK(ag_vk_dispatch(f, NULL, params, src, src, dst, N) == AG_VK_BOUNDS);
    ag_vk_release(a);
    ag_vk_release(b);
    OK(ag_vk_submit(f));
    ag_vk_timing timing;
    OK(ag_vk_wait(f, &timing));
    CHECK(timing.dispatches == 1 && timing.pipeline_binds == 4);
#ifdef AG_TEST_GROW
    CHECK(timing.elided_pipeline_binds == 1);
#endif
    ag_vk_release(f);
    const uint32_t *words = ag_vk_contents(buffer);
    CHECK(words);
    for (uint32_t i = 0; i < N; i++) CHECK(words[stride+i] == bgra(words[i]));
}

int main(int argc, char **argv) {
    CHECK(argc == 3 && ag_vk_abi() == AG_VK_ABI);
    ag_vk_context *host, *c;
    OK(ag_vk_open(NULL, 2, 1, &host));
    ag_vk_host native;
    OK(ag_vk_get_host(host, &native));
    OK(ag_vk_open(&native, 1, 4, &c));
    ag_vk_caps caps;
    OK(ag_vk_get_caps(c, &caps));
    CHECK(caps.borrowed && caps.alignment_bytes >= 4);
    uint32_t align = (uint32_t)caps.alignment_bytes/4;
    uint32_t stride = ((N+align-1)/align)*align;
    uint64_t bytes = 4u*stride*sizeof(uint32_t);
    ag_vk_buffer *owner, *b, *alias, *tmp, *rejected;
    OK(ag_vk_alloc(host, bytes, &owner));
    uint32_t *words = ag_vk_contents(owner);
    CHECK(words);
    for (uint32_t i = 0; i < 4*stride; ++i) words[i] = 0xdeadbeef;
    for (uint32_t i = 0; i < N; ++i) words[i] = 0x807f0123u + 0x010307u*i;
    OK(ag_vk_import(c, ag_vk_native(owner), bytes, words, &b));
    OK(ag_vk_import(c, ag_vk_native(owner), bytes, words, &alias));
    CHECK(ag_vk_import(c, ag_vk_native(owner), bytes-4, words, &rejected) == AG_VK_ALIAS);
    CHECK(ag_vk_length(b) == bytes && ag_vk_contents(b) == words);
    OK(ag_vk_alloc(c, N*4, &tmp));
    ag_vk_view src={b,0,N}, first={alias,stride,N}, second={b,2*stride,N};
    ag_vk_view scratch={tmp,0,N}, dst={alias,3*stride,N};
    uint64_t size;
    void *code = load(argv[1], &size);
    ag_vk_pipeline *basic, *swap;
    uint32_t constants[2] = {1,W};
    OK(ag_vk_prepare(c, code, size, &basic));
    OK(ag_vk_specialize(c, code, size, constants, 2, &swap));
    free(code);
    uint32_t p[AG_VK_PARAMS] = {1,W,H,W,W,H,W,W,0,0,W,H};
    ag_vk_frame *f, *excess;
    OK(ag_vk_begin(c, &f));
    CHECK(ag_vk_begin(c, &excess) == AG_VK_BUSY && !excess);
    CHECK(ag_vk_submit(f) == AG_VK_STATE && ag_vk_poll(f, NULL) == AG_VK_STATE);
    CHECK(ag_vk_dispatch(f, NULL, p, src, src, first, N) == AG_VK_STATE);
    CHECK(ag_vk_dispatch(f, basic, p, src, src, (ag_vk_view){alias,0,N}, N) == AG_VK_ALIAS);
    CHECK(ag_vk_dispatch(f, basic, p, src, src, (ag_vk_view){b,UINT32_MAX,2}, N) == AG_VK_BOUNDS);
    CHECK(ag_vk_dispatch(f, basic, p, (ag_vk_view){owner,0,N}, src, first, N) == AG_VK_ARGUMENT);
    if (align > 1)
        CHECK(ag_vk_dispatch(f, basic, p, src, src, (ag_vk_view){alias,stride+1,N}, N) == AG_VK_ALIGNMENT);
    OK(ag_vk_dispatch(f, basic, p, src, src, first, N));
    CHECK(!ag_vk_contents(alias));
    ag_vk_release(f);
    CHECK(ag_vk_contents(b));
    OK(ag_vk_begin(c, &f));
    OK(ag_vk_bind_force(f, basic));
    OK(ag_vk_bind_force(f, basic));
    OK(ag_vk_bind(f, basic));
    OK(ag_vk_dispatch(f, NULL, p, src, src, first, N));
    p[0] = 0;
    OK(ag_vk_dispatch(f, NULL, p, first, src, second, N));
    OK(ag_vk_barrier(f));
    p[0] = 1;
    OK(ag_vk_dispatch(f, swap, p, second, src, scratch, N));
    OK(ag_vk_dispatch(f, swap, p, scratch, src, dst, N));
    CHECK(ag_vk_dispatch(f, swap, p, scratch, src, dst, N) == AG_VK_BOUNDS);
    // Simulate cache eviction and host-side resource retirement before submit.
    ag_vk_release(basic);
    ag_vk_release(tmp);
    uint32_t partial[3];
    CHECK(ag_vk_read(alias, 0, partial, 4) == AG_VK_BUSY);
    CHECK(ag_vk_write(b, 0, partial, 4) == AG_VK_BUSY);
    OK(ag_vk_submit(f));
    CHECK(ag_vk_submit(f) == AG_VK_STATE);
    int32_t pending = ag_vk_poll(f, NULL);
    CHECK(pending == AG_VK_PENDING || pending == AG_VK_OK);
    ag_vk_timing chain, fault, rows;
    OK(ag_vk_wait(f, &chain));
    OK(ag_vk_poll(f, NULL));
    ag_vk_release(f);
    CHECK(chain.dispatches == 4 && chain.pipeline_binds == 3 && chain.elided_pipeline_binds == 2);
    CHECK(chain.descriptor_binds == 4 && chain.barriers == 3 && chain.automatic_barriers == 2);
    CHECK(chain.parameter_bytes == 512 && chain.metadata_bytes == 128);
    for (uint32_t i = 0; i < N; ++i) {
        CHECK(words[first.offset+i] == bgra(words[i]));
        CHECK(words[second.offset+i] == bgra(words[i]));
        CHECK(words[dst.offset+i] == bgra(words[i]));
    }
    for (uint32_t j = 0; j < 4; ++j)
        for (uint32_t i = N; i < stride; ++i) CHECK(words[j*stride+i] == 0xdeadbeef);
    OK(ag_vk_read(b, (dst.offset+5)*4, partial, sizeof partial));
    CHECK(!memcmp(partial, words+dst.offset+5, sizeof partial));
    CHECK(ag_vk_read(b, UINT64_MAX, partial, 4) == AG_VK_BOUNDS);

    OK(ag_vk_begin(c, &f));
    OK(ag_vk_dispatch(f, swap, p, src, src, first, N));
    p[10] = W+1; // Intentional mismatch with the specialized width.
    OK(ag_vk_dispatch(f, swap, p, src, src, second, N));
    p[10] = W;
    OK(ag_vk_dispatch(f, swap, p, src, src, dst, N));
    ag_vk_release(swap);
    ag_vk_release(alias);
    ag_vk_release(b);
    OK(ag_vk_submit(f));
    CHECK(ag_vk_wait(f, &fault) == AG_VK_FAULT && fault.fault_dispatch == 2 && fault.fault == 1);
    ag_vk_release(f);
    ag_vk_stats stats;
    OK(ag_vk_get_stats(c, &stats));
    CHECK(stats.imports == 2 && stats.allocations == 1 && stats.pipeline_builds == 2 && !stats.live_bytes);
    CHECK(stats.completions == 2 && stats.submissions == 2 && stats.failures == 1 && !stats.in_flight);
    CHECK(stats.read_bytes == sizeof partial && stats.backpressure == 1 && stats.dispatches == 7);
    ag_vk_release(c);

    // The borrowed context must not have destroyed or unmapped the host device.
    code = load(argv[1], &size);
    memset(words+stride, 0, N*sizeof *words);
    test_many_binds(host, code, size, owner, stride);
    free(code);
    code = load(argv[2], &size);
    ag_vk_pipeline *probe;
    OK(ag_vk_prepare(host, code, size, &probe));
    free(code);
    OK(ag_vk_begin(host, &f));
    p[0] = 65535*64;
    ag_vk_view one = {owner,0,1}, last = {owner,stride,1};
    OK(ag_vk_dispatch(f, probe, p, one, one, last, p[0]+1));
    ag_vk_release(probe);
    OK(ag_vk_submit(f));
    OK(ag_vk_wait(f, &rows));
    CHECK(rows.groups_y == 2 && rows.groups_x == 32768);
    CHECK(words[stride] == words[0] + words[0]);
    ag_vk_release(f);
    ag_vk_release(owner);
    ag_vk_release(host);
    printf("%s\n", caps.name);
    printf("alignment_bytes=%" PRIu64 " timestamp_bits=%u api=%u driver=%u vendor=%u device=%u "
           "chain_dispatches=%u pipeline_binds=%u elided_pipeline_binds=%u descriptor_binds=%u "
           "barriers=%u automatic_barriers=%u chain_gpu_ns=%" PRIu64 " chain_elapsed_ns=%" PRIu64 " "
           "words_per_view=%u expected_fault_dispatch=%u rows_x=%u rows_y=%u checked_id=%u "
           "partial_read_bytes=%" PRIu64 " live_bytes_after_release=%" PRIu64 " control_bytes=%" PRIu64 " "
           "observed_pending=%u distinct_binds_with_one_dispatch=2\n",
           caps.alignment_bytes, caps.timestamp_bits, caps.api, caps.driver, caps.vendor, caps.device,
           chain.dispatches, chain.pipeline_binds, chain.elided_pipeline_binds, chain.descriptor_binds,
           chain.barriers, chain.automatic_barriers, chain.gpu_ns, chain.elapsed_ns, N, fault.fault_dispatch,
           rows.groups_x, rows.groups_y, p[0], stats.read_bytes, stats.live_bytes, stats.control_bytes,
           pending == AG_VK_PENDING);
    return 0;
}
