// Standalone 2x compositor. The host supplies time, persistent storage and the
// borrowed pixels. Aether compiles the plans, tests equivalence and selects a
// bounded, measured policy. No runtime Python, compiler or source tree.
#include "aether_graphics.h"
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <sys/utsname.h>
#include <unistd.h>
#include <vector>

using Bytes = std::vector<uint8_t>;
using Clock = std::chrono::steady_clock;
using Image = std::unique_ptr<AGImage, decltype(&ag_image_drop)>;
using Renderer = std::unique_ptr<AGRenderer, decltype(&ag_renderer_drop)>;

static void check(int status) {
    if (status) throw std::runtime_error("graphics status " + std::to_string(status));
}

static Bytes read_file(const std::string &path, bool optional = false) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    if (!file && optional) return {};
    auto n = file.tellg();
    if (n <= 0 || n > 1048576) {
        if (optional) return {};
        throw std::runtime_error("missing or oversized SDK asset");
    }
    Bytes bytes(static_cast<size_t>(n));
    file.seekg(0);
    if (!file.read(reinterpret_cast<char *>(bytes.data()), n))
        throw std::runtime_error("short read");
    return bytes;
}

// The caller owns the cache directory. Never publish an incomplete profile.
static bool publish(const std::string &path, const Bytes &bytes) {
    std::string temp = path + ".XXXXXX";
    int fd = mkstemp(temp.data());
    if (fd < 0) return false;
    ssize_t n = write(fd, bytes.data(), bytes.size());
    if (!close(fd) && n == static_cast<ssize_t>(bytes.size()) && !rename(temp.c_str(), path.c_str())) return true;
    unlink(temp.c_str());
    return false;
}

static Image compile(const AGImageDesc &d, uint32_t mode) {
    AGImage *ptr = nullptr;
    check(ag_image_compile(&d, mode, 32u << 20, &ptr));
    return Image(ptr, ag_image_drop);
}

#ifdef AG_WITH_METAL
template<class T> using Metal = std::unique_ptr<T, decltype(&ag_metal_release)>;
#endif

