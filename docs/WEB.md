# AetherLang · 在浏览器本机运行

0.3.3 桌面 SDK 和网页包沿用下方的安装与嵌入示例。`0.4.0-dev` 源码须配合同版本的自举编译器、标准库和 Web 打包脚本。请将两个版本的站点放在不同目录。

**离线体验**　从构建产物里双击 `offline/mote.html`。选「月兔」或「星鳐」，固定相机，拖动旋转角。冻结模拟后，几何仍会绘制，步数与 ⟨Z⟩ 停住。`offline/lab.html` 可改线路、运行、保存和恢复。`offline/fit.html` 用五个点做拟合。这三个文件都能单独拷走。

**网页分发**　把 `public/` 里的全部文件按原目录结构放到站点的 `/aether/0.3.3/`。入口为该路径下的 `index.html`，也可以只复制一个完整子目录。访客只需要支持下表基线的浏览器。目录版要通过静态 HTTP(S) 访问，直接打开多文件版 `index.html` 可能被浏览器的本地文件策略拦截。计算在访客自己的 Worker 内完成，无需 Python、LLVM、AetherLang、账号、API、插件或后端服务。

## 0.4 开发版的独立离线示例

下面三页分别从源码构建。`scripts/build_web.sh bundle` 仍只生成 Fit、Lab 和 Mote 三个应用。

