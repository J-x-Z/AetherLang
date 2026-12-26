# 配对 LLVM、跨语言 LTO 与反馈优化

[构建入口](../scripts/systems_lto.py) 沿用 [C ABI 套件](SYS_LTO.md) 的目录结构。下列命令在源码根目录执行，面向本机 POSIX 工具链。需要自举编译器和所选 LLVM 的 Clang、LLD、llvm-ar、llvm-dis、llvm-bcanalyzer。反馈优化还需要 compiler-rt 的 profile 运行库和 llvm-profdata。验收脚本另用 llvm-nm。工具不会下载 Rust，也不会自行执行用户的宿主程序。

## 选择版本

使用 macOS 完整开发包时，`BIN` 指向安装前缀的 `bin`。运行 `"$BIN/aether04" --toolchain` 确认版本，并将下例中的编译器和前缀分别设为 `"$BIN/aethc-native"` 和 `"$BIN/llvm"`。`llvm-bcanalyzer` 随完整驱动包提供。指定 `--llvm-bin` 后，工具只在指定目录内选择配套程序。遇到缺项时检查该目录或切换整套工具链。

~~~sh
export AETHC="$(command -v aethc-native)"
export AETHER_LLVM_PREFIX=/path/to/llvm/23.1.8
export AETHER_LLVM_VERSION=23.1.8
export AETHER_LLVM_CPU=baseline
if [ "$(uname -s)" = Darwin ]; then
  export MACOSX_DEPLOYMENT_TARGET=12.0
fi
work=$(mktemp -d "${TMPDIR:-/tmp}/aether-pgo.XXXXXXXX")
ex="$PWD/examples/systems/lto"
python3 -B scripts/systems_lto.py "$ex/queue.aeth" --name QueueKit \
  --header "$ex/QueueKit.h" --intrinsics --mode thin --require-lto \
  --host "$ex/host.rs" --out "$work/rust"
"$work/rust/bin/host" 23 50000 17
~~~

- `--llvm-bin DIR` 指向 bin 目录，`--llvm-version` 或 `--llvm-major` 接受主版本或精确版本。显式选择优先于环境。可用 `--cc`、`--cxx`、`--linker`、`--rustc` 分别固定驱动。LLD 可放在 LLVM 的 bin 内，或与 `llvm/X.Y.Z` 并列的 `lld/X.Y.Z/bin`。未固定版本时仍允许使用 Apple Clang 原生链接 C/C++。Swift 由 swiftc 选择链接器。
- Rust 先检查当前 rustc，再查已安装的本机 rustup 工具链。显式指定的 rustc 不会被替换。Rust 内置 LLVM 要求主版本一致，补丁版本可以不同。随后检查实际目标、数据布局、位码生成器和 Thin 摘要，再做真实宿主链接。macOS 用 xcrun 选择 macOS SDK。CPU 默认 baseline，可用 `--cpu native` 或具体型号。针对本机生成的程序不一定能在更早的 CPU 上运行。
- 请求 ThinLTO 或 Full LTO 时，版本不配、链接失败等会回退到本机静态库。读取 `build.json` 的 `mode`、`fallback`、`lld`、`rust_llvm_version` 及 `bitcode`，不要仅凭进程成功判定 LTO。加 `--require-lto` 可拒绝回退，失败时不会发布套件。外部位码必须来自可信源，按顺序传 `--import-bc` 与同源码的 `--import-object`。不兼容的位码缺少本机备份时终止。
- 工具把所选宿主探针得到的 `target-cpu`、`target-features` 和 `tune-cpu` 应用到 Aether 函数及生成的内建包装函数。LLVM 23 在 Apple Silicon 上即使前两者相同，缺少最后一项也可能阻止内联。外来位码保留自己的属性。成功 LTO 不保证每个调用都会消失。

## 训练与使用

下面用 Aether 函数和同一个 C 驱动生成两份真实计数。第三次运行使用未参加训练的输入。保留相同源码、目标和优化配置。程序应只用业务允许的数据训练。

~~~sh
build_step() {
  python3 -B scripts/systems_lto.py tests/systems/pgo.aeth --name QueueKit \
    --header "$ex/QueueKit.h" --host tests/systems/pgo.c --mode full \
    --require-lto "$@"
}
build_step --profile-generate --out "$work/train"
LLVM_PROFILE_FILE="$work/a.profraw" "$work/train/bin/host" 17 65536 0
LLVM_PROFILE_FILE="$work/b.profraw" "$work/train/bin/host" 4294967295 65536 0
"$AETHER_LLVM_PREFIX/bin/llvm-profdata" merge "$work/a.profraw" "$work/b.profraw" \
  -o "$work/step.profdata"
build_step --profile-use "$work/step.profdata" --out "$work/use"
"$work/use/bin/host" 23 524288 1
~~~

`--profile-generate` 在 LLVM IR 层插桩。链接自有宿主时也要带相应的 profile 运行库。导入的位码应未插桩，避免二次计数。`--profile-use FILE` 加载合并后的计数，`--sample-use FILE` 加载 LLVM 样本档案。二者互斥。样本模式开启 Aether 源行信息，并在当前生成的函数上设置 `use-sample-profile`。只支持 C、C++、Rust 宿主。反馈模式缺少匹配的工具链或没有任何正的 Aether 入口计数时会明确报错。可查看 `build.json` 中的 `profile.entries` 及 `bitcode/QueueKit.profile.ll` 核实使用情况。正计数无法证明档案覆盖了所有函数或代表部署流量。

