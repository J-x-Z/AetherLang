// A native CLI has no Cocoa event loop to drain autoreleased capability data.
#include <runtime/compute/provider.h>
#include <malloc/malloc.h>
#include <stdio.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    int32_t code;
    int64_t native;
    void *ctx = aether_gpu_open(AETHER_GPU_METAL, argv[1], &code, &native);
    if (!ctx) {
        fprintf(stderr, "Metal open failed (%d, %lld)\n", code, (long long)native);
        return 3;
    }
    AetherGpuCaps first, cur;
    aether_gpu_caps(ctx, &first);
    if (!first.name[0] || !first.max_buffer_bytes) {
        aether_gpu_close(ctx);
        return 4;
    }
    for (int i = 0; i < 1024; i++) aether_gpu_caps(ctx, &cur);
    malloc_statistics_t before = {0}, after = {0};
    malloc_zone_statistics(NULL, &before);
    int stable = 1;
    for (int i = 0; i < 65536; i++) {
        memset(&cur, 0xa5, sizeof(cur));
        aether_gpu_caps(ctx, &cur);
        if (cur.device_id != first.device_id ||
            cur.max_buffer_bytes != first.max_buffer_bytes ||
            cur.unified_memory != first.unified_memory ||
            memcmp(cur.name, first.name, sizeof(cur.name))) {
            stable = 0;
            break;
        }
    }
    malloc_zone_statistics(NULL, &after);
    aether_gpu_close(ctx);
    long long bytes = (long long)after.size_in_use - (long long)before.size_in_use;
    long long live = (long long)after.blocks_in_use - (long long)before.blocks_in_use;
    printf("metal caps queries=65536 stable=%d live_delta=%lld bytes_delta=%lld\n",
           stable, live, bytes);
    // Allow fixed process bookkeeping, but not even one retained object per call.
    return stable && live <= 1024 && bytes <= 256 * 1024 ? 0 : 5;
}
