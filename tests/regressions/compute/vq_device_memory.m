// Test harness. Sample resources associated with the default Metal device,
// including provider/driver caches. This is separate from ADK queue charges.
#import <Metal/Metal.h>

uint64_t vqb_device_bytes(void) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        return dev ? (uint64_t)dev.currentAllocatedSize : UINT64_MAX;
    }
}