## 离线复验

~~~sh
python3 -B tests/engineering04/llvm_lto.py --compiler "$AETHC" \
  --work-dir "$work/matrix"
python3 -B tests/systems/pgo.py --compiler "$AETHC" \
  --trials 9 --count 524288 --work-dir "$work/profiles"
build_step --sample-use "$work/profiles/sample.profdata" --out "$work/sample"
"$work/sample/bin/host" 23 524288 0
~~~

矩阵入口需要 rustc。可传 `--other-llvm-bin DIR` 和 `--other-rustc PATH` 对照另一主版本。C、C++、Rust 分别做 Thin 与 Full 链接，并验证 Rust → C++ 模板 → C → Aether 的连续调用。拒绝不匹配的链接器与生成器时，同一程序还要通过静态 ABI 重放。两条入口各自输出 `results.json` 和命令日志，工作目录须为空。

[反馈测试](../tests/systems/pgo.py) 用同一 C 驱动、相同的 32 位回绕计算和独立 Python 参考，比较 Aether LLVM、Aether C、C、C++、Rust、直接 IR、直接 IR 加 LLVM 旋转与字节序内建。两条 [直接 IR 路径](../tests/systems/pgo_ir.py) 沿用 Aether 函数的行号和目标属性。内建由所选后端降级到目标指令，未强制特定 SIMD 指令。所有版本使用前端 O3 和同一 LLD Full LTO。Rust 采用同主版本的已装编译器，无配对时单列缺项。

每个实现训练两次，共 131072 次动态分派，其中 130944 次指向 `aq_step`。测试会核对原始目标计数和优化 IR 的函数计数，检查链接后的 `dispatch` 是否针对热目标建立条件分支，以及是否保留间接调用。使用 profile 后，热分支可能继续内联。另一路 `sample.txt` 由已知分布构造，使用 `llvm-profdata merge --sample --extbinary` 转换，专门验证 LLVM Sample PGO 加载。未采集硬件事件或真实应用样本。样本权重属于估计量，不能当作精确执行次数。

计时前先验证两种分布。各轮轮换、反转程序次序，使用新的输入种子。计时只包括带数据依赖的循环，不含进程启动、参数处理和打印。热分布中 1024 次有 1023 次进入目标函数，反向分布仅有 1 次。每条 `samples.csv` 记录分布、轮次、输入、校验值和总纳秒数，P50/P95/P99 按最近秩计算。九轮的 P95/P99 均为最大值，尾部仅供观察。

## Apple M4 本机结果

三套工具链都完成 C 和 C++ 的 ThinLTO、Full LTO 与程序校验。LLVM 21.1.8 缺少同主版本 rustc，Rust 宿主走静态 ABI。LLVM 22.1.8 使用 Rust 1.98 nightly 的 LLVM 22.1.7，LLVM 23.1.8 使用 Rust 1.100.0 的 LLVM 23.1.5。两套配对均完成 Rust 宿主及四语言连续调用的两种 LTO。连续调用在静态和两种 LTO 下均得到 1393907017。23.1.8 的混合链消除了 C 中转函数，仍保留 C++ 和 Aether 入口。显式错版 Rust、错版位码和错误链接器均能重放静态路径，严格模式均拒绝发布。

采样参数根据 rustc 报告的选项选择。较早的 nightly 仅提供 -Zprofile-sample-use，稳定版本只使用 -Cprofile-sample-use。macOS Rust LTO 的私有链接驱动把采样文件参数传给 Mach-O LLD。21、22、23 分别验证 18、21、21 个程序，另行拒绝与程序无关的样本。21 和 22 使用五轮 262144 次的小规模验证，不与下表跨版本计时排序。

macOS arm64，部署目标 12.0，自举编译器 0.4.0-dev，Clang、LLD 与 llvm-profdata 均为 23.1.8。Rust 1.100.0 内置 LLVM 23.1.5。CPU 使用平台默认值。下表为 378 条计时记录的分组 P50，单位 ns/次。每组九轮，每轮 524288 次。三列均使用 Full LTO，基础版不加载反馈，插桩反馈列计时的是训练后重新编译的程序。

| 实现 | 热分布基础 | 插桩反馈 | 合成样本 | 反向基础 | 插桩反馈 | 合成样本 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Aether LLVM | 1.818 | 1.463 | 1.474 | 1.022 | 1.276 | 1.020 |
| Aether C | 1.751 | 1.465 | 1.463 | 1.022 | 1.266 | 1.022 |
| C | 1.745 | 1.463 | 1.478 | 1.011 | 1.278 | 1.030 |
| C++ | 1.747 | 1.463 | 1.463 | 1.022 | 1.274 | 1.024 |
| Rust | 1.762 | 1.465 | 1.760 | 1.022 | 1.274 | 1.032 |
| 直接 IR | 1.743 | 1.463 | 1.492 | 1.022 | 1.274 | 1.022 |
| 直接 IR 加通用内建 | 1.743 | 1.465 | 1.471 | 1.022 | 1.276 | 1.022 |

Aether LLVM 的热目标经条件检查后内联，机器码含旋转、乘加和字节翻转，备用分支仍通过函数指针跳转。训练后热分布中位数下降约 19.5%，反向分布上升约 24.8%。直接 IR 在热分布插桩反馈下与常规路径近似，不能据此认定手写 IR 总会更快。这一小型调度循环不代表大型应用、跨进程或 GPU 的表现。
