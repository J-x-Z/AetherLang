// A small CPU host. Reuse the compiled 2x plan for a clipped update and
// an idle frame. Stride is measured in pixels, including row padding.
#include "aether_graphics.h"
#include <array>
#include <cstdint>
#include <cstdio>
#include <memory>

int main() {
    // Arithmetic-only check for a large external view, no allocation.
    constexpr uint64_t extent = uint64_t(1)<<34;
    if (ag_view_range(extent, UINT32_MAX-63, 64, 64) ||
        ag_view_range(extent-1, UINT32_MAX-63, 64, 64) != AG_BOUNDS ||
        ag_view_range(extent+4, UINT32_MAX-62, 64, 64) != AG_BOUNDS ||
        ag_view_range(extent, 0, 64, UINT64_MAX) != AG_BOUNDS) return 8;
    constexpr uint32_t sw = 5, sh = 3, dw = 2*sw, dh = 2*sh, stride = dw+3;
    constexpr uint32_t untouched = 0xcdcdcdcd;
    std::array<uint32_t, sw*sh> source{};
    std::array<uint32_t, stride*dh + 2> target{};
    for (unsigned i = 0; i < source.size(); ++i) source[i] = 0xff120000u + i;
    target.fill(untouched);

    AGImageDesc desc{};
    if (ag_graphics_abi() != AG_GRAPHICS_ABI || ag_image_init(&desc, sw, sh, dw, dh)) return 1;
    desc.dst_stride = stride;
    AGImage *raw = nullptr;
    if (ag_image_compile(&desc, AG_FUSED, 0, &raw)) return 2;
    std::unique_ptr<AGImage, decltype(&ag_image_drop)> image(raw, ag_image_drop);
    if (!image || ag_image_steps(image.get()) != 1 || ag_image_bytes(image.get())) return 3;

    AGPixels views[4] = {{source.data(), source.size()*sizeof(uint32_t)}, {},
                         {target.data()+1, stride*dh*sizeof(uint32_t)}, {}};
    desc.x = 1;
    desc.y = 1;
    desc.width = 7;
    desc.height = 3;
    if (ag_image_cpu(image.get(), &desc, views)) return 4;
    unsigned changed = 0;
    for (unsigned y = 0; y < dh; ++y) {
        for (unsigned x = 0; x < stride; ++x) {
            bool inside = x >= desc.x && x < desc.x+desc.width && y >= desc.y && y < desc.y+desc.height;
            uint32_t expected = inside ? source[(y/2)*sw + x/2] : untouched;
            if (target[1 + y*stride + x] != expected) return 5;
            if (inside) ++changed;
        }
    }
    if (target.front() != untouched || target.back() != untouched) return 6;
    auto before = target;
    desc.width = 0;
    if (ag_image_cpu(image.get(), &desc, views) || before != target) return 7;
    std::printf("{\"scale\":2,\"damage_pixels\":%u,\"unchanged_words\":%zu,\"idle_unchanged\":true}\n",
                changed, target.size()-changed);
    return 0;
}