int main(int argc, char **argv) try {
    if (argc != 4 || (std::strcmp(argv[3],"full") && std::strcmp(argv[3],"damage"))) {
        std::cerr << "usage: adaptive SDK CACHE_DIRECTORY full|damage\n";
        return 2;
    }
    if (ag_graphics_abi() != AG_GRAPHICS_ABI || ag_equiv_abi() != AG_EQ_ABI) return 3;
    const bool dirty = !std::strcmp(argv[3],"damage");
    constexpr uint32_t w = 1920, h = 1080, pixels = w*h;
    AGImageDesc d{};
    check(ag_image_init(&d, w/2, h/2, w, h));
    d.ops |= AG_READ_BGRA | AG_GAMMA2 | AG_PREMULTIPLY | AG_OVER;
    if (dirty) { d.x=121; d.y=63; d.width=240; d.height=135; }
    Image separate = compile(d, AG_SEPARATE), fused = compile(d, AG_FUSED);
    std::array<uint32_t,4> count{pixels/4, pixels, pixels, uint32_t(ag_image_bytes(separate.get())/4)};
    AGPixels views[4]{};
    std::array<std::vector<uint32_t>,4> local;
    const std::string sdk = argv[1];
    Bytes config = read_file(sdk + "/sdk.json"), code = config;
    struct utsname ident{};
    if (uname(&ident)) return 4;
    std::string device = std::string(ident.sysname) + "/" + ident.machine;
    std::string caps = "cpu-rows-v1", driver = ident.release;
    uint32_t allowed = 1u << AG_CPU;
#ifdef AG_WITH_METAL
    ag_metal_context *opened = nullptr;
    if ((ag_graphics_backends() & (1u << AG_METAL)) && !ag_metal_open(nullptr, nullptr, 12, 2, &opened))
        allowed |= 1u << AG_METAL;
    Metal<ag_metal_context> context(opened, ag_metal_release);
    std::vector<Metal<ag_metal_buffer>> buffers;
    AGView gpu[4]{};
    if (context) {
        ag_metal_caps gpu_caps{};
        check(ag_metal_get_caps(context.get(), &gpu_caps));
        device += std::string("/") + gpu_caps.name;
        caps = gpu_caps.fingerprint;
        code = read_file(sdk + "/kernels/gfx_image.metal");
    }
#endif
    for (unsigned i=0; i<4; ++i) {
        uint32_t *ptr = nullptr;
#ifdef AG_WITH_METAL
        if (context) {
            ag_metal_buffer *b = nullptr;
            check(ag_metal_alloc(context.get(), 4ull*count[i], &b));
            buffers.emplace_back(b, ag_metal_release);
            gpu[i] = {b, 0, count[i]};
            ptr = static_cast<uint32_t *>(ag_metal_contents(b));
        } else
#endif
        {
            local[i].resize(count[i]);
            ptr = local[i].data();
        }
        if (!ptr) throw std::runtime_error("unavailable host mapping");
        views[i] = {ptr, 4ull*count[i]};
        for (uint32_t j=0;j<count[i];j++)
            ptr[j] = i==0 ? j*0xf13791ddU : i==1 ? (j*0x6717U)|0xff000000U : 0;
    }
    std::vector<uint32_t> expected(pixels);
    AGPixels reference[]{views[0], views[1], {expected.data(),4ull*pixels}, views[3]};
    check(ag_image_cpu_reference(separate.get(), nullptr, reference));
    auto exact = [&]() {
        AGEqView left{expected.data(),4ull*pixels,w,h,w,AG_EQ_RGBA8,AG_EQ_LINEAR,AG_EQ_PREMULTIPLIED,AG_EQ_CLAMP};
        AGEqView right = left;
        right.data = views[2].data;
        AGEqResult result{};
        return ag_equiv_compare(&left,&right,nullptr,&result)==AG_EQ_MATCH && result.pixels==pixels;
    };

    auto text = [](const std::string &s) -> AGKeyPart {
        return {reinterpret_cast<const uint8_t *>(s.data()),s.size()};
    };
    const std::string semantics = "u8-clamp-linear-gamma2-premul";
    AGKeyPart parts[] = {{code.data(),code.size()}, {config.data(),config.size()},
        text(device), text(caps), text(driver), text(semantics),
        {reinterpret_cast<const uint8_t *>(&d), sizeof d}};
    uint8_t key[32];
    check(ag_tune_key(parts,key));
    std::string path = std::string(argv[2]) + "/gfx-";
    for (uint8_t b : key) {
        const char digits[] = "0123456789abcdef";
        path += digits[b>>4]; path += digits[b&15];
    }
    path += ".agt";
    std::unique_ptr<AGTuner,decltype(&ag_tune_drop)> table(ag_tune_new(key),ag_tune_drop);
    if (!table) throw std::bad_alloc();
    std::vector<AGRecipe> options;
    auto add = [&](uint32_t backend, uint32_t fusion, uint32_t group, uint32_t method) {
        const bool split = fusion==AG_SEPARATE;
        const uint64_t scratch = split ? ag_image_bytes(separate.get()) : 0;
        uint64_t traffic = 4ull*d.width*d.height*(2*(split ? ag_image_steps(separate.get()) : 1)+1);
        AGRecipe r{uint32_t(options.size()+1),backend,fusion,group,method,1,1,
                   3u+split,1,1,9ull*pixels+scratch,traffic};
        check(ag_tune_add(table.get(),&r));
        options.push_back(r);
    };
    add(AG_CPU,AG_FUSED,0,AG_PATH_NORMAL);
    add(AG_CPU,AG_SEPARATE,0,AG_PATH_NORMAL);
    if (allowed & (1u << AG_METAL)) {
        add(AG_METAL,AG_SEPARATE,64,AG_PATH_NORMAL);
        add(AG_METAL,AG_FUSED,64,AG_PATH_NORMAL);
        for (uint32_t group : {32,64,128,256}) add(AG_METAL,AG_FUSED,group,AG_PATH_SPECIAL);
    }
#ifdef AG_WITH_METAL
    std::vector<Renderer> renderers;
    for (size_t i=0;i<options.size();i++) renderers.emplace_back(nullptr,ag_renderer_drop);
#endif
    auto execute = [&](const AGRecipe &r) -> uint64_t {
        AGImage *plan = r.fusion==AG_FUSED ? fused.get() : separate.get();
        auto start = Clock::now();
        if (r.backend==AG_CPU) {
            check(ag_image_cpu(plan,nullptr,views));
        } else {
#ifdef AG_WITH_METAL
            auto &renderer = renderers.at(r.id-1);
            if (!renderer) {
                AGRenderer *value = nullptr;
                const bool special = r.path==AG_PATH_SPECIAL;
                check(ag_renderer_new(AG_METAL,context.get(),code.data(),code.size(),
                    special ? AG_ADAPTIVE : AG_GENERIC,r.group,3,&value));
                renderer.reset(value);
                if (special) check(ag_renderer_warm(value,plan,nullptr));
            }
            ag_metal_frame *frame = nullptr;
            check(ag_metal_begin(context.get(), &frame));
            Metal<ag_metal_frame> fence(frame,ag_metal_release);
            check(ag_renderer_encode(renderer.get(),frame,plan,nullptr,gpu));
            check(ag_metal_submit(frame,nullptr,nullptr));
            check(ag_metal_wait(frame,nullptr));
#else
            throw std::runtime_error("unsupported recipe");
#endif
        }
        return std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now()-start).count();
    };
    AGRequest request{AG_GOAL_LATENCY,allowed,1,9,48u<<20,0};
    AGChoice choice{};
    Bytes previous = read_file(path,true);
    bool restored = !previous.empty() && !ag_tune_load(table.get(),previous.data(),previous.size())
                    && !ag_tune_choose(table.get(),&request,&choice);
    if (!restored) {
        // This is an explicit calibration step, outside the presentation loop.
        for (const auto &r : options) {
            std::memset(views[2].data,0,views[2].bytes);
            execute(r);
            if (!exact()) throw std::runtime_error("candidate differs from the checked reference");
        }
        for (unsigned trial=0;trial<15;++trial) for (size_t j=0;j<options.size();++j) {
            auto &r = options[(trial+j)%options.size()];
            uint64_t ns = execute(r);
            check(ag_tune_record(table.get(),r.id,ns,ns,0));
        }
        check(ag_tune_choose(table.get(),&request,&choice));
    }
    std::memset(views[2].data,0,views[2].bytes);
    execute(choice.recipe);
    if (!exact()) throw std::runtime_error("refusing to present an incorrect cached result");
    if (!restored) {
        Bytes blob(ag_tune_save(table.get(),nullptr,0));
        if (ag_tune_save(table.get(),blob.data(),blob.size())!=blob.size() || !publish(path,blob)) return 5;
    }
    std::cout << "{\"restored\":" << (restored?"true":"false")
              << ",\"verified\":" << pixels << ",\"eligible\":" << choice.eligible
              << ",\"device\":" << choice.recipe.backend << ",\"group\":" << choice.recipe.group
              << ",\"id\":" << choice.recipe.id << ",\"p95_ns\":" << choice.p95 << "}\n";
    return 0;
} catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
}
