// IOSurface provides Metal textures. The devicec ABI consumes buffers, so the
// portable fallback explicitly copies only the requested bytes under a CPU lock.
#import "gfx_metal.h"
#import <IOSurface/IOSurface.h>

static int32_t transfer(ag_metal_buffer *b, uint64_t offset, void *surface,
                        uint64_t surface_offset, uint64_t bytes, int from_surface) {
    if (!b || !surface || !bytes) return AG_METAL_ARGUMENT;
    IOSurfaceRef s = (IOSurfaceRef)surface;
    if (IOSurfaceGetPlaneCount(s) > 1) return AG_METAL_UNSUPPORTED;
    size_t length = IOSurfaceGetAllocSize(s);
    if (surface_offset > length || bytes > length - surface_offset ||
        offset > ag_metal_length(b) || bytes > ag_metal_length(b) - offset) return AG_METAL_BOUNDS;
    IOSurfaceLockOptions flags = from_surface ? kIOSurfaceLockReadOnly : 0;
    if (IOSurfaceLock(s, flags, NULL) != KERN_SUCCESS) return AG_METAL_DEVICE;
    uint8_t *base = IOSurfaceGetBaseAddress(s);
    int32_t status = AG_METAL_UNSUPPORTED;
    if (base) {
        if (from_surface) status = ag_metal_write(b, offset, base + surface_offset, bytes);
        else status = ag_metal_read(b, offset, base + surface_offset, bytes);
    }
    if (IOSurfaceUnlock(s, flags, NULL) != KERN_SUCCESS) return AG_METAL_DEVICE;
    return status;
}
int32_t ag_metal_from_surface(ag_metal_buffer *b, uint64_t offset,
                              void *surface, uint64_t surface_offset, uint64_t bytes) {
    return transfer(b, offset, surface, surface_offset, bytes, 1);
}
int32_t ag_metal_to_surface(ag_metal_buffer *b, uint64_t offset,
                            void *surface, uint64_t surface_offset, uint64_t bytes) {
    return transfer(b, offset, surface, surface_offset, bytes, 0);
}