| 单文件 | 用途和限制 |
|---|---|
| [playground04.html](PLAYGROUND04.md#从源码构建) | 编辑多文件 Core 纯函数或单文件参数量子核。每个请求限 8,192 个 UTF-8 字节，量子核最多 22 线 |
| [compare.html](LEARNING04.md#离线比较页) | 用单线程标量 WASM 比较公开的经典和混合模型。可选的本机解密测试不读取原生 CMS 包 |
| [bb84.html](BB84.md#离线教学页) | 查看 BB84 选基和误码汇总。教学模拟不生成密钥，也不接入通信设备 |

## 在 FallenStar.studio 嵌入

文件和页面放在同一站点时直接粘贴下方代码。将 `mote/` 换成 `lab/` 或 `fit/` 即可切换应用。页面可并排放多个实例。参见[独立 HTML](../examples/web/embed.html)。

```html
<iframe title="Mote 量子形态" src="/aether/0.3.3/mote/"
        width="100%" height="820" loading="lazy"
        referrerpolicy="no-referrer" allow="webgpu"></iframe>
```

- 目录版使用相对路径。SDK 的 `manifest` 指向清单，`root` 可显式指定实际资源目录的 URL，以斜杠结尾。Worker 入口须与**运行它的页面**同源。另一域名可嵌入整个 iframe，需双方允许嵌入。仅给某个文件加 CORS 头不能解除 Worker 同源限制。禁止把清单或入口地址交给不可信输入决定。
- `.mjs` 和 `.js` 返回 `text/javascript`，`.wasm` 返回 `application/wasm`，`.json` 返回 `application/json`，`.wgsl` 可用 `text/plain`。正确 MIME 启用[流式实例化](https://developer.mozilla.org/en-US/docs/WebAssembly/Reference/JavaScript_interface/instantiateStreaming_static)，错误的 WASM MIME 回退到字节加载。不要让缺失文件返回站点首页。
- 已测试的目录版 [CSP](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/script-src) 为 `default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'`。离线 HTML 自带脚本、样式与 Blob Worker。严格策略的站点建议用目录版，单文件上网需为内联资源配置对应哈希或 nonce 并允许 `worker-src blob:`。
- 一次替换完整版本目录。需要长缓存时为每次变化分配新路径，入口可短缓存。清单和 `SHA256SUMS` 用于部署前核对，没有在线签名认证。静态包没有遥测、外部 CDN 或私钥，WASM、着色器及页面逻辑都可被读取。不要上传 `native/`、测试证书或工作区。
- 普通 HTTP 可运行 CPU 路径。[WebGPU](https://www.w3.org/TR/webgpu/) 需要安全上下文、可用的 Worker 适配器和通过自检的设备。生产站使用 HTTPS，开发可用本机回环地址。多 Worker 分批无共享内存，无须 COOP/COEP 或 [SharedArrayBuffer](https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/SharedArrayBuffer)。

## 用已安装的桌面 SDK 构建

在 macOS、Linux 或 Windows 安装 0.3.3 桌面包。开发机另备 Python 3、带 wasm32 的 Clang 和 wasm-ld。默认使用同一 SDK 中的自举编译器，可用 WEB_COMPILER 明确覆盖。以下命令适用于把安装目录加入 PATH 的 POSIX 用户。Windows 在解压目录内使用 .\aether-web.cmd，示例目录就在包内。访客无需这些工具。

~~~sh
kit="$HOME/.aetherlang/bin"
src="$kit/examples/web"
aether-web --version
aether-web "$src/fit.aeth" --ui "$src/fit" --out-dir fit-site --single-file -o fit.html
aether-web "$src/lab.aeth" --ui "$src/lab" --profile quantum \
  --playground "$kit/src_aether/core/web_playground.aeth" --out-dir lab-site --single-file -o lab.html
~~~

两个 ZIP 分别包含 public 和 offline 目录中的文件。解压网页包后直接复制含 index.html 的目录内容。离线包解压后直接打开 HTML。

## 从干净检出构建

在 `0.4.0-dev` 源码根目录执行。复现 0.3.3 时请使用 `v0.3.3` 标签下的脚本和源码。以下使用 POSIX shell。准备仓库锁定的 Rust 1.100.0、宿主 C 工具链、Python 3、含 wasm32 目标的 Clang 和 `wasm-ld`。首次构建需可取得 Cargo.lock 的依赖。系统 Clang 可能没有 WebAssembly 目标。此前的 macOS arm64 构建使用 Homebrew LLVM 21 的 clang 和 LLD 23。可通过 `CC`、`AETHER_WEB_CC`、`AETHER_WEB_LD` 分别指定。只构建原生程序无需任何 Web 工具。

```sh
out="$(mktemp -d "$PWD/aether-web.XXXXXX")"
export CARGO_TARGET_DIR="$out/target" WEB_COMPILER="$out/aethc-native"
export AETHER_WEB_CC=clang AETHER_WEB_LD=wasm-ld
if test -x /opt/homebrew/opt/llvm@21/bin/clang; then
  export AETHER_WEB_CC=/opt/homebrew/opt/llvm@21/bin/clang
fi
"$AETHER_WEB_CC" --print-targets | grep wasm32
"$AETHER_WEB_LD" --version
unset AETHC_SEED
sh scripts/build_web.sh compiler "$WEB_COMPILER"
pkg="$out/AetherLang-web"
sh scripts/build_web.sh bundle "$pkg"
sh scripts/build_web.sh verify "$pkg"
sh scripts/build_web.sh preview "$pkg" 8000
```

打开 [本机预览](http://127.0.0.1:8000/)，按 Ctrl+C 停止服务后在同一终端继续。输出目录和目标文件必须是新路径。`verify` 核对每个文件、清单版本、摘要及多余文件。生成目录同时含三个页面、三份单文件、四个本机参考程序和 `bell.json`。

```sh
python3 scripts/aether-web.py examples/upgrade/panel_events.aeth --target web --out-dir "$out/panel"
python3 scripts/aether-web.py tests/web/fold.aeth --target web --scalar-only \
  --out-dir "$out/fold" --single-file -o "$out/fold.html"
python3 scripts/aether-web.py examples/web/lab.aeth --profile quantum \
  --ui examples/web/lab --playground src_aether/core/web_playground.aeth \
  --out-dir "$out/my-lab" --single-file -o "$out/my-lab.html"
python3 scripts/aether-web.py examples/web/lab.aeth --target native -o "$out/my-native"
"$out/my-native" "$pkg/bell.json" - "$out/bell.bin" -
```

`scripts/build_web.sh compiler` 先编译当前 Rust 种子，再由 `build_selfhost.py` 构建自举编译器。旧 0.3.1 种子处理本轮可递归调用图可能不收敛。0.3.2 用反向调用图传播新增效果，已有回归。自举编译器用 `build … --sysroot "$PWD" --backend c --target web --emit-c` 生成目标 C，Clang 编译 `wasm32-unknown-unknown`，LLD 链接。标量模块为 MVP，SIMD 单独编译。Rust、Clang 和链接器仍参与干净构建。原生 LLVM 和 C 的自举固定点分别回归，LLVM 直接输出 WASM 尚未接入此打包器。`--target native` 在该脚本中生成本机 C 参考。网页不加载本机二进制。

## 能力和接口

| 场景 | 支持范围与失败边界 |
|---|---|
| 浏览器基线 | 小端、ES2022、BigInt、结构化克隆、UTF-8、WebAssembly MVP、Dedicated Worker，目录版需模块 Worker。缺少 Worker 返回 `NO_WORKER`，受策略限制返回加载错误。基线不用 SIMD、线程、GPU 或跨源隔离 |
| 纯计算 | 无参数 `main()` 返回四字节退出值。数据应用导出 `aether_run`。支持结构体、切片、循环、分支、分配释放、Result、复数、张量与自动微分的可达子集。指针和 `usize` 为 32 位 |
| 显式宿主能力 | `host.files` 为只读字节数组集合。`host.clock.step` 乘逻辑 tick，`host.random` 开启可重放的伪随机数。`log/write/request/present` 收到提交后的事件和票号。文件写出、实际联网及显示行为由宿主实现。每次最多 256 个事件、合计 1 MiB |
| 原生边界 | 任意 FFI、文件系统、进程、套接字、设备驱动、厂商 SDK、裸机及物理 QPU 保留原生路径。仅从根入口追踪调用。EWEB01 给出不可用符号和可达链，EWEB02 检查导入签名，EWEB03 检查导出请求类型。未引用函数仍要符合语言语法和类型规则 |
| 独立宿主 | 同一 `scalar.wasm` 通过 AW1，按实际 imports 提供数学函数和十进制解析，不要求 WASI。随附 WAMR 例只接入这组示例所用导入，不提供任意浏览器能力 |
| 图形 | Mote 优先 WebGL 2，可退到 Canvas 2D。图形加速与量子计算设备分开显示。`?baseline&canvas` 可强制查看单线程标量及 2D 外观 |

### 在原生 HTML 中使用 SDK

将下面的代码保存到 `public/experiment.mjs`，在同一目录的 HTML 里加 `<script type="module" src="./experiment.mjs"></script>`。页面通过静态服务加载。下方独立创建实例，不依赖示例页面的全局状态。类型见 [aether.d.ts](../runtime/web/aether.d.ts)。

```js
import { createAether } from "./lab/aether.js";

const app = await createAether({
  manifest: new URL("./lab/manifest.json", import.meta.url),
  backend: "auto", threads: 2, timeout: 30000
});
const task = {
  version: 1, requires: "state", precision: 32, axis: 0, batch: 1,
  shots: 4096, seed: 731, output: "checkpoint",
  budget: 268435456, work: 536870912,
  program: {qubits: 2, gates: [{op:"h",q:[0]}, {op:"cx",q:[0,1]}]}
};
try {
  console.log(await app.inspect(task));
  const initial = await app.run("simulate", task);
  console.log(initial.p1, initial.counts, initial.metrics.selected);
  await app.step(task);
  const saved = app.snapshot();
  console.log((await app.observe(saved, task)).rows[0]);
  app.pause();
  app.resume();
  const changed = {...task, program: {qubits:2, gates:[{op:"x",q:[0]}]}};
  await app.step(changed);
  await app.restore(saved, task);
  console.log(app.diagnostics());
} finally {
  await app.dispose();
}
```

- `simulate` 独立运行。`step` 只接受 `output:"checkpoint"`，成功才替换状态并推进 tick。`snapshot()` 复制上一次提交，`observe` 不改它。`restore` 先校验魔数、长度、SHA-256、数值及任务兼容性，再提交。摘要只能发现损坏，不能证明来源。`pause` 取消在途工作并保留状态，`resume` 后可再次步进，空闲时可 `reset()`。
- 票据是附带 `id` 的 Promise。用 `const ticket = app.simulate(task)` 后可调用 `app.cancel(ticket.id)`，或传 `{signal: controller.signal}`，在 `await ticket` 处处理 `CANCELLED`。默认 1 个执行、4 个等待，超额返回 `BUSY`。超时覆盖排队。运行中取消将终止 Worker，过期结果不能提交。重复 `dispose()` 安全。
- `auto` 以可用精度、线路种类、工作量与采样、批量、缓存、读回、时延目标 `latencyMs`、预计复用次数 `reuse` 和内存余量选择。`app.probe()` 尝试设备，`app.calibrate()` 比较小线路和较大线路。强制 `scalar/simd/threads/webgpu` 时默认拒绝回退。显式 `allowFallback:true` 只允许可恢复的路径。执行结果含 `metrics.selected/reason/fallback`，可查 `app.diagnostics().last`。
- 强制 GPU 不会把 FP64 转为 FP32。适配器不可用、设备丢失或提交失败时，只有允许回退、无额外宿主授权的纯态任务能从已提交输入安全重算。数值故障、非法任务、外部副作用均不自动重放。`HOST_EFFECT` 表示回调在提交后抛出，`details.committed` 为真，需应用检查已投递事件。
- 可选组件用 `defineAetherElement()` 注册 `<aether-runtime manifest="./lab/manifest.json"></aether-runtime>`，在 `aether-ready` 的 `event.detail` 取得实例，`aether-error` 获取加载错误，移除元素时自动释放。每个实例有独立队列与预算。

### 普通程序与 AW1

已有的 [panel_events.aeth](../examples/upgrade/panel_events.aeth) 无需添加 Web 入口。静态服务打开上方构建的 `panel/`，点击运行，正常结束显示 `Exit code 0`。它验证面板事件、句柄和内存回收，不会绘制原生窗口。

[拟合](../examples/web/fit.aeth) 将五个点的设计矩阵送到张量库，用反向自动微分求梯度。对 `x = −2, −1, 0, 1, 2`，输入依次为五个 y 和整数步数 0–128。这个例子保留全部中间值，使用 [`ad_backward_retained`](MATH.md) 排除检查点重算带来的数学导入。标量和 SIMD 两个模块均可直接用空的导入表实例化。需要重算时应使用 `ad_backward`，按实际模块导入表提供数学函数。低层调用例子如下。

```js
import { createAether } from "./fit/aether.js";
const fit = await createAether({backend:"scalar"});
try {
  const r = await fit.call(Float64Array.of(-4.5,-2.5,-0.5,1.5,3.5,64));
  const [slope, bias, mse, steps] = new Float64Array(r.output.buffer);
  console.log(slope, bias, mse, steps);
} finally { await fit.dispose(); }
```

另一个[配置程序](../tests/web/config.aeth)用同一接口解析 UTF-8 TOML、保留超过 JS 安全整数范围的 i64、拼接字符串并回收内存。失败时验证原文档保留，长度超过 wasm32 表示范围时拒绝窄化。文件内容可直接通过 `app.call(text)` 提供，不需要宿主文件权限。低层 C 导入的字节数与 `strlen` 返回类型须用 `usize`，公共字符串长度仍为 u64。

数据程序使用 `#![no_main]`、`use web::*;` 和 `#[no_mangle] fn aether_run(r:*WebRequest)->i32`。对照 [WebRequest](../stdlib/web.aeth)、[宿主能力](../stdlib/web_host.aeth) 和 [ABI 实现](../runtime/web/abi.c)。AW1 的字节序为小端，UTF-8 字符串显式给字节数。传递 i64/u64 用 `DataView.getBigInt64(offset,true)` 或 `getBigUint64`，不要经 JS Number 丢掉高位。

1. `aw_abi() == 1`。`aw_init(1,budget)` 要求按 64 KiB 页对齐，2–512 MiB，SDK 默认 256 MiB。
2. `aw_begin(id,bytes,priorBytes,capacity)` 使用递增、非零 u32 票号，单次普通输入最多 1 MiB。`aw_input(id)`、`aw_prior(id)` 为 16 字节对齐的 wasm32 偏移。校验 `offset <= byteLength` 和 `length <= byteLength - offset`，可能扩容的调用返回后重新取得 `memory.buffer`。
3. `aw_execute(id,op,seed,tick,first,items)` 同步执行。成功时 `aw_output` 指向 `written` 字节结果，后跟 `saved` 字节检查点，分别由 `aw_written` 和 `aw_saved` 查询。非零状态不发布输出。401–408 依次为参数、预算、版本、不支持、损坏、数值、过期和已关闭，另有 JSON 和应用错误码。
4. 先复制再 `aw_release(id)`，应用不得保留或释放借用区。准备阶段可 `aw_cancel`，重复释放和旧票据返回过期。最后在空闲状态 `aw_close()`，`aw_live()` 应归零。主线程 SDK 负责异步调度，WASM 内的同步计算无法直接处理中断消息。
5. 参考程序参数为 `native/lab INPUT PRIOR_OR_- OUTPUT SAVE_OR_- [op seed tick first items capacity budget repeats]`。op 0 执行任务，1/2 为内部 GPU 计划与结果处理，3 查资源，4 验证恢复，5 只读观测。`tests/web/quantum.mjs` 验证原生与 Web 两个方向的检查点。

## 量子任务与编辑器

0.3.3 便携任务的量子线数上限为 22，`density` 最多 8 线。下表按 `0.4.0-dev` 源码说明。新增的 `mps-routed` 和扩展的 `density` 仅在 CPU 上运行。它们各自的上限不适用于实验台编辑器或原生插件。

[AWT1 样例](../examples/web/bell.json) 与上文 SDK 的 `task` 都是 UTF-8 JSON。`version:1` 的字段封闭，`requires` 指定数学方法，`backend` 由调用方选择。`program` 经过共享的 [portable → QISA](../stdlib/quantum_portable.aeth) 验证，禁止未知指令、悬空参数、重复键、越界线号和无界循环。程序最多 64 KiB、254 个门，通常为 1–22 根量子线。显式路由的 MPS 可到 31 线，单行 1–1,048,576 shots，1–1,024 个批次，总 shots 不超过 16,777,216。`budget` 和 `work` 最大各 536,870,912，实际还受实例和设备约束。这里给出本版便携格式的界限，原生后端有各自的限制。

| requires | WASM 与原生参考 | WebGPU / 并发 |
|---|---|---|
| `state` | FP32/FP64。H、X、Y、Z、RX、RY、RZ、CX、CZ、SWAP。支持 summary、amplitudes、checkpoint | [WGSL](../runtime/web/statevector.wgsl) 计算 FP32 初始化、门和分组归约，WASM 核对结果并执行采样。多 Worker 仅拆分独立的 summary 批次，可配合 SIMD |
| `feedback` | `mz` 写经典 bit、`when:[bit,value]` 条件执行、reset、直方图，见[条件程序](../examples/math/native.json)中的 program | 仅 CPU，按原顺序逐次执行 |
| `stabilizer`、`sparse`、`mps` | 共享 VQPU 采样，回归覆盖 Bell 相关性和不支持的稳定子线路拒绝，算子集由对应后端决定 | 仅 CPU，受便携任务的保守预算和各自容量限制 |
| [`mps-routed`](../examples/web/routed-bell.json) | 要求正整数 `bond`。逻辑线经相邻 SWAP 重排，读出和反馈继续使用原来的线号。只做精确分解，超出键维或池预算即拒绝 | 仅 CPU，逐轨迹独立，模式号 8。原 `mps` 仍走相邻门接口 |
| `density` | 由预算约束，当前最高 10 线。必填 `noise`，最多 128 个通道。例 `[{"name":"amplitude_damping","q":0,"probability":0.5}]`。返回对角概率 | 仅 CPU，输出精确方法的数值结果，不进行直方图抽样 |

开发版先调用 `app.inspect(task)` 查看开销。路由请求的 `stateBytes` 为单份链与分解工作区的上界，`peak` 还含试算链、重排轨迹、谱、直方图与宿主余量。密度请求的 `stateBytes` 是状态和工作矩阵总和 `32 × 4^n` 字节。0.4 同时把正性校验最多 `(d−1)d(2d−1)/6` 次矩阵元素更新计入 `work`，其中 `d=2^n`。迁移时若旧请求把工作量卡在下限，先在最大允许值下查询，再按返回的 `work` 设限。实际内存用量另见 `metrics.wasmPeak`，未包含整个浏览器进程。

[三浏览器测试](../tests/playground04/browser.cjs)在无 WebGPU 的标量实例中执行跨第 0 与第 30 线的 Bell 对和 10 线振幅阻尼。前者 256 次得到 `[121,0,0,135]`，只需要键维 2。后者逐项核对 1024 个概率。两次任务结束时活动字节都为零。这个例子不需要申请 31 线稠密向量。

除 `state` 外，统一要求 `precision:64, batch:1, axis:0, output:"summary"`。直方图程序填写 `program.bits`（1–16）。未提供通用物理连续测量流。`observe` 是对相邻时间步的非破坏性状态读取，返回 x、y、z、纯度与联合概率，所选线在前，配对线为最高位，选中最高位时配对线为 0。单量子位对自身取联合分布。

- 基序索引的第 q 位对应第 q 根线，q0 最低。受控门 `q:[control,target]`。角度为弧度，或引用 `program.parameters` 的有限数值。参数名为 p 加 1–3 位数字，最多 256 项，不能有闲置参数。每个经典位必须恰好写入一次，条件仅能读取此前已测量的位。无先前状态时，批次全局下标 i 从基态 `|i mod 2^n⟩` 开始，单实例从全零开始。完整振幅按批次、基序、实部/虚部交错输出。范数为模方和，⟨Z⟩ 为 P0−P1。比较振幅时保留实际相位，受控操作中的相对相位可观测。
- `state` 的 counts 从概率分布生成，不坍缩保存的态。逻辑步密钥为 `seed ^ vq_random(0,0) ^ vq_random(0,tick)`，第 i 行第 j 次抽样用计数器 `i*shots+j`。拆分批次仍用全局下标。`mz` 则执行实际测量并影响后续条件门，沿用 VQPU 指令顺序和各轨迹随机流。绘制、只读观测和取消不推进已提交的抽样时钟。
- AWT1 定义程序。AWP1 是内部执行计划，GPU 路径使用 64 字节头与每门 48 字节的算子记录，应用交换任务时使用 AWT1。Mote 日志记录模型版本、精度、种子、步长、总步数和按步变化的 drive。AVS1 保存可继续计算的稠密态，32 字节头由八个小端 u32 构成（魔数、版本、线数、批量、精度、种子、下一 tick、振幅字节数），随后为振幅和覆盖头与振幅的 32 字节 SHA-256。没有指针和驱动句柄。恢复时核验维度、种子、精度、时钟、摘要和归一性。
- R = `batch × 2^n × precision/4` 字节。16q、22q 单行 FP32 仅振幅为 512 KiB、32 MiB，FP64 翻倍。预留 `8 MiB + 64×任务字节数 + 32768×batch`，按 summary / amplitudes / checkpoint 在 CPU 额外计 1R / 3R / 6R，GPU 计 2R / 6R / 8R，每个额外 Worker 再预留 8 MiB。22q FP32 GPU 检查点超出默认 256 MiB 时要显式增配或改走可承受的 CPU 路径。超限拒绝，不截断线路。`inspect` 可在执行前查询。此为任务预算，浏览器、GPU 驱动、渲染和多实例占用仍需另留空间。
- [实验台](../examples/web/lab) 的解析对照来自 Aether 的 `(1−sin(θ)cos(φ))/2`，适用于面板预设的 RY、RZ、H 和可选扇出。导入任意程序时不套用这一答案。可保存 JSON 任务和 AVS1，调整种子、采样数或选择相同精度的 CPU/GPU 对照。
- 浏览器内编辑器按需在单独 Worker 中加载 [Core 前端](../src_aether/core/web_playground.aeth)，复用词法、解析、设备检查、QISA 降低和验证。示例可直接粘入实验台。

```text
fn kernel() {
    let q:QReg = qreg(2);
    init(q);
    h(q[0]);
    cx(q[0], q[1]);
    suspend();
    reset(q);
    qfree(q);
}
```

实验台保留直接传入无参数内核的入口，编译到 `suspend()` 前的酉线路，之后仅允许清理。输出为可检查、可导出的便携任务。0.4 开发树另有[Core 工作台](PLAYGROUND04.md)，支持经典纯函数、带角度参数的单个量子核和多文件显式导入。每次请求最多 8,192 字节，编译 Worker 预算最多 32 MiB、5 秒，禁用可选宿主授权。源码留在本机。普通应用可省略 `--playground` 以排除编译器。带编辑器的目录版首次使用时才加载 `playground.wasm`，单文件版预先内嵌。

v0.3.2 发布后加入源码树的[独立开发台](../tools/web-studio/README.md)还可以把普通 Core 和 Script 源码在浏览器内编译、链接到 AW1 标量模块并执行。开发台按需加载自举前端与 Clang，使用独立静态目录。v0.3.2 的网页 ZIP 和三个离线页面保持原有大小。

### Mote 的同步与渲染

[模型](../examples/web/mote.aeth) 由输入编排 3q、6 门的每步演化，默认 FP64，每秒 12 步。Aether 的姿态函数把 ⟨Z⟩ 映射到半径 `0.40−0.10×⟨Z⟩`、色彩和姿态。WebGL 2 负责网格、材质、光照和插值，Canvas 2D 为兼容路径。流滴、月兔和星鳐共享模型。冻结只停止模拟，暂停停止两者。低功耗降低绘制频率与装饰密度，隐藏或静置 45 秒后休眠，前台与输入事件可唤醒。

从 `./mote/motion.mjs` 导入 `createMotion`，传入从 Mote 清单创建的 SDK 实例和 `decodeKernel`。每步依次 `await motion.advance(0.63)`。用 `motion.log()` 重放从全零起步的输入，用 `motion.checkpoint()` 和 `await peer.synchronize(checkpoint)` 从权威状态校正。比较同一 tick 的观测和检查点，不能仅凭相同种子推出跨设备一致性。相机输入不进入模拟日志。

## 可复现验收

继续使用构建时的 `pkg`、`out`、`WEB_COMPILER`。测试用 Node、Playwright、TypeScript，实测 Node 26.10.0。浏览器装到独立目录，已有缓存可复用。Linux 还需要 Playwright 的系统依赖。`MINIMAL=1` 是[主线 CI](../.github/workflows/ci.yml)中的无 GPU 项，安装 Chromium 即可。该项只在测试浏览器中把 `aether-plain.test` 解析到回环地址，断言普通 HTTP 页的 `isSecureContext` 为假。完整测试默认遍历三个引擎。

```sh
export PWROOT="$out/tools" PLAYWRIGHT_BROWSERS_PATH="$out/browsers"
export FIREFOX_TEST_HOME="$out/firefox-home"
mkdir -p "$PWROOT" "$FIREFOX_TEST_HOME" "$out/tls"
npm install --prefix "$PWROOT" --no-save playwright@1.66.0 typescript@5.9.3
"$PWROOT/node_modules/.bin/playwright" install chromium firefox webkit
MINIMAL=1 sh scripts/test_web.sh "$pkg" "$out/ci"

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
  -keyout "$out/tls/key.pem" -out "$out/tls/cert.pem"
WEB_TEST_TLS="$out/tls" REQUIRE_GPU=chromium,webkit \
  sh scripts/test_web.sh "$pkg" "$out/full"
ENGINES=chromium,webkit node tests/web/vectors.cjs "$pkg" "$out/vectors.json"
GRID=6,8,10,11,12,13,14,15,16,17,18,20,22 ENGINES=chromium \
  node tests/web/perf.cjs "$pkg" "$out/perf.json"
node tests/web/soak.cjs "$pkg/public/mote" "$out/soak.json" 1800
sh scripts/build_web.sh verify "$pkg"
```

`REQUIRE_GPU` 是硬件断言，按实际有适配器的引擎设置。无 GPU 的机器去掉该变量，向量测试设 `VECTOR_BACKENDS=scalar,simd`，性能测试设 `CPU_ONLY=1`。分别记录 CPU 与硬件结果。长测用独立 Chromium 用户目录，测试前台页、后台页和实际标签切换，需要图形会话。以最终 `complete`、`sameProcess`、`sameNavigation` 判定，`.partial` 仅供查看进度。测试 HTTPS 使用本机临时证书，浏览器测试上下文忽略证书错误。

**可选原生回归与嵌入**　LLVM 21 和对应平台库可用时，执行下列回归。macOS 嵌入测试需在另一个终端维持 `preview` 服务。

```sh
cargo test --release --locked --no-default-features
sh scripts/build.sh llvm
AETHC_SEED="$CARGO_TARGET_DIR/release/aethc" sh tests/native_math.sh full "$out/native-check"
clang -fobjc-arc -framework AppKit -framework WebKit tests/web/embedded.m -o "$out/wk"
"$out/wk" http://127.0.0.1:8000/ "$pkg/offline"
```

完整原生 C 流程可用 `sh scripts/test.sh c`。配置程序对应的标准库检查还可独立运行 `python3 tests/runtime_foundation.py --compiler "$CARGO_TARGET_DIR/release/aethc" --work-dir "$out/config-runtime" --backends c llvm` 和 `python3 tests/legacy_runtime.py --compiler "$CARGO_TARGET_DIR/release/aethc" --work-dir "$out/config-toml" --backends c llvm --only toml_consumer injected`，编译器沿用上面的 LLVM 种子。

**可选独立宿主**　设置 `WAMR_ROOT_DIR` 为本地 [WAMR 2.4.6](https://github.com/wasm-micro-runtime/wasm-micro-runtime/releases/tag/WAMR-2.4.6) 源码根目录。验证使用 `0fa421193212b3fb45c7f59ec53662cc2851fcc7` 的解释器，不启用 JIT、WASI 或 SIMD。

```sh
cmake -S tests/web/standalone -B "$out/host" -G Ninja \
  -DWAMR_ROOT_DIR="$WAMR_ROOT_DIR" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_POLICY_VERSION_MINIMUM=3.5
cmake --build "$out/host" --parallel 3
node tests/web/standalone/fixtures.cjs prepare "$pkg" "$out/cases"
ln -s "$pkg/public" "$out/cases/public"
ln -s "$out/host/aw1-host" "$out/cases/aw1-host"
(cd "$out/cases" && sh inputs/run.sh)
node tests/web/standalone/fixtures.cjs check "$pkg" "$out/cases"
```

在已支持 Rosetta 的 Apple 芯片 Mac 上验证 x86-64 解释器时，给 CMake 增加 `-DCMAKE_OSX_ARCHITECTURES=x86_64 -DWAMR_BUILD_TARGET=X86_64`，用独立的构建和 cases 目录。该验证覆盖翻译执行。

Android arm64 另用新的构建目录，加 `-DCMAKE_TOOLCHAIN_FILE="$NDK/build/cmake/android.toolchain.cmake" -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-31`。从 `prepare` 开始用新的 cases 目录。只把实际的 `public/`、`inputs/` 和设备版 `aw1-host` 送到设备同一空目录。核对清单后在设备执行 `sh inputs/run.sh`，仅将 `results/` 取回对应 cases 目录，再在宿主执行 `check`。二进制参考答案始终留在宿主。

**补充真机步骤**　用同包清单核对版本，先访问 `/fit/?baseline`、`/lab/?baseline`、`/mote/?baseline&canvas`，再用默认模式和单文件。改一个样本，导入 Bell 任务，核对 P1≈0.5 与 P01、P10≈0，切换可用设备并恢复检查点。触摸切换形态、旋转屏幕、切后台再回来、静置 45 秒后唤醒。记录操作系统、浏览器版本、实际 selected、错误、步数和内存。Safari 用手工步骤或已授权的 [WebDriver](https://developer.apple.com/documentation/webkit/testing-with-webdriver-in-safari)。保留原包摘要，另记任何重编的本机参考。

## 0.3.2 发行包复测 · 2026-12-17

网页清单总摘要为 66ffb5396a4ca9ee9d0c12592697f6f4a626a958967be4606a898e43678ea8df（包含 macOS 参考程序的完整目录）。个别双显卡环境首次请求适配器返回空值，现只在取得设备前重试一次。明确拒绝、运行失败或已提交工作不重试。七个 WASM 与首轮相同。

[正式包回读与设备实测](results/web-release-0.3.2.json) 对应 [v0.3.2](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.2) 的 `e90c481`。匿名下载 10 个附件共 170,347,456 字节，逐字节核对一致。站点 ZIP 为 281,783 字节，包含 41 份应用文件，离线 ZIP 为 333,138 字节，包含 3 份 HTML。下表为相同网页内容的复测。

| 环境 | 实际路径与结果 |
|---|---|
| M4 Mac mini | Chromium 160、Firefox 162、WebKit 27.2 共 36 项界面检查，SDK 各 65、46、65 项。Firefox 未取得 GPU 适配器。另在实际 Safari 27.2 验证 41 份文件、三个应用的基线和默认模式、标量、SIMD 与 WebGPU |
| M4 MacBook Air | Edge 159 执行 9 项界面、65 项 SDK、13 组向量，包含 Apple GPU |
| CachyOS | Chromium 160 分别指定 Radeon 和 NVIDIA Vulkan 驱动。每个适配器 65 项 SDK 和 13 组 GPU 向量。默认浏览器配置未取得 GPU 时可使用 CPU |
| Windows 11 | Edge 159 执行 9 项界面、65 项 SDK、13 组向量。浏览器使用 NVIDIA，原生 Vulkan 另在 Radeon 和 NVIDIA 上运行 |
| Galaxy Z Fold6 | Chrome 159 核对 41 份文件，Adreno 7xx 验证 6q、16q、22q 及 248 层 14q。另测触摸、横竖屏、冻结、后台暂停和唤醒。45 秒静置记录来自前一候选包，相关 Mote CPU 与界面代码相同 |

八组 WebGPU 的 22q 任务各提交一次。将 4,194,304 个 FP32 复振幅与独立原生 FP64 参考逐项比较，最大 L2 误差约为 1.6932×10⁻⁷。每组计数均为 16,189 和 195。30 分钟同进程混合回归完成 439 轮创建、取消、恢复和释放，包含 220 轮 GPU 和 30 次标签切换。另有 9 组原生 Metal、Vulkan、CUDA 设备测试，每组 264 项通过。iOS 没有取得实机。Android 原生包只做交叉构建和文件、段对齐检查。下文保留首轮数据和当时的可用设备范围。

## 首轮实测 · 2026-12-17

[机器可读记录](results/web-0.3.2.json) 包含 50 个文件的 SHA-256、界面和故障测试、全向量误差、重放、性能与资源趋势。工作分支从 `c1c95bd` 起步，当时 `--target web` 返回 E9000。验收包来自 `e77c034`，总清单摘要 `3c41b66122b3048b88c14a53e2059b3472c3147ed7a8fd2f0af66838232a86c4`。从 `8b6b480` 干净检出重建，41 个静态文件、3 份离线页、4 个参考程序逐字节一致。构建记录中的编译器摘要随构建环境变化，整包清单相应变化。在 `4f08b93`（包括 `f82f4d3` 的视口和浮点修正）从空构建目录再次自举，48 个文件依然一致，无 GPU 最小回归通过。额外回归区分了不可达文件操作、实际调用、存活声明互斥和跨模块定义类型不符。

| 环境 | 同包证据 |
|---|---|
| M4，16 GiB，macOS 27.2 | Chromium 160.0.8195.19、Firefox 162.0、WebKit 27.2。各 3 个页面 × 回环 HTTP 基线、断网 file 基线、断网 file 默认、本机 HTTPS 默认，共 36 项。没有跨源隔离，外部请求为零。另测 iframe、多实例和断开重建 |
| 普通 HTTP | `751470e` 最小 CI 在本机 Chromium 实测，三页和 iframe 均通过。三页均处于非安全上下文、无跨源隔离，使用标量。另从静态 ZIP 解压到 `/aether/0.3.2/`，在 390 像素宽窗口测试上方嵌入片段、月兔形态和编辑器 H、CX 示例 |
| 加速与故障 | 三者的两 Worker 批处理通过。SDK 各 65、46、65 项。Chromium 和 WebKit 为 Apple 非回退适配器，Firefox 报 NO_GPU。拆分与合并的 Bell 结果一致，提交从 5 次降到 1 次。覆盖拒绝适配器、错误 MIME、编译和预算失败、取消、超时、部分提交、真实 device.destroy 后的丢失回调、数值故障与回收 |
| Mac 嵌入 | 独立 macOS WKWebView 各打开 3 个 HTTP 与 3 个离线页面，可见且输入能改变结果。Safari 未启用远程自动化，未改设置 |
| Fold6，Android API 37 | 设备上 41 个 public 文件全部核对，WAMR CPU 运行 11 个样本，与 Mac 本机参考逐字节一致。22q FP32 摘要单次 3,220.446 ms，RSS 38,268,928 字节，P1 相对 FP64 的绝对误差 2.00×10⁻⁹。96 MiB 预算的 22q FP64 全向量返回 402 且零输出。Mac 的 arm64 与经 Rosetta 翻译的 x86-64 解释器也分别通过 11 项，未在实体 x86 电脑上运行 |
| 范围之外 | 手机锁屏，未取得真机浏览器、触摸和 Adreno WebGPU 验收。桌面仿真触控与切换尺寸仅为布局回归。Windows、CachyOS、另一台 Mac 本轮未连通。Safari、iOS、公开 HTTPS 站点均未实测 |
| 原生 | Rust 无默认特性测试 248 项。C / LLVM 自举固定点、16 组拟合、102 个等价性样本（含预期反例和证据不足）、60 个调度场景。原生 CPU 2,048 轮、6,144 个完成、2,048 个取消、2,047 次恢复、零重复。Apple M4 Metal 与 Vulkan 跑到 22q，8 个 PTX 内核仅生成，未跑 CUDA |

### 原生兼容回归

- 从 `8b6b480` 独立检出执行 `sh scripts/test.sh c` 成功，耗时 998.70 秒。包括 Core 自举 144 项、LLVM 自举 123 项、自举 JXZ 42 项、自举 async 284 项、资源所有权 287 项，以及 MCP 和包管理回归。
- 随后对字符串和 TOML 修改做 C、LLVM 定向回归，覆盖 46 条运行时记录和 22 条 TOML、分配失败注入及内存检查记录。`fixed_step`、`panel_events`、`boundaries`、`damage_region` 四份现有源码分别跑通原生、标量与 SIMD。另测 `nextafter` 的 17 个边界，包括正负零、次正规数与无穷。
- 原生套件首次精简调试信息时，macOS 的 `rust-objcopy` 找不到 Rust 自带的 LLVM 动态库。`4f08b93` 将动态库搜索路径限定在 Cargo 子进程内。用空缓存重测精简调试信息和构建入口，未再出现该警告。原有 Rust 未使用代码和自举 C 内建函数重声明警告仍可见。后续定向回归和干净 Web 构建未重跑整个原生套件。

### 体积和首屏

单位为字节，斜杠后是对各文件分别 gzip -9 再求和。首个结果为 Chromium 单次本机实测，包含导航和 UI 初始化，非公网下载预测。共用入口和嵌入页计入整个 public 的 686,279 / 270,802 字节。目录可以缓存与按需加载每个模块，单文件改动后需整体替换。

| 应用 | 目录 | 单文件 | 标量 WASM | 本机参考 | HTTP 标量 / file 默认，ms |
|---|---:|---:|---:|---:|---:|
| Fit | 90,397 / 36,014 | 104,777 / 38,559 | 15,043 | 34,688 | 76 / 53 |
| Lab | 331,711 / 127,454 | 416,584 / 159,928 | 78,541 | 101,936 | 66 / 56 |
| Mote | 261,023 / 105,532 | 320,216 / 129,630 | 79,462 | 101,944 | 87 / 56 |

Fit 不含量子内核和编译器。分开抓取 Lab 标量模块时，回环下载 2.1 ms、编译 0.5 ms、链接和初始化 0.3 ms。普通流式实例化存在重叠，不能把这些阶段与首屏机械相加。首次创建标量实例 9.8 ms，auto 独立校准 29.6 ms，均为单次测量，缓存可能已热。

### 计算性能、差分和长测

M4 Chromium，FP32、单次 16,384 shots、线路 n+7 门。交替使用 RX/RY，使所有振幅非零，再加高位旋转、双向远距 CX、CZ、SWAP 和干涉。校准另用 6q 与 18q 线路。下面为稳态毫秒。原生列为入口 p50，浏览器列为调用至返回的 p50 / p95，含 Worker 往返。原生不含文件和进程启动。先记录每种负载第一次调用，再取 31 个样本，20q 取 13 个，22q 取 9 个。小于计时分辨率的阶段可显示为零。

| q | 原生 | 标量 | SIMD | WebGPU | auto 选择和时间 |
|---:|---:|---:|---:|---:|---|
| 6 | 0.014 | 0.1 / 0.3 | 0.1 / 0.2 | 0.8 / 1.3 | SIMD 0.1 / 0.2 |
| 8 | 0.019 | 0.1 / 0.1 | 0.1 / 0.2 | 0.5 / 0.6 | SIMD 0.1 / 0.1 |
| 10 | 0.027 | 0.1 / 0.2 | 0.1 / 0.2 | 0.5 / 0.6 | SIMD 0.1 / 0.2 |
| 12 | 0.072 | 0.1 / 0.2 | 0.1 / 0.2 | 0.5 / 0.6 | SIMD 0.1 / 0.2 |
| 14 | 0.274 | 0.4 / 0.5 | 0.3 / 0.4 | 0.5 / 0.7 | SIMD 0.3 / 0.4 |
| 15 | 0.557 | 0.6 / 0.8 | 0.7 / 0.8 | 0.5 / 0.6 | GPU 0.5 / 0.7 |
| 16 | 1.155 | 1.3 / 1.5 | 1.2 / 1.4 | 0.5 / 0.7 | GPU 0.6 / 0.7 |
| 18 | 5.005 | 5.3 / 5.8 | 5.3 / 5.5 | 0.7 / 0.9 | GPU 0.7 / 0.9 |
| 20 | 21.940 | 23.1 / 23.2 | 22.8 / 23.4 | 3.8 / 4.6 | GPU 4.1 / 4.6 |
| 22 | 96.742 | 100.8 / 101.2 | 100.4 / 101.4 | 20.6 / 21.0 | GPU 20.6 / 20.9 |

- 首次显出 GPU 优势的位置在单行 15q、8 行 13q 附近，仅适用于这组实测。2×22q 时 SIMD、双 Worker 和 GPU 的 p50 各为 201.4、106.6、40.3 ms。这套 auto 估价不保证每次最优，例如 8×11q 双 Worker 为 0.2 ms，auto 选 SIMD 为 0.4 ms。
- 22q 单行 GPU 首次任务 22.1 ms，稳态约 48.94 态/秒。31 次 dispatch 合并为 1 次 submit。首次上传 8,880 字节，计划命中后上传 0，读回 8,192。排队至完成 p50 为 20.3 ms，映射 0.1 ms，提交与复制低于分辨率。这里测的是主机计时，包含驱动和同步。GPU 设备缓冲区共 33,579,696 字节，CPU 标量 WASM 高水位 34,679,120 字节，本机参考 RSS 峰值 35,553,280 字节。高水位属于实例，不能把已保留的页当成本次新增分配。
- 连续驻留另测 2 门 128 shots、每步取检查点，首步之后 16 个样本。16q 设备复用上步状态，仍需读回 528,384 字节保留可恢复副本，WebGPU 4.1 / 5.1 ms，标量 3.6 / 4.3 ms，SIMD 3.3 / 3.9 ms。仅需概率时优先 summary。
- 使用独立的原生 FP64 标量门实现，与浏览器标量、SIMD、WebGPU 的 FP32 全振幅逐一比对，不拟合全局相位、不事后归一化。22q 的 4,194,304 个复振幅全部非零。两种 GPU 浏览器均得最大单振幅误差 1.25×10⁻⁹、L2 误差 1.67×10⁻⁷、范数误差 1.63×10⁻⁷、P1 误差 2.01×10⁻⁹、⟨Z⟩ 误差 1.62×10⁻⁷，计数一致。14q 另测 32、64、128、248 门，全部路径最坏 L2 为 6.66×10⁻⁷。
- 各深度沿用相同判据。单振幅与归约误差各 ≤2×10⁻⁶，L2、范数、概率、⟨Z⟩ 各 ≤5×10⁻⁶，同流计数差 ≤2。单个二元抽样用 Hoeffding 界 `sqrt(log(2e6)/(2×shots))`，单项越界概率上界 10⁻⁶。独立解析回归覆盖 Bell、GHZ、逆、相位干涉、受控相位和相同末态但不同中途记录。
- Mote 普通与低功耗实测约 59.96、16.10 FPS，帧间隔 p50 / p95 各为 16.7 / 18.7、61.8 / 68.0 ms。两者模拟均约 11.94 Hz，暂停观察 1 秒为 0 帧、0 步。计算测试的 Chromium Long Tasks 观察器未记录到长任务。未取得可靠功耗数据。
- 独立实例回放每 16 步留摘要。三个引擎 FP64 各 192 步未测到 ⟨Z⟩ 漂移，两个 GPU 浏览器 FP32 各 48 步最大差 4.14×10⁻⁷。人为引入不同输入后用权威快照恢复，每组测 17 次，Chromium 的 FP64 / FP32 恢复 p95 分别为 0.2 / 0.3 ms，WebKit 为 1 / 1 ms，Firefox FP64 为 2 ms。数据来自同一台 Mac 的多实例。
- 同一 Chromium 进程与页面持续 1,800.014 秒，439 次临时创建全部销毁，取消、暂停、恢复各 439 次，878 次检查点，220 轮使用 GPU，49 次模拟部分提交故障。30 次实际标签页隐藏与恢复，29 次静置唤醒。最大范数误差 2.38×10⁻⁷。60 个采样点的进程组 RSS 首次 842,608 KiB、最高 901,952 KiB、最后 796,528 KiB。主任务 WASM 高水位 1,128,832 字节，设备活跃缓冲区最多 5 个。进程组 RSS 包含浏览器与渲染资源，不能用这次有限时长的结果保证长期无泄漏。
