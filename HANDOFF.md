# AetherLang 工程交接

外置源码位于 `/Volumes/WINDOWS/work/AetherLang`，历史升级分支 `work/aetherlang-upgrade`。起点为 `aceff15`，已发布 0.2.0 首批四个宿主包的源码为 `faec8d37de854e2de32fe0fb87e5e210813ea360`。当前分支提交用 `git rev-parse HEAD` 查询。[主线任务](MAINLINE_TASKS.md) · [升级报告与实测指标](docs/UPGRADE.md)

本机日常终端可直接运行 `aethc`、`aethc-native`、`jxz` 和 `jxz-native`。工具链安装在外置卷 `/Volumes/WINDOWS/work/aetherlang-toolchain`。

## 0.4.1 日用 · 2026-12-27 UTC

产品源码 `4354385`，首次日用测量 `3df66b8`，Windows 种子 CI `1044cee`，原始记录与复核入口 `f25fa0c`。当前文档提交以 `git rev-parse HEAD` 为准。Mac mini M4、CachyOS x86_64 和 Windows x64 已切换 0.4.1，普通登录环境下的编译、运行、设备采样与 MCP 入口通过。旧安装目录保留。尚未签发正式发行包。

- macOS 和 Linux 的日用入口为 `aether04 --toolchain` 和 `aether04 --bin`。快速复核用 `python3 -B tests/consolidation041/daily_receipts.py`，实际构建与回滚见[日用命令](docs/CONSOLIDATION041.md#复验日用包)。
- [日用记录](docs/results/consolidation041/daily-update.json)固定包指纹。完整工作目录从下文 `$BASE/daily-linux-1227` 继续。最新包在 `checked`，本地日志在 `logs`，Linux 回执在 `linux`。Linux 工作目录为 `$HOME/.local/state/aether-041-20261227-1123`。各机工作目录中 `checked/apply-macos.sh` 或 `checked/apply-linux.sh` 只接受已核对的本机前缀和包，`rollback` 回上一份日用包，`restore-stable` 切回原稳定工具链前缀。若要同时撤回新增的终端入口，用下方逐步回滚。
- 逐步回滚时在对应主机的验收工作目录内操作。Mac 用 `sh checked/apply-macos.sh rollback`。Linux 用 `sh checked/apply-linux.sh rollback`，再用 `sh promoted/apply-linux.sh rollback`。此时均回到 `3df66b8`。如需回到 0.3 系列，再运行 `sh final/switch.sh rollback`，它只撤回本次添加且仍指向该前缀的链接。
- Windows 清单 `31a8a6c48e7c` 对应 0.4.1。`Test-Native.ps1`、双卡和 11 个入口的切换通过。从普通终端运行 `aethc --version` 和 `jxz --version`。本机回退用 `python -IB D:\AetherLang\switch-0.4.1-31a8a6c48e7c\select.py rollback`，改为 `activate` 可恢复 0.4.1。旧包保持原样。原始记录在 `$BASE/daily-linux-1227/windows-daily`。复验双卡请用仓库中的[新版测试入口](docs/CONSOLIDATION041.md#windows-041-日用复验)。
- 下一项为 MacBook Air 单独校准，已按用户要求延后。

### 历史开发包与长测

`work/aetherlang-04` 从 `f85e930` 开始。macOS D9 打包源码 `83fd9e4`，Windows x64 打包源码 `17acd15`。`5425d1d` 固定 M4 结果，`d93229f` 补充[Windows 实测与命令](docs/CONSOLIDATION041.md#windows-x64-实测)、[安全与平台矩阵](docs/SECURITY041.md)和[离线复核](docs/results/consolidation041/README.md#windows-实机数据)。[消费者清单](docs/CONSUMERS041.md)保留原有观察版本。最新交接提交用 `git rev-parse HEAD` 查询。

- M4 上两条自举链和旧程序回放通过。多数模拟收益来自共享库，需要重新编译链接或替换整套 Web 包。没有对外部应用作改动。校准未选中 Direct ISA，不强制 GPU。
- 两项一小时长测已结束。冻结、候选、受保护三组回环服务各归还 62,508 个任务。Metal 80 个会话重开 79 次，完成 603,440 条轨迹和 12,880 条分组任务，任务释放后计量残留 0 B。设备丢失采用注入。
- 本地原始记录从 `$BASE/PROGRESS.md`、`$BASE/integrated/logs` 及数据目录的 `samples.csv` 继续查。安装源包在 `$R/dist/aether-0.4.0-dev-macos-arm64`。`$R/web-D/SHA256SUMS` 的 SHA-256 为 `94be45acc825b23a7937dc4013dbd4f1f5163e2ad2a6f739c494cc82866ffb67`。
- Windows 实机 `$KIT\aethc.exe` 与同目录 `jxz.exe` 已验。`manifest.json` 的 SHA-256 为 `f8057d691a389113d630c283d53ff3d23de9921ecb3a04111c2243204afa1cda`。657 文件可复现，原生自举、Win64 ABI、工具、DPAPI 与 OpenSSL、两块 GPU 的 22q 全态和 24q 解析压力档通过。26q 和 28q 超出 512 MiB 试验上限未分配。独立包未更改旧版本入口。原始记录在外置 Windows 验收目录的 `raw`，本地包副本在同级 `sdk-17acd15-a`。
- 仅需摘要的任务保留原路径。核显可按预算试用 `AETHER_VK_HEAP=shared`，独显可显式请求 `DEVICE_STAGE_LARGE`。两者有额外内存成本。Windows 首次 Vulkan 枚举约 14 s，批处理优先复用会话。[原生 Linux 对照已完成](docs/CONSOLIDATION041.md#日用验收)。移动浏览器另验。正式分发前处理上游 compiler-rt 路径标记、复核包内容并以可信身份签署。

快速 CPU 复验在新 shell 中运行。只在这次命令内使用候选。硬件、长测、单项复验和重建入口见[完整步骤](docs/CONSOLIDATION041.md#使用与复验)。

~~~sh
(
  set -e
  cd /Volumes/WINDOWS/work/AetherLang
  W=/Volumes/WINDOWS/work/aetherlang-upgrade-work
  BASE="$W/consolidation-041-20261227"
  R="$BASE/integrated"
  KIT="$R/候选 Ω/bin"
  OLD="$W/engineering-04-20261226/work/graphics-04/daily-review7e/aether-0.4.0-dev-macos-arm64"
  test "$(shasum -a 256 "$KIT/manifest.json" | awk '{print $1}')" = 58dfb22843c0ef387642dfc0239c9864b039dfc460c2b11b0f691bfc18f8b83e
  OUT=$(mktemp -d "$W/verify041.XXXXXXXX")
  unset AETHER_LLVM_PREFIX AETHER_LLVM_VERSION AETHER_LLVM_CPU AETHER_DEBUG_CC AETHER_DEBUG_LD
  export CLANG_MODULE_CACHE_PATH="$OUT/modules" SWIFT_MODULE_CACHE_PATH="$OUT/swiftmodules"
  CC="$KIT/aether-cc" PYTHON=/usr/local/bin/python3 sh tests/consolidation041/run.sh quick "$KIT" "$OUT" "$OLD"
)
~~~

## 0.4 语言审查收尾 · 2026-12-26 UTC

分支 `work/aetherlang-04`。`38887b523708d3d50dce7d9ecba237b8429d3079` 是已验收的 macOS arm64 开发包源码，`cf6e2b1` 记录了[语言决策与复验](docs/LANGUAGE_REVIEW04.md)及[最终候选数据](docs/results/language04/candidate.json)。之后只更新交接与主线清单。实际 HEAD 用 `git rev-parse HEAD`。本阶段没有待提交的实现或运行中的测试。保留 `0.3.3` 日用安装及旧 SDK。没有推送或发布。

~~~sh
cd /Volumes/WINDOWS/work/AetherLang
D=/Volumes/WINDOWS/work/aetherlang-upgrade-work/engineering-04-20261226
G="$D/work/graphics-04"
L="$G/llvm-modern"
unset AETHC SEED JXZ AETHER_BACKEND AETHER_PATH AETHER_LLVM_PREFIX AETHER_LLVM_VERSION
RAW="$G/daily-review7e/aether-0.4.0-dev-macos-arm64"
QA="$G/qa-review7e"
BIN="$L/isolated-review7e Ω/bin"
AETHER_WORK="$QA"
shasum -a 256 "$BIN/manifest.json"
"$BIN/aether04" --toolchain
python3 -B tests/language_corpus.py --verify docs/results/language04/corpus.json
~~~

- 清单 `be00cad5045d3db712b1d9e7943d02f8d0a861e9d2bf130e7a7a8207cc1b248e`。匹配的 LLVM、Clang 与 LLD 23.1.8。独立包直接走 `"$BIN/aether04"`。快速复验见[工程验收](docs/ENGINEERING04.md)的 `language --quick`，结果写入新目录。重建时在子 Shell 中依次运行 `. "$G/env.sh"` 和 `. "$L/env.sh"`，令 `LLVM_ROOT=$P`、`LLD_ROOT=$LD23`，按同文 `scripts/package.py` 完整 macOS 命令打包。不要用构建环境覆盖独立包验收环境。
- `$G/qa-review7c/{full-27yhjnah,full-f16iw1vx}` 合计 31 + 15 组，保留暂停记录。`46812f5` 和 `849189a` 修复 C 路径转义及剖析，`0d5dbc4` 修复 SDK 编译器路径，`38887b5` 补齐独立分析器。`$G/qa-review7d` 记录独立 C、QEMU ARM64、Graphics、Surface、Composite 以及工具缺失的原始失败。其常规编译器和后三份 SDK 均与最终版同摘要。
- `$QA` 含最终包的 `pin.json`、`smoke`、`daily`、`systems`、`lto`、`async`、`toolchains`、`verify04.cZQjmu`、`corpus`、`self-check-03i_tadn` 和 `aether-lang.qbkEcY`。两条自举链各 144 项，41 步随包、14 组 Systems、11 组 LTO 与回退、8 组语言快速检查成功。`$G/review-07` 和 `$G/status.md` 保留基线与轨迹。Cocoa-Way 已收到独立包和四份 ABI 1 的清单摘要。
- 建议冻结现有双入口语法。下一项可从 `docs/results/language04/attributes.json` 的 7 个 Script 缺名和 1 个重复参数入手，对齐诊断分类，保留初始化检查和 UTF-8 区间。另有 1 个裸函数诊断范围差异。`shared Vec` 旧示例仍不支持。现有包没有原生 Windows、CachyOS、ARM64 Linux 或手机的换装验收。等下一轮指令。

## 0.4 LLVM 与后端验证路径 · 历史记录

- `a469dbf` 的 LLVM 21.1.8、22.1.8 和 23.1.8 都通过了位码、尺寸策略、目标文件、调试、JXZ 及数值测试。23.1.8 位于 `$L/toolchains`，原 23.1.2 仍在。Rust 种子 268 项通过。自举 `8444f08` 在 C 和 LLVM 各连续两代生成的 C、IR 一致，记录在 `$L/selfhost-8444f08/{c,llvm}/regular-bootstrap.json`。
- `$L/isa/arm-one` 是 M4、ARM64 Linux TCG 的 Direct ISA 和显式向量 IR 对照。`$L/isa/x86` 区分 Rosetta 和 x86 Linux TCG。`$L/plan/verified`、`$L/device/verified`、`$L/egraph/first` 与 `$L/codegen` 保留独立穷举、设备、等式及多后端执行数据。
- `$D/surface-macos-arm64-68ab244`、`$D/systems-macos-arm64-c761965` 独立校验及对方联测完成。`$L/surface-cross/results.json` 区分 TCG 执行与 PE 交叉链接。
- `6418a8f` 复合调优与链接，`9598130` 独立 SDK，`71bdd1b` 只读 MCP。`$L/composite-sdk/llvm-kit4` 为联调固定包。`competition-both4` 记录 31 轮 M4 实测，`$L/profiles/composite-qgbyhioe` 覆盖客户端、规划、缓存和只读查询。
- `9d7c208` 独立合包与安装完成。包在 `$G/daily-llvm23b/aether-0.4.0-dev-macos-arm64`，清单 `3a6f8d1bb195aa6b6a79f6e7ac32844b7755b2b157eefd0dbe2db16e47d1abdc`。使用 `"$L/isolated-llvm23b Ω/bin/aether04" --toolchain` 查询两套编译器和私有 LLVM。双种子各 144 项，包外工作区 26 条命令、Metal/Vulkan 与安装后插桩通过。Windows ARM64 此次只生成目标文件。
- `504bd8f` 字节重排，独立匹配 SDK 在 `$L/rgb/sdk-permute`，三个 LLVM 版本各 17100 次非空调用通过。M4 联合复测 AC1 在 62500 像素的批量 CPU 转换上与同轮 C/NEON 持平。复合回归在 `$G/qa-llvm23b/composite-tbu4hiau`。

## 0.4 Surface 与传输 · 2026-12-26

分支 `work/aetherlang-04`，接续 `dd6bc88`。独立 SDK `005a091`，安装与工具选择 `54ead91`，三条 VirtIO 通道 `17e9442`，Windows 交叉链接 `0ebd0c5`，只读 MCP `319c50e`，XML 绑定名校验 `0592fb8`。外置目录沿用下节的 D。执行 `. "$D/work/graphics-04/env.sh"` 后用 `python3 -B scripts/build_surface.py --compiler "$AETHC" --out "$NEW"` 构建独立包，`python3 -B tests/surface/check.py --sdk "$NEW" --compiler "$AETHC" --work-dir "$OTHER" --quick` 复验。两个目录均须为新路径。见[接入说明](docs/COCOA_WAY_SURFACE.md)。

验证数据在 `$G/surface`，含 `wl/names2`、`third/combined-codecs`、`lanes/accept`、`wayland-rs/sdk-check`、`windows`。固定消息和有序批处理 `9823227` 实测在 `wl/words1`。Linux ARM64 和 x86_64 两种后端的 SDK 在 `ports` 下，QEMU TCG 中以 libwayland 互验，两个角色各 64 帧。Cocoa-Way 早期四库包固定在 `$D/surface-macos-arm64-e1c54d6`，勿覆盖。0.3.3 保持原路径，0.4 未正式发布。

## 0.4 图形与系统增量 · 2026-12-26

可直接接入的 macOS arm64 Systems SDK 固定在 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/engineering-04-20261226/systems-macos-arm64-acce1c0`。Systems / AQ ABI 1，sdk.json SHA-256 `61c96ef84d2fb4f631647e9c6e2b01c7aaa2a8bab8fec93174e2c216a830c077`。用 `python3 -B "$S/verify.py" --native --sha256 "$SHA"` 核对。只需输入队列可仅链接 `lib/libaether_queue.a`。保持 `AQ_CAP_WRITE_U64` 和原先的前缀及中断语义。已由 19 份头文件生成真实链接客户程序，178 个外部入口全部可解析。旧版 a374320 仅供输入队列原对照，缺少 ag_pace_* 及部分独立示例模块，请新集成使用 acce1c0。

首选 macOS arm64 Graphics SDK `/Volumes/WINDOWS/work/aetherlang-upgrade-work/engineering-04-20261226/graphics-macos-arm64-9b1ec0e`，AG_PRESENT_ABI 1，sdk.json SHA-256 `f705e5b20bacbfb9f0949f934fc925144fedf2615417afcb3a06239d55ca487e`。保留 0ab8dfe 的逐像素加速，解除了 CAMetalDrawable 报告 managed 时的 AG_UNAVAILABLE。源码树 `tests/graphics/drawable.m` 在 M4、Metal 验证层上检查 6,220,800 像素，storage=1 usage=23。宿主仅把 managed 用作 GPU 颜色附件。输入仍要求 shared。

`work/aetherlang-04` 以 `6086afc` 续做。图形执行和打包源码 `8bd3d59`，测量与指南 `25a809c`。外置目录 `D=/Volumes/WINDOWS/work/aetherlang-upgrade-work/engineering-04-20261226`。Cocoa-Way 可只读使用 `$D/graphics-macos-arm64-8bd3d59`，其 sdk.json SHA-256 为 `204ec6b9df1abb3ae3bd6a20c9055ed68bc2a2f4f2b2dbd6b5c550084c30ca1b`。见[图形实测](docs/GFX.md)与[接入指南](docs/COCOA_WAY_3.md)。本机 `. "$D/work/graphics-04/env.sh"` 后执行 `python3 -B tests/graphics/results.py` 复核原始数据。`scripts/engineering04.py graphics --compiler "$AETHC" --jxz "$JXZ" --hardware both --rotation --out "$G/test"` 的完整记录位于 `$G/test/graphics-s2jrbm0c`。

新增独立 macOS arm64 图形 SDK `$D/graphics-macos-arm64-0ab8dfe`，ABI 1，45 文件，sdk.json SHA-256 `3425d401ca36ca951603ba5f11192eb24d5a8e4b1fdddcf626b689cdd0681ecc`。同时使用该目录的静态库与 `kernels/gfx_present.metal`，调用 `ag_present_warm` 后用 `ag_present_pointwise(ticket)` 确认是否命中。见[带填充行距的 ABBA 对照](docs/COCOA_WAY_3.md#9-带行填充的片元对照)。原版包保留。

独立 macOS arm64 输入队列 `$D/queue-macos-arm64-3a28f79`，ABI 1，lib/libaether_queue.a SHA-256 `dde6eceb8e7dbad7be3ad924cdfe9854e22c56077bc0c96953d8543ee009213c`。`aq_capabilities() & AQ_CAP_WRITE_U64` 为 128 时可用 `aq_write_u64(q,owner,events,count,&written,&irq)`。任何返回都要处理已完成的记录数与中断，`AQ_VARIANT` 时首个异形描述符未消费。详见[输入接口](docs/SYS_QUEUE.md)。

系统布局和共享区域 `9ff8c64`，LTO `97d727c`，队列 `39d6c14` 和 `3a28f79`，协议 `a4173fc`，数值块 `b30067b`，有限 DirectX `08c5d1e`，性能策略 `c600a43`，设备生成 `8c977f1`，Linux 验证 `9e058bf`，GPU 门铃 `7b799d3`，跨语言集成 `6a707fd`，分发脚本 `ae284a6`。验证入口见 [Systems SDK](docs/SYSTEMS.md)。硬件组合回归记录 `$G/test/systems-xzukld9m`，C 后端 Linux 双架构客体各 13 项及 Windows 双架构链接结果在 `$G/systems/port-c-verification`。下一步验证热路径和合并包。日用开发版采用独立前缀，保留 0.3.3，未推送或公开发布。Cocoa-Way 工作树保持只读。

## 0.4.0-dev 初期本地候选 · 2026-12-26

分支 `work/aetherlang-04`，基线 `70280e7`。本轮源码和三个本地包固定在 `8f314f40fb1764ec0de546c0d4873c6718cc3ca9`。离线网页收集器见 `097842d`，最终验收记录见 `e2d77a1`。未发布、未推送，未替换 0.3.3。详见[中文结论和直接运行入口](docs/ENGINEERING04.md)、[分目标能力矩阵](docs/results/engineering04/matrix.json)及[性能表](docs/results/engineering04/metrics.md)。

从源码根目录复验。`env.sh` 仅对应本机的外置工具链。目录 `R` 下保留原始日志、复跑脚本和干净源码引导，`R/final/archives` 有 macOS arm64、Windows x64 与离线网页包及 SHA256SUMS。

```sh
. ../aetherlang-upgrade-work/engineering-04-20261226/env.sh
R="$D/work/resume.LdYTR7"
KIT="$R/final/aether-0.4.0-dev-macos-arm64"
python3 -B scripts/engineering04.py cpu --out "$D/work/replay"
python3 -B scripts/engineering04.py full --compiler "$KIT/aethc-native" --jxz "$KIT/jxz-native" --seed "$KIT/aethc" --out "$D/work/replay"
python3 -B tests/engineering04/receipts.py
python3 -B tests/engineering04/metrics.py
```

- 两套自举、JXZ 多包、局部契约、增量与源码调试均有实跑。时间匹配新增 `--elapsed-ns`，30 对补充实验覆盖验证和曲线输出，默认仍建议经典模型。两轮独立的一小时 CPU 服务共接收和回收 124,126 项任务。
- macOS 正式使用的工具路径保持原样。0.4 的 Windows 包仅交叉链接。下一项为在有授权的原生 x64 Windows 开发机解压该包，用带完整 Windows 运行库的 Clang 跑包内 `Test-Native.ps1`。原生 Linux 与移动真机的覆盖边界见矩阵。

## 0.3.3 正式版与日用安装 · 2026-12-23

[正式发行版](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.3) 对应 `8fa8005b43c2a0f14ea71e37db7afa6a31da796c`，从 `b1c22f2` 升级。[主线](https://github.com/J-x-Z/AetherLang/actions/runs/51370287152)、[Linux 双架构](https://github.com/J-x-Z/AetherLang/actions/runs/51367381130)和 [Windows 发行包与 ABI](https://github.com/J-x-Z/AetherLang/actions/runs/51369724829) 通过。7 个包和 3 个清单共 170,575,537 字节，匿名下载逐字节核对通过。FileVeil 签名覆盖独立 TOML 校验清单。[复测数据](docs/results/security-release-0.3.3.json) · [用法与迁移](docs/SECURITY.md)

- JXZ 支持锁文件、离线构建、注册表验签和原生对象授权。注册表依赖含 `link_objects` 时，需要配置发布者公钥并批准清单摘要。加密资源先认证并核对独立内容摘要，再交给应用。链接选项 `--strip` 仅精简符号。
- Mac mini、MacBook Air 和 Windows x64 日用命令已更新，均保留 0.3.2。macOS 上两套编译器的 8 组同路径重构建均逐字节一致。纯 C 种子引导后同名重建的 9 个工具与发布包一致。Windows 扩展名省略时不会覆盖相邻的 EXE。Android arm64 完成交叉构建与 177 个文件校验，未做本版手机实测。
- 外置验收目录为 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/security-033-20261223/release`。下面的命令从仓库根目录运行，复测使用 Homebrew OpenSSL 4。OpenSSL 3.6 也支持资源封装，3.5.10 只能通过这里的注册表验签测试。

```sh
OUT=$(mktemp -d /Volumes/WINDOWS/work/aetherlang-upgrade-work/registry-check.XXXXXX)
SDK=/Volumes/WINDOWS/work/aetherlang-toolchain/bin
O="$(brew --prefix openssl@4)"
export JXZ_TEST_OPENSSL="$O/bin/openssl"
python3 -B jxz/tests/registry.py --jxz "$SDK/jxz-native" --aethc "$SDK/aethc-native" --work-dir "$OUT/registry"
python3 -B "$SDK/tests/security_assets.py" --jxz "$SDK/jxz-native" --compiler "$SDK/aethc-native" \
  --openssl "$O/bin/openssl" --libcrypto "$O/lib/libcrypto.dylib" --work-dir "$OUT/assets"
```

发行后的测试提交 `0115674` 增加了应用持有密钥的重复使用和 1 字节、16 MiB 两端的回归，在 macOS CI 使用现有自举工具链。下一次发版时从 `master` 构建，并核对这 4 个边界用例也已随 SDK 分发。

## 0.3.2 正式版与日用安装 · 2026-12-17

[GitHub 发行版](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.2) 的源码是 `e90c481d191238ab9f68f3486958ff2990b16ade`。[主线](https://github.com/J-x-Z/AetherLang/actions/runs/50027773650)、[Linux 双架构](https://github.com/J-x-Z/AetherLang/actions/runs/50024436203)、[Windows](https://github.com/J-x-Z/AetherLang/actions/runs/50026552779) 验收通过。10 项公开附件共 170,347,456 字节，匿名下载比对一致。FileVeil 签名仅覆盖独立校验清单。[构建和嵌入](docs/WEB.md) · [复测](docs/results/web-release-0.3.2.json)

```sh
R=/Volumes/WINDOWS/work/aetherlang-upgrade-work/v032-release-20261217
pkg="$R/dist/AetherLang-0.3.2"
export WEB_COMPILER=/Volumes/WINDOWS/work/aetherlang-toolchain/bin/aethc-native
export AETHER_WEB_CC=/opt/homebrew/opt/llvm@21/bin/clang
sh scripts/build_web.sh verify "$pkg"
# 新目录可用 sh scripts/build_web.sh bundle "$R/checks/next-package"
sh scripts/build_web.sh preview "$pkg" 8000
```

- 单文件打开 `$pkg/offline/mote.html`。静态站复制 `$pkg/public/` 的内容。发行附件在 `$R/artifacts/`，回读在 `$R/logs/`，真机记录在 `$R/devices/` 和 `$R/browser/`。完整目录 50 个文件。安装后重建对比的 48 份应用与原生参考文件逐字节一致。
- Mac mini、MacBook Air、CachyOS 和 Windows 已切到 0.3.2。两台 Mac 与 Linux 保留 0.3.1。Windows 本机另配了本地 wasm32 工具，官方 Windows ZIP 需要另备带 wasm32 目标的 Clang 和 LLD。Fold6 实测网页和触控，Android 原生发行包仅交叉构建及校验。
- `7b7646e` 增加[独立浏览器开发台](tools/web-studio/README.md)。源码和已运行的静态目录分开，外置交付在 `$R/dist/AetherLang-Web-Studio/` 和同名 ZIP。三个浏览器引擎已验。它不在正式标签或站点 ZIP 中。
- 后续有 iOS 设备时，用原网页清单测试 Safari 基线、默认模式、触摸、后台恢复和 22q 预算。生产站未部署。

## 0.3.1 正式分发与日用安装 · 2026-12-16

从 `v0.3.0` 的 `3559747` 快进到 `f66e7284cfd4118a63ec5189db2b92183045b896`，发布时 `master`、`v0.3.1` 和五个发行包均指向这份代码。[发行与安装](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.1) · [主线 CI](https://github.com/J-x-Z/AetherLang/actions/runs/49804896544) · [Linux](https://github.com/J-x-Z/AetherLang/actions/runs/49802247355) · [Windows](https://github.com/J-x-Z/AetherLang/actions/runs/49804476304)

- Mac mini 沿用外置工具链。MacBook Air 首次安装在 `~/.aetherlang`。两台 Mac 共用自带 LLVM 21 和 MoltenVK 的发行包。CachyOS 使用同一源码的 LLVM 23 本机包，保留 CUDA 和 Vulkan。公开的两个 Linux 包含 LLVM 21、CPU 和 Vulkan，要求 glibc 2.39。如需保留 CUDA，请使用本机包。
- 三机均从默认路径调用编译器，验证了拟合、JXZ 和 MCP。两台 Mac 的 Metal、Vulkan 和 CachyOS 的 RTX 3060 CUDA、Vulkan 及 Radeon Vulkan 均跑过 22q。Windows 通过托管原生套件和两种 C 调用方的 O0/O2 验证，本轮没有在实体 Windows 电脑上安装。
- 证据根目录 `W=/Volumes/WINDOWS/work/aetherlang-upgrade-work/v031-20261216`。三机的安装清单、Mac mini 和 CachyOS 原版本的链接在 `$W/devices/receipt.json`。从 GitHub 匿名下载并逐字节核对了 8 个文件，共 168,525,612 字节，摘要在 `$W/logs/public-verified.json`，FileVeil 只签独立校验文件。
- 日用自检运行 `aethc --version`、`jxz --version` 和 `aether-qplugins query native`。构建与回归命令见[数学与调度验收](docs/MATH_UPGRADE.md)。原生模拟不依赖 Python，安装器和 MCP 仍需要 Python。
- 移动设备按要求暂缓。Android 仅核验了本次交叉构建、16 KiB 对齐与 168 项文件摘要。恢复移动端工作时，先在目标设备解压同一发行包，复核原生反馈计数和 Vulkan 22q，再考虑切换安装。

## 2026-12-16 原生数学与量子工具（发行前记录）

基线 `v0.3.0 = 3559747`，本地包对应 `727e1f6`，上限及整包主场景测试在 `edbac14`。当时的验证包仍显示 0.3.0，已由上方正式版取代。保持 Plyra Mobile、FileVeil 的独立工作树不变。[命令和完整报告](docs/MATH_UPGRADE.md) · [首轮与打包复测数据](docs/results/math-2026-12-16.json)

~~~sh
cd /Volumes/WINDOWS/work/AetherLang
M=/Volumes/WINDOWS/work/aetherlang-upgrade-work/native-math-20261216
export PATH="$M/packages/aether-native-727e1f6:$PATH"
aether-qplugins run native examples/math/native.json --binary "$M/files/feedback.u64"
sh tests/native_math.sh quick "$M/quick-next"
~~~

- 测试用新目录。独立构建为 `sh scripts/build_native_sdk.sh "$M/sdk-next"`。包在 `$M/packages`。完整打包需要 Rust、LLVM、Python，以上构建和原生执行不需要 Python。测试输出在外置卷。
- `6bc4cb8` 上的完整验收见 `$M/full-1`。两代自举、16 组拟合、102 条等价判断、同进程故障注入、22q FP64 对照、M4 Metal 和 MoltenVK 均已验证。CPU 参考工作组在 61.536 秒内完成 6,144 次，取消 2,048 次，零重复。原实验重放见 `full-1/fileveil/fileveil.json`。统一门序后计算保持，编号全部拒识。
- `727e1f6` 解压包复测见 `$M/kit-727e1f6`。两种种子各 144 项、包内 239 个文件摘要、60 项留出集及解析解核对。调度从默认 CPU 改为实测后选 CPU 的回执见 `match.json`。与 FileVeil 原实验核对三个文件内容一致。另有 `limits/bounds.json` 和 `mobile/preview.json`。公开预览的五个成品相同，Godot 4.8 无界面运行通过。现场受控预览入口是 `$M/start-plyra-preview.command`。
- `d069579` 已在 CachyOS RTX 3060 Laptop 上通过原生数学全套测试。CUDA 和 Vulkan 均在同一块 GPU 执行 22q 状态向量对照，未回退。见[实测摘要](docs/results/math-cachyos-2026-12-16.json)与[复现命令](docs/MATH_UPGRADE.md#cachyos-实机验收)。原始记录在 `$M/cachyos-1216/evidence.tar.gz`，Linux OpenSSL 补测在同目录的 `linux-openssl.json`。远端临时目录已清理。
- 若继续调度优化，先对冷启动和已驻留两种情形重复交错测量，区分选错后端与计时波动。

## 0.3.0 正式分发

源码以 `git rev-parse 'v0.3.0^{commit}'` 为准。[发行页](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.0) 的五个压缩包共用该提交。外置工作目录为 `$V3/release-030-public`。用户安装命令见[中文首页](README.zh-CN.md)。下文的早期日用包和硬件实测保留各自的源码版本。

- Linux 原生双架构使用 `sh scripts/release_linux.sh NEW_WORK_DIR`。macOS 用 `scripts/package.py --bundle-vulkan` 指定 MoltenVK。Windows 在 `scripts/package_windows.py` 原参数上加 `--quantum-seed RUST_AETHC --vulkan-include SDK_INCLUDE --vulkan-library WIN64_IMPORT_LIB`。桌面包用 `scripts/package_notices.py` 加入许可并封包。Android 见[构建方法](docs/VQPU.md#android-arm64-日用工具)。
- 桌面安装后运行 `python3 tests/package_quantum.py BIN --require-assets vulkan`，在支持的机器上加 `--device metal` 或 `--device vulkan`。Windows 的 BIN 是含 aethc.exe 的目录，另有 Test-Native.ps1。下一项平台工作是验证 Windows 的进程重定向与 qresume。

## 2026-12-15 便携运行时与手机日用

从 `0de5724` 继续。多机日用包对应 `5e79839`，Mac 另含 `f99a867` 的 Metal 属性查询修复。当前工作提交用 `git rev-parse HEAD` 查看。按下文的 `V3` 设置 `export MO="$V3/portable-1215"`。用 `python3 -B "$MO/receipt.py"` 复核多机数据，用 `python3 -B "$MO/metal-fix/readback.py"` 核对 Mac 的归档、安装与回退点。[结果](docs/VQPU_UPGRADE.md#030-多机验收) · [构建](docs/VQPU_UPGRADE.md#构建-macos-日用工具链) · [测试](docs/VQPU_UPGRADE.md#复验安装包)

- `983f67c` 的 6 线任意酉矩阵与 14 线真值表见 `six.log`。`bb98528`、`972efad` 修复 Adreno 多工作组投影，最终记录在 `fold-final/` 与 `war-final/`，两台手机各通过 100 项。
- `2826eaa` 的 AQX1 双轨 22 线检查点已在 M4 ↔ Adreno 830 及 RTX 3060 ↔ Radeon 真实往返。见 `vx-war22.log` 和 `cachy-seed.log`。`915fc92` 的反馈分量共享和 `5e79839` 的显卡筛选在安装包复验。
- Mac、CachyOS 已安装，见 `mac-exact.log`、`metal-postfix.log`、`linux-daily-test.log` 和 `cachy-login.log`。Fold6 Termux 和小米 Android shell 见 `fold-frompath.log` 与 `war-frompath.log`。小米通过 ADB 运行，工具在 `/data/local/tmp/aetherlang/bin`。
- 外置包在 `$MO/metal-fix/release`、`$MO/cachy` 和 `$MO/aetherlang-v0.3.0-android-arm64.tgz`。用 `(cd "$MO" && shasum -a 256 -c daily-SHA256SUMS)` 核对 3 份日用包和 2 份测试包。当时的 Linux 日用归档绑定本机 LLVM 23.1。
- 下次小米可用 Termux 和 Clang 时，再用[原生安装流程](docs/VQPU.md#android-arm64-日用工具)复验本机链接。Windows 和 ARM64 Linux 新增路径已交叉构建。下次用 `$MO/win64-030-test.zip` 和 `$MO/arm64-linux-030-test.tgz` 复验实机，摘要在 `$MO/cross-SHA256SUMS`。早期包与下面的测试数据保留作基线。

## 2026-12-15 日用 0.3.0 首版记录

日用包对应 `0bf05ad6edd57b72820283800ed82a7a9ef527f1`，从 `7de3b7c` 继续。Mac 已切换到该包，保留 `fb4de42` 的 0.2.1 和 `2ff3a64` 过渡包。本轮增量未推送或打发行标签。[构建、测试与实测](docs/VQPU_UPGRADE.md#030-日用升级) · [执行契约](docs/VQPU.md#在运行中换表示和设备)

- `V3=/Volumes/WINDOWS/work/aetherlang-upgrade-work/v030-stable-20261215`。运行 `python3 -B "$V3/receipt-030.py"` 复核 83 份记录和三组异机清单。归档、清单在 `$V3/release`，当前及旧入口记录在 `release.link`、`after.link`、`before.link`。
- 快速开发用 `CARGO_TARGET_DIR="$V3/../vqpu-20261215/target" sh scripts/build.sh llvm`。安装包验收用 `BIN=/Volumes/WINDOWS/work/aetherlang-toolchain/bin` 和可写的 `OUT`，见[命令](docs/VQPU_UPGRADE.md#复验安装包)。
- 已完成精确表示选择和迁移、分量卸载与整批会话搬迁、小型酉矩阵合成、带标签测量、共享末端采样、循环调度与回滚。C 与 LLVM 自举各 144 项，vQPU 478 项，M4 正式矩阵 120 项，24、26 线压力通过，28 线按预算跳过。两条设备路径各持续 600 秒。
- 当时的下一项是在两块物理显卡上用同一修订复验迁移，尤其是带待处理回复、快照及失败回滚的 2×22 线批次。当前跨会话实测是同一 M4 上 Metal 与 MoltenVK 双向。异机旧记录在 `$V3/{arch-arm,win-final,cachyos}/verified`，不覆盖最新增量。

## 2026-12-15 vQPU、内核与跨设备验收（0.2.1 历史基线）

起点 `fb4de42`，Mac 首轮 `fa484de`，当前构建与测试源码 `125315ee435758614db419950b9171a6f4728e18`。本轮同步源码，未发新版或替换日用 0.2.1。[结果、语言差距与命令](docs/VQPU_UPGRADE.md#跨设备验收) · [量子程序](docs/VQPU.md) · [设备和内核](docs/DEVICE_KERNEL.md) · [插件](docs/QUANTUM_PLUGINS.md)

- 外置记录根目录 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/vqpu-20261215`。三份输入在 `brief/`。在记录根目录用 `shasum -a 256 -c native-acceptance/acceptance.sha256` 验证跨设备证据。构建用 `python3 -B scripts/package.py --output "$OUT/rebuild" --work-dir "$OUT/bootstrap"`，先按[复验说明](docs/VQPU_UPGRADE.md#在干净目录复验)设置新目录和缓存。独立包 `package/aether-local-125315e` 通过四代自举与隔离安装。
- Core → QISA、设备程序、五种表示、变换、六类插件、无 SDK 恢复、ABUS 与 QEMU 代理已有测试。CachyOS 通过自举、JXZ、双显卡与 CUDA-Q 0.17 的 cuStabilizer、cuStateVec。修复 Stim 概率端点、PCIe 读回、Adreno 测量同步和故障后的资源释放。C、LLVM 均通过 M4、RTX 3060、Radeon、Fold6 的 22 位正式验收，压力组前三者至 28 位，手机至 24 位。原始日志在 `native-acceptance/linux-final` 及 `native-acceptance/android/ownership-results`。临时测试目录已从两台设备清理。
- 当时待验的 Windows x64 设备测试已在上方补齐。原复验命令如下。在有 Python 3 和 Vulkan 驱动的机器上解压 `native-acceptance/aether-quantum-22q-windows-x64-125315e.zip`，运行 `run.cmd --backends llvm c`，保留 `results/`。语言侧优先补异步错误传播和取消析构，再加源码行表。内核侧仍缺原生 GPU 驱动和 DMA 隔离。

## 2026-12-13 日用版 0.2.1

使用 `scripts/package.py` 构建带版本的 macOS 包，安装到上述外置工具链目录。`bin/manifest.json` 的 `version` 和 `source_commit` 标识实际版本，`bin` 为原子切换的版本链接。检查 `aethc --version`、`aethc-native --version` 和 MCP、LSP 初始化响应。JXZ 版本独立。以下开发包记录为切换前的验证基线。

## 2026-12-13 交互程序与语言更新

开发包基于 `1caed4e`，之后补充了元组中的临时所有者回归。功能检查点为 `913c1bc`，含 `a338478` 的两套编译器修复。当前提交和远端用 `git rev-parse HEAD origin/master` 核对。此次提交源码，发行包及日常安装仍为 0.2.0。独立验证目录为 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/upgrade-20261213`。验证文件包括 `boot-checked/results.json`、`selfhost-checked/regular-bootstrap.json`、`core-checked/results.json` 和 `bench-final/measurements.json`。

```sh
sh scripts/build.sh llvm
build="${CARGO_TARGET_DIR:-target}"
python3 -B scripts/build_selfhost.py --seed "$build/release/aethc" --work-dir "$build/selfhost" --output "$build/aethc-native"
for test in arena spatial; do
    python3 -B "tests/$test.py" --compiler "$build/aethc-native" --work-dir "$build/$test"
done
# 全链路包含 Core 四阶段、所有权和上面两组检查
sh scripts/test.sh llvm
```

`Option` 传播、临时所有者清理、帧内存、代号检查、三维刚体和旋转面板回放已接入。下一步在 Plyra 独立分支用真实输入记录比对点击路由与重绘，重点验证窗口销毁重建、拖动、缩放和持续刷新。当前仓库的离线回放不覆盖真实显示器。

独立安装位于该验证目录的 `local/bin`，两套编译器均能从安装路径找到标准库并执行面板回放。macOS 包在 `macos-arm64-dev`，Windows x64 交叉包在 `windows-x64-dev`。

## 2026-12-13 首轮开发版

从 `5a2a67c` 开始，本地开发工具包对应 `9a894c4`。该目录保留首轮开发版，用于同机比较。外置验收目录为 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/upgrade-20261212`。新工具在该目录的 `local/bin`，可仅在当前终端将其置于 PATH 首位。开发包为 `aetherlang-9a894c4-macos-arm64.tar.gz`、`aetherlang-9a894c4-windows-x64.zip` 和 `viewport-sdk.zip`，校验见 `SHA256SUMS`。实测数据在 `benchmark/measurements.json`。

- `5b64f76` 实现张量尾轴广播和梯度归约。`05bf4d4` 支持 `Result<own T, E>`，修复自举参数重绑导致的重复析构。
- `ae876e6` 处理 Windows 目标、库选择和子进程生命周期。`316d26c` 增加 JXZ 分目标构建、回滚和清理。
- `467e418` 增加固定步长、输入映射、区域重绘与 C ABI。`2abf33c` 增加 Rust 像素回放。`9a894c4` 修复 C 文本参数和打包工具链记录。
- 下次可在 Plyra 单独分支用记录下来的真实帧与当前合成器对照，首帧、尺寸改变、缓冲区内容失效均全量重绘。不要把离线宿主回放计为真机接入。

在仓库根目录复验，工作目录用新路径即可。现有 macOS 缓存位于外置卷。

```sh
base=/Volumes/WINDOWS/work/aetherlang-upgrade-work
export CARGO_TARGET_DIR="$base/target" CARGO_HOME="$base/cargo-home" CARGO_BUILD_JOBS=3
export LLVM_SYS_211_PREFIX=/opt/homebrew/opt/llvm@21 CC=/usr/bin/clang
out=$(mktemp -d "$base/replay.XXXXXX")
export TMPDIR="$out"
sh scripts/build.sh llvm
seed="$CARGO_TARGET_DIR/release/aethc"
python3 -B tests/bootstrap_core.py --compiler "$seed" --backend llvm --work-dir "$out/boot"
python3 -B tests/core_owned.py --seed "$seed" --compiler "$out/boot/stage4" --work-dir "$out/owned"
for test in viewport process_lifecycle math_values target_layout; do
  python3 -B "tests/$test.py" --compiler "$seed" --work-dir "$out/$test"
done
"$seed" build examples/upgrade/viewport_frame.aeth --backend llvm -O2 --emit-obj -o "$out/frame.o"
"$LLVM_SYS_211_PREFIX/bin/llvm-ar" rcs "$out/libaether_viewport.a" "$out/frame.o"
rustc --edition=2021 -O examples/upgrade/viewport_host.rs -L "native=$out" -o "$out/replay"
"$out/replay"
AETHC="$seed" AETHER_BACKEND=llvm sh jxz/build.sh "$out/jxz"
export ZIG_GLOBAL_CACHE_DIR="$base/zig-global"
python3 -B jxz/tests/cross.py --jxz "$out/jxz" --aethc "$seed" --work-dir "$out/cross"
```

## 0.2.0 交接

标签 `v0.2.0`、四个归档和下列凭据使用同一源码提交。外置卷的验收根目录为 `WORK/v0.2.0/builds/faec8d37de854e2de32fe0fb87e5e210813ea360`。日常终端的两个编译器均报告 0.2.0，安装清单 SHA-256 为 `f7dde881aa6e270984a7707def12eb565dc4254bf5291b7cf55c303eef497acd`。JXZ 仍使用自己的版本号。[四平台下载](https://github.com/J-x-Z/AetherLang/releases/tag/v0.2.0)

| 复验对象 | 命令或原始凭据（相对于验收根目录） |
| --- | --- |
| 原生 Linux 双架构、完整自举、MCP、JXZ、284 项异步检查 | `scripts/release_linux.sh`；依赖及结果在 `linux-actions/linux-{x86_64,aarch64}-package/evidence/` |
| Ubuntu 包移至 Arch Linux ARM | `linux-actions/arch-arm-compatibility.json`；自举编译器和 C-only 种子均完成 MCP 查询 |
| 笔记本 CachyOS、Mac 与 Fold6 的 16 量子比特 GPU 运行 | `amd-radv/accepted/summary.json`、`metal-gpu/results.json`、`qualcomm/device.json` |
| Windows 原生自举、按值结构体、JXZ、MCP | [使用同一 Windows 归档及 Linux 种子的原生检查](https://github.com/J-x-Z/AetherLang/actions/runs/44377855758) |
| 归档哈希、签名与分发回读 | `archives.json`、`FileVeil.log`、`public-readback.json` |

### Linux 0.2.0 打包修订 r2

GitHub v0.2.0 发布页提供两个 Linux r2 归档。[x86-64 下载](https://github.com/J-x-Z/AetherLang/releases/download/v0.2.0/aetherlang-v0.2.0-linux-x86_64-r2.tgz) · [ARM64 下载](https://github.com/J-x-Z/AetherLang/releases/download/v0.2.0/aetherlang-v0.2.0-linux-aarch64-r2.tgz)

原版 Ubuntu 构建的 LLVM 种子在 Arch 上因缺少 `libedit.so.2`、`libxml2.so.2` 而无法启动。`99320dc` 将 LLVM 的直接、间接共享库一并打包，并验证安装目录搬移后的实际加载位置。r2 保留原版编译器、JXZ 和标准库，两个种子的 SHA-256 分别与对应的 0.2.0 发布件相同。

本地修订归档位于 `WORK/linux-seed-portability-20261124/dist`，包含两份 `*-r2.tgz`、`SHA256SUMS` 和 `MANIFEST-SHA256SUMS`。复用原版二进制的步骤及来源记录在同级 `reseal_020.py` 和 `local/donor-*.json`。在配置好 LLVM 21、Rust、Clang 和 patchelf 的 Ubuntu 构建机上，从源码重建的入口仍是 `sh scripts/release_linux.sh /path/to/new-work-dir`。

Arch Linux ARM（glibc 2.43）及本机翻译执行的 Arch x86-64 用户态（glibc 2.44）均先复现了旧问题，再从 r2 归档安装、搬移，运行默认 MCP 四项查询，并将同一程序经 LLVM O2 生成对象、链接和执行，输出 `338350`、`25`。两套环境均从安装树加载 12 个私有 ELF 库。原始回执在 `local/accept/{arm64,amd64}/results.json`，归档回读在 `independent-readback.json`。远端物理 x86 主机这次离线。保留原始归档的用户可在缺库宿主上显式选 `aethc-native` 与 `jxz-native` 启动 MCP。

## 0.1.0 之后的开发快照

MCP 与编译修复的源码提交为 `84c270b`，在公开 `v0.1.0` 之后。MCP 的本地入口为 `aether-mcp --root /Volumes/WINDOWS/work/AetherLang/jxz`。包内和项目均可直接启动 `tools/mcp/aether_mcp.py`。它支持检查、定义、引用和分页符号搜索。[配置示例](docs/MCP.md) · [审计及测量](docs/UPGRADE.md#010-之后的本地-mcp-与编译审计)

工具链已按清单 SHA-256 `4afd1f42c3e98ececa0c971b8b7019c18ad944fd49f774abd8566efd3180d0d7` 原子安装。命令中的版本号仍为 0.1.0，安装清单的 `release_id` 为 `aetherlang-mcp-dev-84c270b`。验收记录位于 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/mcp-cycle`。载入下方“本机重建”的环境后，可运行这组检查。

```sh
cycle="$WORK/mcp-cycle"
prefix=/Volumes/WINDOWS/work/aetherlang-toolchain/bin
python3 -B tests/mcp_protocol.py
python3 -B tests/mcp_queries.py --compiler "$prefix/aethc" --jxz "$prefix/jxz" --work-dir "$cycle/recheck-seed"
python3 -B tests/mcp_queries.py --compiler "$prefix/aethc-native" --jxz "$prefix/jxz" --work-dir "$cycle/recheck-native"
```

Windows x64 开发包 `d7f119c` 已在 RTX 4060 笔记本上通过完整原生验收，覆盖双后端自举、LSP、JXZ、MCP 与 CSV。安装目录为 `D:\AetherLang`，NTFS 分配 2,630,896 字节。新终端可直接运行 `aethc`、`jxz` 和 `aether-mcp`。需要重跑时，在 PowerShell 中执行以下命令。详细记录保存在 `WORK/mcp-cycle/win4060/d7f119c0e7dbd09ed4593a0b05b81f4e8b04a835/native-receipts.zip`。下文多平台验收表对应已发布的 0.1.0。

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
& D:\AetherLang\Test-Native.ps1 -Clang (Get-Command clang.exe).Source -Python $python -WorkDir D:\AetherLang-work\recheck
```

## 本机重建

```sh
cd /Volumes/WINDOWS/work/AetherLang
. /Volumes/WINDOWS/work/aetherlang-upgrade-work/typed-facts-20261117/env.sh
sh scripts/build.sh llvm
python3 scripts/build_selfhost.py --seed "$CARGO_TARGET_DIR/release/aethc" \
  --work-dir "$WORK/regular-work" --output "$WORK/aethc-native"
```

完整验收同时启用 QEMU、Metal、OpenBLAS 和已安装的 CUDA-Q SDK。可选 LLVM 23 使用独立的 Cargo 产物目录。发布包默认用 LLVM 21.1。普通宿主可从 [README](README.md) 的无可选设备命令开始。

```sh
cycle="$WORK/closure-20261118"
export AETHER_TEST_QEMU=1 AETHER_TEST_METAL=1
export OPENBLAS_LIBRARY=/opt/homebrew/opt/openblas/lib/libopenblas.dylib
export AETHER_CUDAQ_BRIDGE="$cycle/quake/libaether_cudaq.dylib"
export AETHER_CUDAQ_QUAKE_PYTHON="$cycle/sdk-python"
sh scripts/test.sh llvm
LLVM_SYS_231_PREFIX=/opt/homebrew/opt/llvm CARGO_TARGET_DIR="$WORK/llvm23-kernel-quantum-20261118/opt-in-target" sh scripts/test.sh llvm23 selfhost
python3 scripts/package.py --work-dir "$WORK/rebuild-evidence" --output "$WORK/rebuild-release"
```

包输出应为新目录。Linux 打包可加 `--bundle-linux-llvm`。Windows 从解包根运行 `Test-Native.ps1`，传入 x64 Python 和 llvm-mingw UCRT Clang 的路径。

## 当前验收凭据

原始执行记录使用当时的目录名。提交身份重写的逐提交对照保存在外置卷 `closure-20261118/identity/commit-map.json`。下列路径相对 `/Volumes/WINDOWS/work/aetherlang-upgrade-work`。原始日志留在外置卷，程序、输入和测试入口随仓库交付。

| 平台或能力 | 已执行的工作 | 本地凭据 |
| --- | --- | --- |
| macOS arm64 | 稳定版完整入口、可选版本自举、安装和 SDK 模板的分步状态 | `closure-20261118/accept/6dc584cc1e/acceptance.json` |
| Linux x86-64 | 双种子、安装树、JXZ、独立 Shell、QEMU、CPU/Vulkan 实机及 236 项自举异步检查 | `closure-20261118/identity/verified/6dc584c-linux-evidence/{final-release,async-verified}.json` |
| Windows x86-64 | 发行 ZIP 在原生 Windows 上完成自举、JXZ、LSP、CSV 与 64 KiB 数组；维护者 RTX 3060 实机另有早一轮 GPU 验收 | `closure-20261118/identity/verified/6dc584c-windows/hosted-summary.json`、`closure-20261118/platforms/a24134e/windows/final-verification.json` |
| Arch Linux ARM | Xiaomi Warsaw 实机，板上自举固定点、JXZ、张量微分与 Adreno 830 Vulkan | `closure-20261118/arm64-linux/receipt.json` |
| x86-64 裸机 | 种子和自举生成的周期中断程序，LLVM 21/23 的 O0/O2 共八次 QEMU 启动 | `closure-20261118/quake/kernel-independent-review.json` |
| 参数化量子程序 | CUDA-Q SDK 通过同一 Quake 模块执行五组角度 | `closure-20261118/quake/parameterized-final.json` |

16 比特状态向量结果及 SDK 和原生计算路径见[量子运行时](docs/QUANTUM.md)。维护者已暂缓物理 8 GiB 整机余量测试。

## 0.1.0 发行存档

同版发行源码为 `6dc584cc1ef88ed37a1d60d3c5722f65be8d2b0f`。三份归档、`SHA256SUMS` 和 FileVeil 签名 TOML 位于 `closure-20261118/identity/verified/6dc584c-public`。各平台清单与五份文件的匿名下载校验位于 `closure-20261118/identity/verified/6dc584cc1ef88ed37a1d60d3c5722f65be8d2b0f/release-verification`。[0.1.0 发布页](https://github.com/J-x-Z/AetherLang/releases/tag/v0.1.0) · [报告](docs/UPGRADE.md)

0.1.0 留下的 ARM64 Linux 分发工作已在上方 0.2.0 交接中记录。
