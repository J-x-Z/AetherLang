# 图形计划与命令检查工具

`aether-graphics` 在主机上生成 [图形执行计划](GFX_GRAPH.md) 或展开 [AGC1 命令流](GFX_COMMANDS.md)。这三个子命令均不打开 GPU、不加载项目插件、不执行捕获中的原生程序。图形计划的调度数和字节数是编译器输出，设备时间须通过后端实测。

从源码构建时可使用下面的命令。C 后端同样支持，可把 `--backend llvm` 换成 `--backend c`。已安装工具时直接运行 `aether-graphics`。

```sh
aethc-native build tools/graphics/main.aeth --sysroot . --backend llvm -O2 -o /tmp/aether-graphics
/tmp/aether-graphics --version
/tmp/aether-graphics --help
/tmp/aether-graphics plan --src-width 960 --src-height 540 --width 1920 --height 1080 \
  --ops 73 --mode separate --budget 50000000 --json
```

## 图像计划

尺寸范围为 1 至 16384 像素。每个方向只设置一端时，另一端默认相同。两端均省略时默认为 1920 × 1080。输入按紧密排列的 32 位像素处理，覆盖整个输出区域。预算是单次计划的临时字节上限，0 表示不限。每个选项只允许出现一次。

`--ops` 接受十进制位掩码。默认值 0 表示复制。源和目标尺寸不同时自动加入缩放，指定仿射时保留仿射路径。相同尺寸下的恒等缩放会被移除。可组合的操作相加，互斥操作会报错。

| 位值 | 操作 | 位值 | 操作 |
| ---: | --- | ---: | --- |
| 1 | 读取 BGRA | 2 | 解码 YUV |
| 4 | 编码 YUV | 8 | Gamma² |
| 16 | RGB10 色调映射 | 32 | Alpha 预乘 |
| 64 | 底图混合 | 128 | 3×3 方框滤波 |
| 256 | 仿射，命令行采用单位矩阵 | 512 | 缩放 |
| 1024 | 写出 BGRA | 2048 | 不透明度，命令行默认 255 |
| 4096 | XRGB 或 XBGR，忽略高字节 | | |

小端 XRGB8888 用 4096 + 1，XBGR8888 用 4096。高字节先设为 255，再应用可选的图层不透明度。没有不透明度阶段时，编译器可移除预乘和底图读取。可动态调节不透明度的计划保留底图，哪怕编译时不透明度为 255。不能与 YUV 或 RGB10A2 输入同时使用。

`--mode separate` 保留分段，`fused` 允许合法分组，默认 `auto` 使用当前图像编译器的自动策略。无 `--json` 时显示可读帧图。JSON 中 `requestedOps` 是原始掩码，`ops` 是化简后掩码，`passes` 是保留的处理阶段数，`steps` 是执行组数。`dispatches` 列出每组像素数、输入及输出的 32 位字数和临时字节偏移，外部资源的偏移为 `null`。

上面的命令包含缩放、BGRA 读取、Gamma² 和底图混合。分段计划有 4 个阶段、4 个执行组。未复用的中间结果共 24,883,200 字节（`unfusedBytes`），地址复用后需 16,588,800 字节（`bytes`）。改成 `--mode fused` 后可生成 1 个执行组，临时区间为 0。上述数字都不含调用方提供的图像。

## 检查与重放

```sh
python3 -B tests/graphics/commands.py --compiler "$(command -v aethc-native)" --work-dir /tmp/commands-test
/tmp/aether-graphics inspect /tmp/commands-test/scene.agc --json
/tmp/aether-graphics replay /tmp/commands-test/scene.agc --json
```

`inspect` 保留原始命令顺序，`replay` 先优化命令模板。两者都校验长度与记录结构并展开捕获的动态参数。JSON 中每项的 `origin` 指向原输入位置，`reasons` 按输入位置记录[原因码](../runtime/graphics/gfx_commands.h)。`submits` 统计逻辑提交，`deviceExecution` 固定为 `false`。命令行选项错误返回 2，图像计划失败或捕获无效返回 1，诊断写入标准错误流。

## MCP 只读查询

完整 SDK 的 [MCP 服务](MCP.md) 自动发现包内工具。源码开发时由服务启动者指定可信的 `--graphics /absolute/path/to/aether-graphics`。使用 `--no-graphics` 可固定为原有四个源码查询工具。

```json
{
  "name": "graphics_plan",
  "arguments": {
    "srcWidth": 960, "srcHeight": 540, "width": 1920, "height": 1080,
    "ops": 73, "mode": "separate", "budget": 50000000
  }
}
```

此工具只接受上表对应的尺寸、操作掩码、策略和预算，返回与 `plan --json` 相同的结构。不会读取项目入口，不接收路径、着色器、命令流或可执行程序。查询受 5 秒和 64 KiB 标准输出限制。

开发设备内核时，`devicec core input.aeth generated.aeth` 可把其支持的独立 u32 映射降为可由 C 或 LLVM 后端编译的主机源码。它与图像计划查询分别运行。
