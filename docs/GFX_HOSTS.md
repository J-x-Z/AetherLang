# 在 macOS 宿主中使用图形 SDK

以下示例使用已解包的 macOS 图形 SDK，包含 CPU、Metal 和 Vulkan。
把 `PKG` 设为含 `sdk.json` 的目录。可在源码仓库之外执行这些命令。
需要对应语言的编译器，以及可用的 Metal 设备来运行 GPU 示例。
Aether 编译器、Cargo 工程、glslc 和 Python 均无需部署到宿主。

~~~sh
PKG=$(cd "$PKG" && pwd)
out=$(mktemp -d)
inc="$PKG/include"
lib="$PKG/lib"
ex="$PKG/examples/graphics"
kernels="$PKG/kernels"
~~~

`include/aether_graphics.h` 是 C 和 C++ 的总头文件。
`include/module.modulemap` 把它导出为 Swift 模块 `AetherGraphics`。
原生 Vulkan 类型需要额外开发头文件，因此对应的 C 接口通过
`gfx_vulkan.h` 与 `gfx_replay.h` 单独提供。

## C 与 C++

C 示例静态链接帧调度器。它用合成时钟模拟两个窗口的事件、背压和完成顺序。
输出中的时间属于模型，不是实测的 GPU 延迟。

~~~sh
clang -O2 -std=c11 -I "$inc" "$ex/pool_pacing.c" \
  "$lib/libaether_graphics.a" -o "$out/pace"
"$out/pace"
~~~

C++17 示例动态链接运行时，复用同一图像计划对 5 × 3 像素的输入进行
2 倍最近邻缩放。它只更新指定矩形的 21 个像素，并检查矩形外、行填充和首尾哨兵
共 59 个字保持原样。随后提交一个空矩形，验证没有写入。

~~~sh
clang++ -O2 -std=c++17 -I "$inc" "$ex/host.cpp" \
  "$lib/libaether_graphics.dylib" -Xlinker -rpath -Xlinker "$lib" -o "$out/damage"
"$out/damage"
~~~

## 跨进程选择执行方案

`adaptive.cpp` 从 960×540 BGRA 输入生成 1920×1080 输出。先用 CPU 分段计算
参考帧，再让 Aether 图形库按每个方案 15 个样本的 P95 选择。程序只在
`ag_equiv_compare` 核对全部像素后保存配置。重复运行同一命令会复用档案。
损伤模式单独校准 240×135 像素区域。目录由当前用户独占，首轮校准安排在
呈现循环之外。去掉 `-DAG_WITH_METAL` 可只用 CPU。

~~~sh
mkdir -p "$out/cache"
clang++ -O2 -std=c++17 -DAG_WITH_METAL -I "$inc" "$ex/adaptive.cpp" \
  "$lib/libaether_graphics.dylib" -Xlinker -rpath -Xlinker "$lib" -o "$out/adaptive"
for mode in full damage full damage; do
  "$out/adaptive" "$PKG" "$out/cache" "$mode"
done
~~~

## Rust

`metal.rs` 使用同目录的 `ag_metal.rs`。传入预生成的 `example.metal`，
程序在后台特化管线，同时为同一个共享缓冲的两个视图准备输入与输出。
它逐字验证 73 个结果。载荷复制计数只覆盖适配器的显式读写，
每次调度仍需设置参数和错误元数据。

~~~sh
rustc --edition=2021 "$ex/metal.rs" -C "link-arg=$lib/libaether_graphics.a" \
  -l framework=Metal -l framework=Foundation -l framework=IOSurface -l objc \
  -o "$out/rust-host"
"$out/rust-host" "$kernels/example.metal"
otool -L "$out/rust-host"
~~~

静态库和动态库具有相同的基础名称。这里直接把 `.a` 的完整路径传给链接器。
若只按名称查找，本机 Apple 链接器可能选择 `.dylib`，导致启动时还需要运行路径。
静态示例的 `otool -L` 输出中应没有 `libaether_graphics.dylib`。

## Swift

Swift 示例导入总头模块并构建帧图。它分别运行单独计算和融合计算，
每种方案都验证运行时自建资源，以及宿主提供的 `MTLDevice`、`MTLCommandQueue`
与两个共享 `MTLBuffer`。每轮检查 67 × 35 个像素，同时验证外部输出对象身份、
融合时未使用的暂存区和非法缓冲的拒绝行为。

~~~sh
mkdir -p "$out/tmp"
(
  cd "$out"
  TMPDIR=./tmp swiftc -O -I "$inc" -module-cache-path ./tmp/swift \
    "$ex/host.swift" "$lib/libaether_graphics.dylib" \
    -Xlinker -rpath -Xlinker "$lib" -framework Metal -framework Foundation -o swift-host
  ./swift-host "$kernels/gfx_image.metal"
)
~~~

上述命令使用工作目录内的相对临时路径，以兼容在非 ASCII 绝对临时路径下
启动失败的 Swift 驱动。宿主向 C 传递借用的原生对象时，应保持其存活直到
导入调用返回，之后遵循 [Metal 的共享缓冲与完成规则](GFX_METAL.md)。

## Vulkan 和动态库定位

含 Vulkan 的 macOS SDK 把 `libMoltenVK.dylib` 与
`libaether_graphics.dylib` 放在同一个 `lib` 目录中，后者通过
`@loader_path/libMoltenVK.dylib` 使用前者。部署时请保留这两个文件及随附许可。
上面的动态链接示例把 SDK 的绝对库目录写入可执行程序的搜索路径。
移动 SDK 后需要重新链接，或改为适合应用布局的相对运行路径。

要调用 [命令回放](GFX_VULKAN.md)，编译时还需要包含 `vulkan/vulkan.h`
的目录。下例沿用 SDK 自带的运行库，只从外部读取 Vulkan 开发头文件。

~~~sh
vkh="${HOMEBREW_PREFIX:-/opt/homebrew}/include"
clang -O2 -std=c11 -I "$inc" -I "$vkh" "$ex/vulkan_replay.c" \
  "$lib/libaether_graphics.dylib" -Xlinker -rpath -Xlinker "$lib" -o "$out/vk-host"
"$out/vk-host" "$kernels/gfx_image.spv"
~~~

## 维护者复验

以下脚本位于源码仓库，可单独复制运行。输入是图形 SDK 和新的空工作目录。
它在子进程中构建和执行示例，排除继承的头文件与动态库搜索设置，
核对清单摘要、静态和动态导出符号、Swift 声明可见性及实际动态库加载路径。

~~~sh
python3 -B tests/graphics/hosts.py --sdk "$PKG" --work-dir "$out/hosts"
~~~

若 Vulkan 开发头文件位于其他目录，使用 `--vulkan-include` 指定。
没有这些头文件时，报告会明确标记额外 Vulkan C 例子跳过。
`hosts.json` 记录各宿主的结果、动态库来源、头文件覆盖以及清单中是否已包含
C++ 示例。完整双 GPU 后端包应包含 `host.cpp`，各库的
`other_declarations_without_symbols` 列表应为空。Vulkan 的两个独立头文件
不导入 Swift 总头模块。`commands.jsonl` 保存执行过的命令和退出状态。
