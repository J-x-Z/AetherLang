# 0.4.1 消费者调用链与离线复验

[当前日用包](CONSOLIDATION041.md#日用验收)来自 `3df66b8`。下面的旧工程复验保留原包号。已部署的静态程序需要重新链接，内嵌 Web 站点需成套替换。

本页按源码提交和清单区分开发包。基线为 0.3.3（`8fa8005`），冻结对照为 `38887b5`。早期候选 D9（`83fd9e4`，macOS arm64 SDK 清单 SHA-256 前缀 `58dfb22843c0`）报告 `0.4.0-dev`。2026-12-27 UTC，旧调用方在 D8（`af89242`，`0f29bf987a2f`）重放。D9 与 D8 的 2,123 个文件中只有独立调度程序和它的宿主计量源码变动。Web 50 文件的清单完全相同。**没有替换外部安装包、修改下游版本锁或接入线上服务。**

| 证据层级 | 输入与检查 | D8 与 0.3.3 的对照结果（macOS arm64） |
|---|---|---|
| 外部原生源码 | AetherGlass `src/field.aeth` 的 `field` 函数，1–6 比特，8 帧含相邻和重复输入。检查 211 个数值及 0、7 比特的两个错误返回 | 自举编译器 O2，LLVM 的文本输出逐字节一致，C 的最大绝对差为 4.44×10⁻¹⁶，C 对照的文本摘要不同。D8 内部 C 与 LLVM 的文本摘要相同。此项只执行纯计算函数，网页另验 |
| 原生示例 | v0.3.3 的 `examples/vqpu/grover.aeth`，3 比特、两次迭代，验证目标概率与输出 QISA | 两后端均得到 0.94531250、84 条指令、2272 字节，四份 QISA 逐字节相同 |
| WASM 旧调用方 | v0.3.3 的 `examples/web/mote.aeth` 与 `examples/web/mote/motion.mjs`。Node 26.10 执行 SDK 标量模块，5 步、3 次绑定，每步 128 次抽样 | 重新打包的 WASM 摘要不同，50 个输出数值及最终检查点一致。此项仅覆盖同步 Node 适配器。候选 Mote 的浏览器样例另验，未在浏览器执行 0.3.3 的整套页面 |
| 合成输入 | 8 比特环耦合和正号 QFT、4 比特相关量与有符号振幅、18 次双角旋转、36 行 Bell 概率表、4 种 JSON 请求 | FP64 最大绝对误差 1.11×10⁻¹⁵。单独的 FP32 Bell CPU 队列误差 1.21×10⁻⁸，2 次提交均完成，释放后占用与失败计数均为零 |

详见[LLVM 和 Node 结果](results/consolidation041/d8-consumer-llvm.json)、[C 结果](results/consolidation041/d8-consumer-c.json)与[包差异](results/consolidation041/d9-changes-D8.json)。八份重建后的原生可执行文件与各自 0.3.3 版本摘要均不同。表中的相同指输出、任务或检查点。未用这些兼容性测试推断下游速度。

## 平台与换包边界

- **AetherGlass 网页**。D8 另用 [web.py](../tests/consolidation041/web.py) 在隔离目录重建旧客户端。Node 按原始 0.3.2、0.3.3、冻结对照、D8、原始包的顺序切换。每版 18 帧、1–6 比特，帧摘要一致，结束时活动分配为零。Chromium 160 通过原页面开场、动态与静止检查。这里验证原页面调用，不涵盖原生桌面、线上嵌入站点或实屏帧率。
- **独立 Web Lab**。D8 在 M4 的 Chromium 中覆盖 scalar、SIMD、线程与 WebGPU，和 Glass 的标量 WASM、WebGL 绘制分开计。原页面升级及回滚的[观测记录](results/consolidation041/d8-web-checks.json)包括模块体积和帧摘要。WAMR 在 macOS arm64、Rosetta x86_64 和 Fold6 Android 17 的标量 CPU 路径各通过 11/11 字节对照，预算拒绝状态为 402。手机浏览器与 GPU、原生 x86_64 主机未由这些记录验证。

下表频率来自源码循环、定时器、缓存或输入规格。未采集用户使用频率、功耗或线上请求。

## 在候选 SDK 复验

从 AetherLang 仓库根目录运行 [consumers.py](../tests/consolidation041/consumers.py)。需要 Python 3、主机 Clang 和解包的原生 SDK，`--wasm` 另需 Node、Web Clang 和 wasm-ld。可沿用 SDK 的 `AETHER_WEB_CC` 与 `AETHER_WEB_LD` 配置。每次运行在工作目录下新建隔离目录，结果写入打印位置的 `results.json`。以下变量分别指向 0.3.3 SDK、待验 SDK、工作目录和有权测试的单个 AetherGlass 源文件。

```sh
python3 -B tests/consolidation041/consumers.py \
  --baseline "$SDK_033" --kit "$SDK_CANDIDATE" --work-dir "$WORK" \
  --glass-field "$GLASS_FIELD" --wasm

python3 -B tests/consolidation041/consumers.py \
  --baseline "$SDK_033" --kit "$SDK_CANDIDATE" --work-dir "$WORK" \
  --glass-field "$GLASS_FIELD" --backend c
```

- 缺少获准的外部文件时，省略 `--glass-field`。程序不会自行寻找、下载或执行外部项目。只接受 [replay.json](../tests/consolidation041/replay.json) 固定摘要的单个常规文件，复制到临时目录后用独立调用方编译。保留源码和输出摘要，不保存外部源码或逐帧输出。
- 只需检查一个 SDK 时可省略 `--baseline`。此时使用本仓库中与 v0.3.3 摘要相符的示例。跨 SDK 误差没有测量时为 `null`。不指定 `--wasm` 时不运行 Web 测试。原生 `--backend` 只控制原生编译。
- 使用 `--baseline` 时，两端从同一个旧 SDK 读取固定示例，各自用本包编译器、标准库和运行时重新构建。在已有兼容范围内，FP64 绝对误差上限为 10⁻¹²，FP32 队列上限为 10⁻⁶。单独核对 QISA、Mote 检查点、错误返回和资源计数。脚本不承担发布包来源验证。

## 外部量子入口

入口行号对应只读盘点时的版本。AetherLang 自身以 `f85e930` 为参照。V 表示 Aether Veil 0.6.0，M 表示新版 Plyra Mobile 源码，P 表示 Plyra Linux 工具，C 表示 Cocoa-Way 机器分支。表中每个版本指明来自构建说明、源码约束或产物清单，已安装的有效版本仍需在对应宿主确认。

| 消费者或独立入口 | 实际版本与接入方式 | 热点算子及调用频率 | 状态表示与设备 | 输出及精度要求 | 获得更新的方式 | 验收状态 |
|---|---|---|---|---|---|---|
| Aether Veil 动态场 | V 的 `build.sh:3,16–18` 标 0.3.2，`mac/desktop.m:234–280` → `mac/render.h:28` → `field/loom.aeth:16–126` | 13 个空间场景调 `loom_field`，另一个调 `loom_seal`。每个新时间点 64 次 apply、36 次 apply_if、24 次 expect，seal 另加 2 次。Mac 目标 15/24/30/60 Hz，低功耗或热限制取 15，多屏共享 | CPU 栈上 8 比特、256 个双精度复数。环耦合后先观测再 QFT | XYZ、相干、8 点经典 DFT 及 32 个概率桶，共 80 个 f32，归一化误差 ≤10⁻⁹ | 重编 Mac 的 `field/native.aeth` 和其他平台的 `field/portable.aeth`，重新链接宿主 | 合成 `controlled_phase_8` 验证中途 XYZ 和概率桶。画面与其它输出待验 |
| Plyra Mobile 新版 22 场景 | M 的 `third_party/aether-veil/README.md:3–10` 固定 V，`tools/mobile/preview.py:45–106` 的量子选项接受标准 0.3.2/0.3.3。`veil.gd:48–81` → `plyra/av_field.c:13–34` | 每帧 20 或 4 个 band。同线程连续同场景、同相位缓存一次，前 14 场景每个新相位只算 1 次 8 比特态。粒子画布间隔至少 1/30 秒，经典场景按 0.125 秒插值 | CPU FP64，GDExtension 打包 `libaether_veil`，着色器读结果 | 每 band 四个 f32，经典场景四组，时钟另计 | 适配版本检查，重建库、描述文件及绑定摘要的 PCK | 与 V 的 loom 和 C 接口分别同字节。共用合成回放，安装包开关待验 |
| Plyra Mobile 原可调壁纸 | `tools/mobile/assemble_touch_desktop.py:281–339` 锁 0.3.0，M 还接受 0.3.2/3。`veil_field.gd:90–122` → `godot_bridge.c:42,54` → `native/field/veil.aeth:22–136` | n 为 4–14，活跃组数 ⌈n/4⌉。每组首次或跳步算两端点，相邻一步算一个，同步重绘零个。每端点共 ⌈n/2⌉ 个局部态，m 线有 4m−1 门及 1 或 2 个 Z | CPU 2–4 比特局部 FP64 栈态，直接读相关幅值。14 比特完整态用于参考 | 每组四个有符号 f32，非活跃位置置零 | 重编 `libplyra_veil`，核编译器和标准库摘要，更新描述与启动参数 | 合成 `local_path_4` 检查 Z 和相关量。`local_cache` 只计算预期调用次数，未进入 Godot |
| Aether Veil 经典场景与报时 | V 的 `field/sampler.aeth:8–58`、`veil.aeth:82–135`、`chime.aeth:8–22` | 原生 `desktop_field` 保留双端点缓存。M 的 C 接口每新相位重置 cursor，另有外层帧缓存。每小时秒数在 (0,16) 或 (1800,1810) 时才执行单线 RY、Z | CPU 2–4 比特局部态或单线 | 缓存 32 个 f32，输出 16 个，时钟信号分正负 | 重编 field 对象并复验调用方缓存 | 局部计算合成复验，报时和真实缓存未验 |
| AetherGlass 网页及嵌入页 | `build/web/manifest.json` 标 0.3.2、ABI 1、application。`ui/app.mjs:254,286–333,357` → `src/main.aeth:47` → `src/field.aeth:36–85` | 每成功帧创建、释放一次状态。默认 6 比特 30 门、18 个 Z/X/Y，逐线交错读取。按可见性、动画和脏帧调度 | WASM scalar、CPU FP64，WebGL 负责绘图 | 归一化误差 ≤10⁻⁸，含 12 个投影和 XYZ | 同源码重建 Web 目录、单文件 HTML 和嵌入包，保留标量对照 | 原始内嵌模块 50,982 字节，D8 重打包为 51,419 字节。ABI 1 帧回放和 Chromium 原页检查通过 |
| AetherGlass 原生与衍生桌面 | `desktop/macos/build.sh:18`、`desktop/linux/build.sh:9` 生成 C。`src/opening.aeth:78` → `src/pixels.aeth:130`，V 的 `glass/bridge.aeth:10–20` 复用 field | 每次实际光栅或波形请求一次，V 固定 6 比特 | 原生 CPU FP64 | 检查态范数、逐线 Z/X/Y 和 12 项 wave | 重新生成 C 或原生对象再链接。网页需要独立换包 | D8 已验原始 `field.aeth` 的 C/LLVM 入口。衍生桌面与光栅未验 |
| Cocoa-Way 面板及开场 | C 的 `src/container_mode/glass/NOTICE:4` 标 0.3.2，`build.rs:6–21` 直接编译旧 `backdrop.c`。`glass.rs:30–67,92–121,206` → `cw_glass_frame` | 启用且可见时，18 Hz 定时触发重绘，静态用 OnceLock，开场使用独立 60 Hz 时钟 | 已生成的 C 包含 6 比特 FP64 代码 | 面板三条线共 582 个 f32，启动光栅单验 | 需从 `backdrop.aeth` 重生 C、重链 Rust/ObjC。单独 cargo 重建仍复用旧 C | 两棵 Cocoa-Way 源码树与 V、Glass 的 field 源文件同字节。尚未重建宿主 |
| Aether-Shell 可选设备工作进程 | `toolchain.lock.json` 三平台锁 0.1.0。`src/math_workspace.aeth:155–189` 检查配置，`math_device_worker.aeth:75–86,235–255,287,353` 调 `quantum_compute` | 每请求 1–16 比特，至多 128 门、每页 ≤256 个幅值，32 个句柄、32 MiB。范围内每门一批 GEMM | 主机每幅值两个 f32。CPU 或另配 Metal/Vulkan provider | 2 比特 Bell 误差 <10⁻⁶。原测试还提交一次经典 GEMM 并检查取消 | 更新锁与摘要，通过 `tools/build_math_device.py:26–78` 更新 worker、加载器和 provider，主程序打包另验 | `bell_queue_2` 实跑 CPU 队列的两门部分。未测宿主、设备、分页或取消，未核实默认随壳安装 |
| FileVeil 可选模块 | Cargo `aether` 特性经 `crates/fileveil-engine/build.rs:11–61` 编 LLVM O2 静态对象。`src/software/aether_sdk.rs:4–5` 接受 0.3.3 标准和自举，或 0.3.2 标准。CI 选 0.3.3 | `software/aether_package.rs:553–588` → `aether.rs:205–233,261–279` → `aether/watermark.aeth:96–132`。每 16 个合格位置对一次，至多 16 次。4 H、幅值符号、4 H | CPU 4 比特 FP64，Rust FFI。`fv_aether_pairs` 只加载并扫描 QISA | 16 个有符号实部，相对整数对照的绝对误差 ≤10⁻¹⁰ | 先适配版本检查，再重编静态对象、CLI 和 GUI。外部编译器与 LLVM 布局单验 | `signed_amplitude_4` 为合成算子。D9 另用离线 CLI 和临时身份测公开示例，24 个签发样本检出，24 个对照未检出，提供方状态均为 `partially_verified`。未替换 Cargo 静态对象，未验实际同步或外部信任。常规 Cargo 和 Android 跳过此功能 |
| Plyra Bell 概率表 | P 的 `integrations/aetherlang/bell_table.aeth:18–64` 及说明标 0.2.0 自举，`world_console.gd:43` → `bell_circuit.gd:10` 读取生成表 | 离线计算 4 种态 × 3 × 3 个轴，36 次 simulate，每次读 4 个概率 | 2 比特 CPU FP64 → 整数表 | 索引顺序 0、2、1、3，每行权重和 4 | 重建生成器和表，对比旧表 | 合成 `bell_axes_2`。盘点时生成器未纳入该树 HEAD，未验证发布包 |
| Plyra 离线参数扫描 | P 的 `tools/logic/runway/bake.aeth:10–45` 及 `tools/logic/bake_runway.py:28–48,124–137`，开发说明 0.2.1，脚本取 PATH 编译器 | 2 比特各 H、RZ、H，改第 1、4 号门，18 对同角度参数，另可选设备对照 | 默认 CPU FP64，CUDA-Q 要看实际设备标识。游戏执行生成的 AETH1 指令 | P(11) 与 sin⁴(θ/2) 误差 ≤10⁻¹⁰，16 级量化一致 | 更新生成工具，复核字节码和文本 IR 转换 | 合成 `dual_rotation_2`。该生成器也未纳入盘点树 HEAD，未测游戏或 CUDA-Q |

## 其它固定依赖和独立入口

| 消费者 | 证据与更新动作 | 覆盖边界 |
|---|---|---|
| AetherSocial | `config/toolchain.lock:1–5` 标 0.3.1。`scripts/build:44–46` 从 PATH 选编译器，O1 生成 `core.o` 后与原生对象和系统库链接。`src/main.aeth:15–29` 每个 UI 请求执行严格 JSON 检查、分派和序列化，MCP 另见 `src/mcp.aeth:162–173`。更新前核对实际编译器，重建并重链 | `json_controls` 只检查标准库空输入、重复键、UTF-8 和语法错误。未连接服务，外部 C 解析和存储路径未验。未发现此处调用量子入口 |
| Plyra 终端和工具 | P 的 `platform/linux-compositor/packaging_helpers.py:302–304,347–369` 固定预编译 Aether-Shell 0.1.0 包，仅取主程序、配置、许可证和清单。旧 macOS 预览亦有 0.1.0 回执。需替换包及摘要，再逐平台核验 | `crates/session-manager/src/aether_events.rs` 处理会话事件。未确认包含量子 worker。其它已检查普通与 Steam 目录没有可独立确认的量子热点 |
| Cocoa-Way 借用 Metal、输入 | C 的 `native/aether-pins.json` 中 Graphics 默认 `9b1ec0e`、Systems 默认 `a374320`，ABI 1。`native/graphics/AetherFrame.swift:76–126` 每帧 warm/encode 并轮询 ticket，`native/hvf/AetherInput.c:11–42` 每批检查 `aq_write_u64` 能力。独立核验清单、重链并保留回退 | `scripts/aether-graphics.py:90–93` 显式启用。借用 Metal 和输入队列与面板模拟各自独立。本脚本未测试实际设备或 VM |
| Cocoa-Way 联调夹具 | Surface 固定 `63296d6`，Wayland motion 用 `37895bd`，比较 `68ab244`。`tests/surface/sdk/receiver.c` 与 `delta.c` 检查 ASC、ADelta 和 ACK，`tests/aether/wayland.c` 编码 motion，`tests/aether/composite/compare.c` 执行 `acb_run` | 升级后分别验证 256² 全图和 16 行、1/8/32/64 事件、4096/62500 像素的字节、代次及回退。这里保留独立复测入口，未作为本次量子结果 |

## 运行时边界

- `stdlib/quantum.aeth` 中的 `quantum_apply`、`quantum_apply_if` 和 `quantum_simulate` 都可进入 `q_apply_mask`，`quantum_expect` 另扫状态，轴 0/1/2 依次为 Z/X/Y。直接读写幅值和中途观测的程序需重编。只改任务计划或调度器不能覆盖逐门调用。
- `examples/web/mote.aeth` 绑定 3 比特、6 门，`motion.mjs` 以 12 Hz 逻辑步进，drive 改变时重绑，读 Z 并映射 6 项姿态。离线回放使用真实 `core.mjs`、`decodeKernel`、`createMotion`、`scalar.wasm` 和连续检查点，不含浏览器线程调度。Web Lab 另经 `web_quantum.aeth` 分派稠密、混态、路由或抽样。FP32 纯态可经 `web_state.aeth` 下发计划，`runtime/web/worker.mjs` 与 `gpu.mjs` 负责 WebGPU，各设备的选择与回退以对应 Lab 回执为准。
- `examples/vqpu/grover.aeth` 的原生 QISA 路径与 `bell_service.aeth` 的等待、测量和重置不同。服务还涉及 `tools/quantum/vqrun.aeth` 的 64 步推进、`vqsample.aeth` 的设备选择，以及 `stdlib/vq_device.aeth` 的提交、恢复和取消。离线 Grover 未覆盖服务。
- `tools/quantum/qplugins.aeth` 本机入口执行 `qp_state`、`qp_density` 或 `qp_counts`，外部模拟器另经 `aether-qplugins-sdk` 和 `runtime/quantum/worker.py`，CUDA-Q 另走桥接。`stdlib/quantum_compute.aeth` 的 GEMM 路径则依赖独立 provider。CPU 队列通过不代表 Metal、Vulkan 或外部插件实测通过。
- `examples/web/hybrid.aeth` 包含经典与混合推理的精确及抽样读数。`examples/learning/protocol.json` 使用 16 个样本的小批次和 32 轮训练，另有 `examples/learning/batch.aeth` 的 128×2 工作负载。模型、AD 和设备层的升级应分别验收，未纳入本脚本。

复跑时先看 `runs` 下的实际 SDK 标识，再比较 `grover`、`glass` 和 `mote`。未选择的项目没有对应记录。`synthetic` 记录独立数学对照和标准库结果，`cache_model_only` 单列端点调用数预测。没有外部源码时请明确保留相应的未验状态，不能用其它程序的同名算子替代验收。
