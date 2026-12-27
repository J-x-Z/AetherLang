# AetherLang 0.4.0-dev 工程验收

这是 0.4 的工程基线。当前工具链、平台实测和回滚步骤见 [0.4.1 日用验收](CONSOLIDATION041.md#日用验收)。

本分支提供[图形编译和运行时](GFX.md)、[独立系统 SDK](SYSTEMS.md)、[虚拟化接入指南](COCOA_WAY_SYSTEMS.md)、[Surface](COCOA_WAY_SURFACE.md)和[复合内核](COMPOSITE.md)。开发包可直接使用，也可以安装到独立的 `--prefix`。以下命令把可执行文件 `aether04` 作为入口，也可直接传入其绝对路径。旧项目保留原工具和包。

~~~sh
aether04 --version
aether04 --bin
aether04 --toolchain
aether04 --graphics-sdk
aether04 --systems-sdk
aether04 --surface-sdk
aether04 --composite-sdk
aether04 jxz-native --version
aether04 aether-vdevice check "$(aether04 --systems-sdk)/examples/devices/input.json"
aether04 aether-mcp --root "$PWD" --systems-sdk "$(aether04 --systems-sdk)"
~~~

选择器只改变子进程环境，默认忽略外部 `AETHC`、`WEB_COMPILER`、`AETHER_PATH` 和配套工具路径，保留 `AETHER_BACKEND` 和显式模块参数。需要自定义环境时使用 `aether04 --inherit-tools jxz-native check`。显式选择 LLVM 或使用项目 `.aether-llvm` 时，驱动按选定前缀设置 CC。`aether04 --llvm 22 build entry.aeth --backend llvm -O2 -o app` 可单次指定已安装的 22。Rust 种子仍链接打包时选择的 LLVM。MCP 命令前台等待标准输入。

## 快速语言复验

语言冻结建议、旧工程迁移说明、八组用例、跨语言对照及测量结果见[语言审查报告](LANGUAGE_REVIEW04.md)。本轮 macOS arm64 验收包来自 `38887b5`，使用 LLVM 23.1.8。[候选清单与实测摘要](results/language04/candidate.json)列出了各 SDK 的散列值及沿用的结果。后文的初期快照保留原版本和时间。

从源码树根目录运行。`BIN` 指向与检出匹配的完整开发包，`AETHER_WORK` 是已有可写目录。使用 Python 3.11+ 和主机开发工具。绑定完整 SDK 的 Clang，避免误用其他项目设置的 C 编译器。

~~~sh
OUT="$(mktemp -d "${AETHER_WORK:?}/verify04.XXXXXX")"
AETHER_LLVM_PREFIX="$BIN/llvm" CC="$BIN/aether-cc" \
python3 -B scripts/engineering04.py language --quick --compiler "$BIN/aethc-native" \
  --seed "$BIN/aethc" --jxz "$BIN/jxz-native" --out "$OUT"
~~~

结果在 `language-*/run.json` 与同目录分项报告。快速入口包含 ABI 声明、类型组合、编辑器、Script、配置与图形、数值、契约、部署所有权。去掉 `--quick` 会增加旧示例、O0/O2 矩阵、控制流与语言对照，需要 Rust 和 C++。在重要集成节点用 `full` 替换 `language --quick`。脱离源码的使用方式见[快速开始](GUIDE.md)和[随包测试](PROTECTED_RELEASES.md)。

## 初期验收快照

以下历史数据按各自的构建记录。上方入口用于当前检出。

**本地候选，源码 `8f314f4`，2026-12-26。** 对照基线为 `70280e7`。后续提交添加了离线页面收集器、测试、记录和说明，编译器与标准库未变。收集器用原始运行记录重建的四个页面及摘要与交付文件逐字节相同。开发包和网页均在外置工作盘，GitHub 发布版与本机日用工具仍为 0.3.3。下列数据来自同一轮分阶段验收，具体输入以[能力矩阵](results/engineering04/matrix.json)和[原始记录目录](results/engineering04/catalog.json)中的版本及摘要为准。

## 先看结论

- **能否从零构建和调试。** 在 macOS arm64 上可以。准备好 Rust、Clang、Python 标准库与锁定的 Cargo 依赖即可走 CPU 入口。新输出目录从 C 种子开始，自举编译器重建自身、JXZ 和多包应用。LLDB 在 C 和 LLVM 两种输出上实际停在源码行，读到泛型调用栈和异步恢复后的局部值。临时前缀安装、损坏输入拒绝、局部修改和失败保留旧产物均有测试。
- **自举到哪一层。** 词法、解析、检查、C / LLVM 生成和构建驱动由 Aether 编写。两次自编译的 C 和 LLVM 文本分别逐字节相同。首代和独立差分仍用 Rust，优化、指令选择、链接依靠宿主工具。标准库按模块随消费者编译。不能从固定点推出两套前端的所有程序语义相同，也不能直接推出跨目标可用。
- **哪些能机器检查。** 可选 `jxz verify` 核对有前置条件的标量、数组索引、环形队列、形状乘积、只读数组窗口、清理与许可函数等局部性质。旧值、循环不变量、读写范围和改写义务能定位到源码。篡改、依赖变化和选项变化会使证书失效。反例、未知、有限域穷举、数值差分和统计实验分开记录。前端到检查 IR 的转换、外部库和最终机器码仍需信任和测试。
- **哪些真的执行。** Mac mini M4 上执行了 C、LLVM、Metal、Vulkan 经 MoltenVK 以及浏览器的标量 / SIMD WASM。Chromium 使用真实 WebGPU，Firefox 和 WebKit 也通过离线流程。Metal 和 MoltenVK 是同一块 GPU。Linux x86-64 与 ARM64 运行于 QEMU，Windows x64 只交叉构建、链接和核对文件。本轮无实体移动浏览器、独立 Vulkan GPU、真实量子设备或物理内核启动结论。
- **混合模型是否值得。** 经典 MLP 是日用首选。双月和振子实验里，精确混合模型对相同轮数 MLP 有正的平均差值，按时间配对后方向分化。加入采样和读出误差也没有得到跨任务稳定收益。模拟器提速、模型准确率与物理量子加速是三个独立问题。
- **加密能交付什么。** POSIX 入口按需调用 OpenSSL 和 SQLite。可签名、封装、认证并轮换模型、检查点、文件与 QISA 任务，认证后才交给解析器。提供方不可用就失败。可信版本存储、主机密钥服务和本地访问边界由部署方负责。BB84 是独立教学模拟，只输出统计值。网页使用公开样本，不携带密钥。

### 仍然影响日用的三个问题

1. 自举和种子间仍有语法组合及目标差异。异步跨挂起借用限可重建的任务内共享值，局部资源组不能作为普通聚合整体传递。线程安全仍需调用者遵守协议。应优先扩大共同语料和可证明的所有权组合。
2. 增量命中后仍要检查模块图并链接。百万行合成工程无改动也需 7.72 秒，JXZ 分配区实测需 1536 MiB。小程序有时全量更快。优先缓存检查后的接口与泛型依赖，同时复用现有失效对照。
3. 平台证据主要集中在 M4。真实异构设备、原生 Windows 和移动浏览器需要分开验收。设备在途计算不保证立即中断。暂不把双 API 成绩外推成跨厂商兼容或自动最优调度。

## 首次构建

从仓库根目录开始，使用 POSIX shell。若要在指定工作卷构建，先将 `AETHER_WORK` 设为已存在且可写的绝对目录。本机用 `/Volumes/WINDOWS/work`。测试用 Rust 1.100.0、Apple Clang 21、Python 3.13.5，CPU 脚本要求 Python 3.11+。首次使用按 `rust-toolchain.toml` 和 `Cargo.lock` 准备依赖。已有缓存可设 `CARGO_NET_OFFLINE=true`。普通 Aether 训练器、模拟器、客户端与服务本身不调用 Python。

```sh
OUT="$(mktemp -d "${AETHER_WORK:-${TMPDIR:-/tmp}}/aether04.XXXXXX")"
export OUT
python3 -B scripts/engineering04.py cpu --out "$OUT"
BIN="$(echo "$OUT"/cpu-*/dev/bin)"
export PATH="$BIN:$PATH" AETHC="$BIN/aethc-native" JXZ="$BIN/jxz"
export AETHER_BACKEND=llvm AETHER_PYTHON="$(command -v python3)"
"$AETHC" --version
```

开发目录的 `aethc` 指到 `aethc-native`，C 种子退出后仍可直接构建 LLVM 程序。`stdlib` 和验证伴随工具链接到检出，需保留源码树。需要完整迁移时用本地 macOS 包，解压后把 `KIT` 设为含 `manifest.json` 的目录。可在只读目录外工作。可选的隔离安装使用 `install.sh --package "$KIT" --prefix "$OUT/prefix" --manifest-sha256 "$EXPECTED"`，所给摘要应来自交付记录，切勿指向日用前缀。使用该包可改设以下变量。

```sh
export BIN="$KIT" PATH="$KIT:$PATH" AETHC="$KIT/aethc-native"
export JXZ="$KIT/jxz-native" SEED="$KIT/aethc" AETHER_BACKEND=llvm
export AETHER_PYTHON="$(command -v python3)"
```

本机空目标引导共 113.45 秒，其中 C 种子 70.31 秒，自举和工具生成 23.64 秒，其余为示例和回归。`time -l` 记录峰值 1,218,248,704 字节。C 种子 4,690,080 字节，自举编译器 595,024 字节。引导有 13 条 `-Woverride-module` 警告，Apple Clang 将 `arm64-apple-macosx` 具体化为 `arm64-apple-macosx27.0.0`。保留警告，本机链接和运行通过，未验证低版本 macOS 部署。原生量子示例 4096 次测量的计数为 2098、1998、0、0。

`sh scripts/test.sh llvm` 用时 1620.19 秒。旧断言把声明含所有者的结构体当作非法。局部资源组允许声明，因此改为正例，另对整组存储、传递、复制和返回加了四个拒绝用例。原失败保留在 `candidate-legacy`。历史套件分阶段运行，Rust 用例从 `7946b6e` 开始，自举阶段已包含资源组诊断修复。最终独立归档的版本见 `candidate-clean`。

macOS 包耗时 286.16 秒。C 与 LLVM 两条引导链各通过 144 项检查，第四代 C 文本相同。常规自举的两项固定点还分别匹配干净 C 种子的结果。临时安装核对 516 个文件，通过 40 步测试。工作区首次、原样和改动后的编译单元数为 10、0、1。对 7 个函数的 68 条声明和义务，预热 1 次后轮换 8 次，检查、生成 IR、严格验证、证书重放中位数分别为 8.41、8.37、59.65、60.56 ms。重放会重新绑定输入并核对推导，当前没有速度优势。

还将 macOS 归档解压到带中文和空格的目录，PATH 只含该包和系统工具。自举、完整种子分别用 LLVM / C，C 种子用 C。各跑 O0 和 O2，合计 20 组。`examples/math/fit.aeth` 迭代 48 步得斜率 2、截距 −0.5，`examples/vqpu/shot_parity.ath` 读取 `{"shots":32,"counts":[20,1,5,6],"mask":9}` 输出 0.625，把 shots 改为 33 则退出 2 且无标准输出。包内 25 个 Mach-O 文件及这 20 个新产物通过 `codesign --verify --strict`。重定位期间 install_name_tool 的 3 条旧签名失效提示发生在重签之前。这里验证的是本地签名完整性，未作开发者公证。

最终工具运行源码套件共 38 步，历时 947.24 秒。包内自举编译器驱动，标准库与测试输入取自同一提交。除原有测试外，单独在带空格的私有目录执行本文的多包、训练、服务和 BB84 命令，回环使用系统分配的空闲端口。

### 交付包

| 平台 | 归档大小 MiB | 验收范围 |
| --- | ---: | --- |
| macOS arm64 | 39.55 | 原生执行、隔离安装、Metal 和 MoltenVK |
| Windows x64 | 2.58 | 596 个清单文件，交叉链接 |
| 离线网页 | 0.36 | 三款桌面引擎，另测无网络无 GPU 的导航页 |

所有归档均已按成员复核文件名、内容、大小与权限。SHA256SUMS 供本地比对。包内 manifest.json 的摘要如下，归档摘要另见 `candidate-sdk`。

```text
f65afce168a99a8b355b868f9cb08ef5645763eb341d2220364dc7acff14a6f6  macos/manifest.json
ae13959ceb0ddde1ad4c930e6daf2948ff701b7dd04b1ce6037e43127d674625  windows/manifest.json
```

### 多包程序、契约、增量和调试

在源码或解压包根执行。复制示例，避免向工具目录写入缓存。

```sh
cp -R examples/verified "$OUT/app-work"
(
  cd "$OUT/app-work"
  "$JXZ" workspace app run --frozen
  "$JXZ" workspace app verify --strict --json --certificate "$OUT/claims.json"
  "$JXZ" workspace app verify --strict --json --replay "$OUT/claims.json"
  "$JXZ" workspace app build --frozen --incremental --jobs=3 --explain
  "$JXZ" workspace app build --frozen --incremental --jobs=3 --explain
  "$JXZ" workspace app build --frozen -g
  app/target/.jxz-debug/program
)
```

期望应用打印 `32 slots, cursor 3`，严格检查 7 个函数，第二次增量构建编译 0 单元。修改 `app/src/main.aeth` 后重新构建，旧证书必须拒绝重放。`-g` 与 `--strip`、`--incremental` 分开使用。原生调试复验用 `python3 -B tests/debug04.py --compiler "$AETHC" --work "$OUT/debug" --report "$OUT/debug.json"`，需允许 LLDB 启动调试进程。

### 同一份训练器、两种模型和本机服务

```sh
"$AETHC" build examples/learning/train.aeth --sysroot "$PWD" --backend llvm -O2 -o "$OUT/train"
for k in 1 3; do
  "$OUT/train" fit 1 "$k" 11 32 "$OUT/$k.train" > "$OUT/$k.jsonl"
  "$OUT/train" export "$OUT/$k.train" 1 "$OUT/$k.anm"
  "$OUT/train" score "$OUT/$k.anm" 0 0 7114 1
done
sh scripts/build_inference.sh "$OUT/server"
sh scripts/build_inference.sh --client "$OUT/query"
"$OUT/server" "$OUT/1.anm" "$OUT/3.anm" 18132 2 16 65536
```

另一个终端将 `OUT` 设为相同目录。端口占用时在两端更换。回环接口不做身份认证，能访问端口的本机进程可切换、取消或停机。切换只改变后续作业使用的已加载模型。

```sh
"$OUT/query" 18132 '{"op":"infer","x":[[0.0,0.5]]}'
"$OUT/query" 18132 '{"op":"simulate","x":[[0.0,0.5]]}'
"$OUT/query" 18132 '{"op":"status"}'
"$OUT/query" 18132 '{"op":"stop"}'
```

### 通信教学、离线页面与受保护加载

```sh
"$AETHC" build examples/education/bb84.aeth --sysroot "$PWD" --backend llvm -O2 -o "$OUT/bb84"
"$OUT/bb84" 4096 12 0 0 2500 731
"$OUT/bb84"
```

解压本地 Web 包后直接打开 `index.html`，进入经典与混合模型对照、BB84 和受限多文件工作台。普通页面不加载完整编译器。无网络、无跨源隔离和无 GPU 时可走标量 Worker。GPU 丢失为真实提交后主动销毁设备的故障注入。

在独立测试目录演示受保护加载。需要可用的 OpenSSL、匹配的 libcrypto 和 SQLite。下面按本轮 Homebrew 前缀设置。测试临时创建身份，验证加载、错误文件拒绝和中断恢复。

```sh
O="$(brew --prefix openssl@4)"
LIB="$O/lib/libcrypto.dylib"
python3 -E -s -B tests/engineering04/locker.py --compiler "$AETHC" --jxz "$JXZ" \
  --openssl "$O/bin/openssl" --libcrypto "$LIB" --work-dir "$OUT/locker"
```

## 数字与适用范围

按矩阵中列明的工作负载和目标统计，52 项中，42 项通过、7 项部分支持、2 项缺少设备、1 项未运行、0 项失败。这些数字只说明登记项的状态，不代表语言完成度。

### 编译器与 JXZ

- 起点的常规自举编译器拒绝现有契约示例。现在 Rust 种子和自举编译器都在运行时执行契约。自举还能输出带类型的检查 IR。验证回归包括 810 个数组窗口、202,248 次独立算术转移和 15 个故意错误样本，每个错误样本在 C 与 LLVM 下实际触发 trap。只看边界找不到的 u8 反例在遍历至 117 时被发现。
- 开发版支持工作区、别名、受限版本约束求解和目标条件。模式矩阵比较 12,312 个分支选择。带约束的静态泛型支持关联类型和默认方法，借用型动态分派限模块图里有具体实现的接口。挂起点支持具名实参、条件、错误传播、嵌套任务和显式间接递归。
- `70280e7` 和阶段候选的 120,503 字节算术输入交替测量 5 轮。`check` 用时中位数 8.724 → 7.276 ms，RSS 中位数 11.02 → 8.98 MiB。LLVM IR 导出 53.450 → 53.153 ms，有一轮明显变慢，不能视为稳定提升。另一对照中，共享字段后 Rust 种子峰值从 5749.4 降到 300.1 MiB，只有一次无探针测量。
- 自举编译器项目在 O2 下全量 2523.6 ms，无改动增量 478.2 ms，生成文件分别 466.4 和 447.8 KiB。多包小应用对应 61.5 和 77.0 ms，热构建反而更慢。普通增量与干净构建比较了 62 对结果。见[完整样本、体积和负结果](results/engineering04/metrics.md)。

### 服务和设备

普通与受保护的 CPU 服务分别独立运行一小时。62,153 / 61,973 项全部到达终态并回收。各 61 次采样均为 6 个文件描述符，末次 RSS 为 2.23 / 5.91 MiB，普通计时请求 p99 为 1.337 / 1.332 ms。长测有轮间等待，不能当作饱和吞吐。短测另用 32 个客户端线程在每个后端完成 512 次请求。C 固定请求基线与 Aether 服务承担的功能不同，详见[吞吐和延迟原始口径](results/engineering04/metrics.md)。

[批量量子层](HETERO04.md)在 8 线单行的 Z 与梯度测试中 CPU 只要 0.0085 ms，Metal 要 0.523 ms。12 线、128 行时 CPU 38.316 ms，Metal 6.513 ms，MoltenVK 5.976 ms。这是前向与伴随批次，包含传输和同步，未覆盖完整训练。投影和优化器仍由 CPU 驱动。模拟器另测 6、12、16、20、22 线。MPS 按预算增长和重排，截断权重并非全局误差上界。旧密度矩阵入口保持 8 线，显式预算接口实跑至 10 线。QASM 往返、QIR、纠错与单步操作只覆盖[明确子集](QISA04.md)。

### 混合层的对照

模型、优化器与序列化由 Aether 编写。主实验使用 4 线 CPU FP64。训练、验证、独立测试各 128、48、128 条，五个初始化种子共用一种划分，调参次数为零。原[更新预算对照](LEARNING04.md)中，双月任务混合模型准确率 94.38%，同轮数 MLP 91.09%，按更新用时配对的 MLP 97.97%。振子任务依次为 80.00%、77.34%、78.75%。13 个参数不表示各模型表达能力相同。

本次候选在新口径下按生成数据到末轮报告的总时长重新训练 30 对。每组用同一台 M4、同一编译器和二进制。精确组直接计算期望，联合采样组每例取 256 个位串，第三组另加 4% 读出翻转。时长为 5 个种子的均值，区间为混合减 MLP 的配对双侧 95% t 区间。

| 任务 | 条件 | 混合准确率 | MLP 准确率 | 差值与区间（百分点） | 混合 / MLP ms |
| --- | --- | ---: | ---: | ---: | ---: |
| 双月 | 精确 | 94.38% | 97.97% | -3.59 [-12.53, +5.34] | 15.748 / 15.755 |
| 双月 | 联合采样 | 92.50% | 97.81% | -5.31 [-13.70, +3.07] | 65.936 / 65.944 |
| 双月 | 读出翻转 | 91.72% | 97.97% | -6.25 [-14.84, +2.34] | 79.507 / 79.514 |
| 振子 | 精确 | 80.00% | 78.12% | +1.88 [-9.51, +13.26] | 10.152 / 10.157 |
| 振子 | 联合采样 | 80.47% | 78.75% | +1.72 [-8.76, +12.20] | 69.438 / 69.948 |
| 振子 | 读出翻转 | 80.16% | 78.12% | +2.03 [-8.16, +12.22] | 117.388 / 123.430 |

所有 MLP 均在达到预算的首个完整轮结束。30 次超出预算的时长中位数为 6.5 µs。其中振子任务有两次超出 1 ms。联合采样组种子 137 超出 2.526 ms，读出翻转组种子 11 在 194.780 ms 的预算下用时 224.960 ms。两条记录均保留，因此表中是按停止条件配对的实测结果，实际耗时有差异。实际累计 113,207 个 MLP 轮次。训练计时不含启动和保存，测试集不参与停止判定。六个区间均跨零，未包括更换数据划分造成的变动。原始数据见 [candidate-elapsed](results/engineering04/raw/candidate-elapsed.json.gz) 和 [candidate-curves](results/engineering04/raw/candidate-curves.json.gz)。

### 认证加载

原资源格式仍可读。OpenSSL 3.5.10 可发现算法但实际封装失败，功能禁用。3.6.5 与 4.0.3 完成签名、旧格式与事务互操作，4.1.1 完成签名、封装和命令行解密。使用 RFC 8032 第一组向量和公开摘要样本。命令行与应用调用同系列库，只说明互操作。模型、线路、文件和检查点的认证路径覆盖 5 次加载和 31 个拒绝样本，可恢复未提交的本地事务。外围契约覆盖许可、长度和释放计数三个函数，密码库自身、宿主隔离与存储介质故障不在证明范围内。详见[受保护发布和边界](PROTECTED_RELEASES.md)。

## 分组复验

从完整源码目录运行。`full` 需要支持 LLVM 后端的种子，纯 C 快速引导生成的种子不能替代。可用上文的开发包，或配置 LLVM 21.1、`LLVM_SYS_211_PREFIX` 后让脚本生成，省略 `--compiler --jxz --seed` 三个选项及其参数即可。每次调用自动创建新目录并写入 `run.json`、各步日志和明细。

```sh
python3 -B scripts/engineering04.py full --compiler "$AETHC" --jxz "$JXZ" --seed "$SEED" --out "$OUT"
python3 -B scripts/engineering04.py device --compiler "$AETHC" --jxz "$JXZ" --out "$OUT"
python3 -B scripts/engineering04.py long --compiler "$AETHC" --jxz "$JXZ" --out "$OUT"
python3 -B scripts/engineering04.py long --compiler "$AETHC" --jxz "$JXZ" --out "$OUT" --openssl "$O/bin/openssl" --libcrypto "$LIB"
python3 -B scripts/engineering04.py web --compiler "$AETHC" --jxz "$JXZ" --out "$OUT" --require-gpu chromium
python3 -B scripts/engineering04.py crypto --compiler "$AETHC" --jxz "$JXZ" --out "$OUT" --openssl "$O/bin/openssl" --libcrypto "$LIB"
python3 -B tests/engineering04/receipts.py
python3 -B tests/engineering04/metrics.py
```

- `device` 需要 macOS 与真实 Metal。`long` 另需 psutil。`web` 的 [WASM 和 Playwright 环境](WEB.md)需准备本地引擎，`--require-gpu chromium` 要求真实 GPU。无适配器时可以省略此参数复测基础路径。
- `references` 可加 `--plugins "$PLUGIN_DIR"` 选择已有 [Stim 和 Aer 工具](QUANTUM_PLUGINS.md)，数值对照需 NumPy、PyTorch 和 ONNX Runtime。`scale` 包括百万行压力测试。`quality` 的 `REFERENCE` 指向基线自举编译器，使用[已校准门限](QUALITY04.md)。`kernel` 使用 QEMU、交叉 Clang 与 `ZIG` 可执行文件。`linux` 的 `GUESTS` 目录准备见 [Linux 客户机](TASKS04.md#离线-linux-客户机)。
- 本地打包用 [macOS 脚本](../scripts/package.py)和 [Windows 脚本](../scripts/package_windows.py)。矩阵中 `VK_INCLUDE` 为 Vulkan 头文件目录，`VK_WIN_LIB` 为匹配 x64 的导入库，`PROVIDER` 为目标平台计算提供方。Windows 的 `Test-Native.ps1` 在解压目录运行，指定可用的 Clang、Python 和独立结果目录。

网页收集工具随验收代码提供。当前源码的 `web` 分组成功时会在当次输出的 `offline/index.html` 写入对应版本与提交号。要从一份已完成的同版本运行记录重新生成，不需要再启动浏览器。将 `WEB_RUN` 设为含 `run.json` 的 `web-*` 路径。

```sh
python3 -B scripts/engineering04_web.py "$WEB_RUN" "$OUT/offline-replay"
(cd "$OUT/offline-replay" && shasum -a 256 -c SHA256SUMS)
```

本机完整 macOS 包使用独立目录的 LLVM 和 LLD 23.1.8、Vulkan 头文件、glslc 和 MoltenVK。将 `LLVM_ROOT` 和 `LLD_ROOT` 设为匹配的完整工具链前缀，`OUT` 设为工作卷上的新目录。选择其他兼容 SDK 见[工具链矩阵](LLVM_MATRIX.md)。基础开发工具可走 CPU 入口。

```sh
export LLVM_SYS_231_PREFIX="$LLVM_ROOT" AETHER_LLVM_PREFIX="$LLVM_ROOT" AETHER_LLVM_VERSION=23.1.8
export PATH="$LLVM_ROOT/bin:$LLD_ROOT/bin:$PATH" CC="$PWD/scripts/aether-cc"
export SDKROOT="$(xcrun --sdk macosx --show-sdk-path)"
python3 -B scripts/package.py --output "$OUT/aether-0.4.1-macos-arm64" \
  --work-dir "$OUT/mac-receipts" --bundle-macos-runtime --bundle-vulkan \
  --llvm-feature llvm23 --bundle-clang --lld-prefix "$LLD_ROOT" \
  --bundle-graphics --bundle-composite --bundle-systems --bundle-surface \
  --vulkan-include "$(brew --prefix vulkan-headers)/include" \
  --vulkan-library "$(brew --prefix molten-vk)/lib/libMoltenVK.dylib"
```

## 迁移与证据

保留旧的 `.ath`、`.aeth`、JXZ 精确版本、普通包、ANM1 和已发行资产入口。请选择同一源码版本的工具、标准库与工作区。旧证明请重新生成，当前证书格式为 `zone-3`。旧自举资源预算可用 `--max-modules 256 --max-depth 64 --source-mib 32 --arena-mib 512` 复现。默认值改为 4096、256、64 MiB 与 768 MiB。局部资源组可以逐字段移出和补回，禁止把整个组当作值传给另一个函数，缺字段、重复或多余字段报告 `E2405`。

[自举和目标](BOOTSTRAP.md) · [语言与资源](LANGUAGE04.md) · [内存与异步](ASYNC04.md) · [契约](VERIFY.md) · [JXZ](../jxz/README.md) · [编辑器](EDITOR04.md) · [优化](PROFILE04.md) · [任务](TASK_COMPUTE04.md) · [服务](TASKS04.md) · [张量](TENSOR04.md) · [网络与训练](LEARNING04.md) · [量子模拟](QUANTUM04.md) · [通信教学](BB84.md) · [工作台](PLAYGROUND04.md)

[起点](results/engineering04/baseline.json) · [起点矩阵](results/engineering04/baseline-matrix.json) · [候选矩阵](results/engineering04/matrix.json) · [各组原始数据和摘要](results/engineering04/catalog.json) · [性能对照](results/engineering04/metrics.md)。每份文件为单独 gzip 压缩的 UTF-8 JSON，目录保留压缩前后摘要。复算只核对记录的一致性。检出对应提交才能复测该轮二进制。
