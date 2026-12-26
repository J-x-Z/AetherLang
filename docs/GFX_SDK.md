# Aether Graphics SDK 0.4 · ABI 1

在解压目录执行下面的命令。完整工具链用户可把第一行改为 `PKG=$(aether04 --graphics-sdk)`。临时目录可在运行前通过 `TMPDIR` 指定。

~~~sh
PKG=$(pwd -P)
OUT=$(mktemp -d "${TMPDIR:-/tmp}/aether-client.XXXXXXXX")
"$PKG/bin/aether-graphics" plan --src-width 960 --src-height 540 --width 1920 --height 1080 --ops 105 --json
clang++ -std=c++17 -O2 -I "$PKG/include" "$PKG/examples/graphics/host.cpp" \
  "$PKG/lib/libaether_graphics.a" -o "$OUT/host"
"$OUT/host"
~~~

`include/aether_graphics.h` 提供图、图像、资源池、调度和特化 ABI。`ag_graphics_abi()` 应等于 `AG_GRAPHICS_ABI`。`sdk.json` 列出架构、后端、头文件、示例、工具与各文件的 SHA-256。分发时请保留 LICENSE 和所用依赖的许可文件。使用受信任来源的整包，配套使用同一包中的运行库与着色器。

- `host.cpp` 在 CPU 上复用 2× 帧图、更新损伤区并验证空帧。`pool_pacing.c` 和 `pool.c` 用模拟时钟和完成事件演示调度与资源换代。
- `devicec` 是独立的设备程序编译器。下例从包内的 Aether 源生成 MSL，供 Metal 运行时编译。`metal-render` 生成顶点和片元入口。`vulkan` 输出计算 GLSL，部署时可直接使用随包的 SPIR-V，修改后再用 glslc 编译。`core` 生成 CPU 侧 Aether 源，编译自定义 CPU 核需要完整编译器。
- 命令行 `plan` 查看图像融合和临时存储，`inspect` 与 `replay` 分析 AGC1 命令和调度记录。实际 Vulkan 设备回放用 `vulkan_replay.c` 和 `gfx_replay.h`，编译这个示例需要 Vulkan 开发头文件。

~~~sh
"$PKG/bin/devicec" metal "$PKG/kernels/gfx_image.aeth" "$OUT/image.metal"
"$PKG/bin/devicec" metal-render "$PKG/kernels/gfx_image.aeth" "$OUT/present.metal"
~~~

## macOS Metal

仅适用于 `sdk.json` 中包含 `metal` 的构建。以下示例直接使用现有 SDK，无须安装 AetherLang 编译器或 Python。

~~~sh
swiftc -O -I "$PKG/include" "$PKG/examples/graphics/host.swift" \
  -L "$PKG/lib" -laether_graphics -Xlinker -rpath -Xlinker "$PKG/lib" \
  -framework Metal -framework Foundation -o "$OUT/swift-host"
"$OUT/swift-host" "$PKG/kernels/gfx_image.metal"
clang -O2 -fobjc-arc -fblocks -DAG_WITH_METAL -I "$PKG/include" "$PKG/examples/graphics/present.m" \
  -L "$PKG/lib" -laether_graphics -Xlinker -rpath -Xlinker "$PKG/lib" \
  -framework Metal -framework Foundation -framework IOSurface -o "$OUT/draw"
"$OUT/draw" "$PKG/kernels/gfx_present.metal"
clang++ -std=c++17 -O2 -DAG_WITH_METAL -I "$PKG/include" "$PKG/examples/graphics/adaptive.cpp" \
  -L "$PKG/lib" -laether_graphics -Xlinker -rpath -Xlinker "$PKG/lib" -o "$OUT/adaptive"
mkdir -p "$OUT/profiles"
"$OUT/adaptive" "$PKG" "$OUT/profiles" full
"$OUT/adaptive" "$PKG" "$OUT/profiles" full
~~~

`metal.rs` 与 `ag_metal.rs` 示范 Rust FFI。`rotation.c` 在有界在途队列上进行实际 Metal 轮换。打包 App 时将动态库和其同目录依赖放在一起，为应用配置对应 rpath。上面的 rpath 只用于临时客户端。手动链接双后端静态库并调用通用 renderer 时还需要链接随包的 MoltenVK。

## 同步约定

图资源偏移和池预算用字节。像素步幅与 `AGView`、`AGPresentView` 均用 32 位元素。`AGView` 需要已导入适配器的句柄，`AGPresentView` 则借用原生共享 MTLBuffer。渲染附件由宿主保有，在两个编码器之间调用，宿主负责提交、保留外部存储并检查成功完成。保持损伤区外像素时，目标必须预先具备有效内容。不要在未完成时复用外部资源。CPU 和 GPU 的完成通知均不能替代显示系统的实际呈现事件。
