# 浏览器里的 Core 工作台

[工作台](../examples/web/playground04/)可以在浏览器中编辑、检查和运行小型纯函数，也可以把带角度参数的单个量子核交给模拟器。打开页面后，先按“运行”看两文件示例的结果 `25`。把位置参数改为 `[5,12]` 得到 `169`。切到“参数线路”，拖动滑块可观察末线的概率随旋转角变化。`Ctrl / ⌘ + Enter` 运行，`Esc` 停止。报错后按“定位到源码”会打开出错文件。

## 从源码构建

在 0.4 开发树根目录使用匹配的自举编译器、Python 3、支持 wasm32 的 Clang 和 wasm-ld。工具路径和静态站点的 MIME、CSP 设置见 [Web 构建指南](WEB.md)。输出路径须为新路径。

```sh
export WEB_COMPILER="$(command -v aethc-native)"
out="$(mktemp -d)"
python3 -B scripts/aether-web.py examples/web/lab.aeth \
  --compiler "$WEB_COMPILER" --profile quantum \
  --ui examples/web/playground04 \
  --playground src_aether/core/web_playground.aeth \
  --out-dir "$out/site" --single-file -o "$out/playground04.html"
```

`playground04.html` 可以离线打开。目录版通过 HTTP(S) 提供，首次检查或运行才请求 `playground.wasm`，仅运行经典函数不会请求模拟器。单文件版已内嵌两类资源，按需启动各自的 Worker。普通应用省去 `--playground` 即可排除编译器。旧实验台的原始源码调用、无参量子核、`decodeKernel` 及 AW1 `op=0` 接口继续使用。内核契约会被明确拒绝，避免忽略约束。

## 编程接口

在目录版的同级 ES 模块中导入 [SDK](../runtime/web/aether.js)。旧调用可保留。需要参数或多个文件时，传入 [PlaygroundRequest](../runtime/web/aether.d.ts)，再用 `decodePlayground` 解码。请求包含下例的全部六项。`entry` 指定入口文件，`function` 指定其中声明的入口函数。

```js
import {createAether, decodePlayground} from "./aether.js";

const editor = await createAether({
  module: "playground", backend: "scalar", threads: 1, timeout: 5000
});
const request = {
  version: 1, entry: "main.aeth", function: "distance2", args: [3, 4], limit: 1000,
  files: [
    {path: "main.aeth", source:
      "use ops::square; fn distance2(x:f64,y:f64)->f64 { square(x)+square(y) }"},
    {path: "ops.aeth", source: "pub fn square(x:f64)->f64 { x*x }"}
  ]
};
try {
  const check = decodePlayground((await editor.call(request, {op: 2})).output);
  console.log(check.checkedOnly, check.value); // true, null
  const run = decodePlayground((await editor.call(request, {op: 1})).output);
  console.log(run.type, run.value); // f64, 25
} finally {
  await editor.dispose();
}
```

[请求入口](../src_aether/core/web_playground.aeth)复用 Core 的词法、语法和诊断。`op=2` 检查所有文件、函数、分支和入口参数，经典函数不求值。`op=1` 还会执行经典入口。`kind: "pure"` 返回类型、值、步数、模块数和函数数。检查阶段不执行除法、循环或递归，成功检查的程序仍可能触发运行时错误。两个操作对量子核均只生成 `kind: "kernel"` 的已验证 `program` 和门对应的源码行 `lines`。调用者可自行选择是否启动另一个应用实例执行 `simulate`。

- [虚拟文件系统](../src_aether/core/web_vfs.aeth)仅解析当前请求中的同级文件。文件名为 1 至 48 个 ASCII 字母、数字或下划线加 `.aeth`，首字符不能为数字。文件开头可以写 `use ops;` 后调用 `ops::square(x)`，也可写 `use ops::square as sq;` 后调用 `sq(x)`。只允许显式导入公开成员。重名、私有成员、缺失文件、通配符、循环和入口不可达文件均报错。没有磁盘查找、隐式标准库或跨请求缓存。
- [纯函数执行器](../src_aether/core/web_pure.aeth)对完整导入图执行 `semantic::boot_check`，限制检查前后的节点种类，按类型和声明绑定解释求值。支持显式类型的 `i32`、`f64`、`bool` 函数和局部变量、基本算术与比较、短路逻辑、数值转换、块、分支、`while`、`loop`、可降低为 i32 循环的区间和有限递归。整数运算检查 i32 范围，除零、越界转换、非有限结果会失败。不支持任意宿主调用、指针、外部函数、字符串、容器、泛型、闭包或用户提供的 JS、WASM。这里执行检查过的语法树，无需在页面中运行 Clang 或本机进程。
- `kernel` 是保留的量子入口，要求单文件中的一个 `fn kernel`。位置参数为不可变 f64 弧度，旋转角可使用字面量、参数或其相反数。沿用 [QISA 降低与验证](../src_aether/core/qisa_lower.aeth)，观察边界为 `suspend()`，此前为酉门，此后仅允许清理。工作台以 FP32 模拟并对末线抽样 4,096 次，种子为 731，显示实际后端。结果由 HTML 呈现。WebGPU 选项只影响模拟计算。

```aeth
fn kernel(theta:f64) {
    let q:QReg = qreg(2);
    init(q);
    ry(q[0], theta);
    cx(q[0], q[1]);
    suspend();
    reset(q);
    qfree(q);
}
```

## 限制与隔离

| 对象 | 上限或行为 |
|---|---|
| 工作区请求 | 整个 JSON 共 8,192 个 UTF-8 字节，含转义、文件名和参数。至多 8 文件、2,048 个词法单元、64 层分隔符嵌套、16 个位置参数。禁止 NUL |
| 经典执行 | 最多 64 个函数，每个最多 16 个参数。语法树深度限制 64，求值嵌套 160，调用 24 层，活动绑定 512 个。`limit` 为 1 至 100,000，每次进入求值节点消耗一步 |
| 编译 Worker | 单线程标量 WASM，AW1 预算至多 32 MiB，回复至多 64 KiB，单次调用超时至多 5 秒。禁用可选宿主权限。该预算不包含浏览器进程和页面的内存 |
| 模拟 Worker | 页面单独给出 160 MiB 预算和 536,870,912 的工作量上限。线路最多 22 线、254 门，实际仍需通过模拟器的精度、工作量及内存检查。经典步数设置不控制线路 |
| 生命周期 | `editor.cancel(ticket.id)` 或 `AbortSignal` 可取消。取消排队任务仅移出队列。取消活动任务或活动任务超时会终止对应 Worker。下一次请求重建实例。释放 Worker 后本页保留草稿，重新加载恢复示例 |

编译器 WASM 的唯一导入是十进制转换 `strtod`。输入只作为数据传送，应用不将其写入页面存储、拼接为脚本或发送给服务器。编辑器同源的宿主页仍能读取其表单，无法对宿主页隐藏源码。前端和模拟器分离，模拟设备丢失不会重置编译实例。

AW1 传输或请求格式错误直接拒绝调用。源码诊断由 `decodePlayground` 抛出，`details` 含 `path`、`line`、`column` 和 `diagnostic`。行、UTF-8 字节列从 1 开始。`COMPILE` 表示源码错误，`NUMERIC` 表示数值错误，`BUDGET` 表示资源上限。错误记录 `APE1`、经典结果 `APR1` 和线路 `AQI1` 的小端布局见[编码](../src_aether/core/web_playground.aeth)与[逐字节回归](../tests/playground04/protocol.mjs)。

## 验收

轻量测试使用原生 C 参考入口、LLVM 编译的常规 Core 程序和独立的 Python 期望值，不需要浏览器或 Web 工具链。完整测试增加直接 C 后端、WebAssembly 与 Node。`--browsers` 使用 [Playwright 环境](WEB.md)，检测到 `tsc` 时同时检查新旧 SDK 消费者。要求物理 GPU 的机器可指定 `--require-gpu chromium`。无 GPU 环境单独使用 `MINIMAL=1` 那一行。各次测试使用新的空目录。

```sh
python3 -B tests/playground04.py --compiler "$WEB_COMPILER" --work-dir "$out/cpu"
python3 -B tests/playground04.py --compiler "$WEB_COMPILER" --work-dir "$out/full" \
  --backends llvm c --web --browsers chromium firefox webkit --require-gpu chromium
MINIMAL=1 python3 -B tests/playground04.py --compiler "$WEB_COMPILER" \
  --work-dir "$out/nogpu" --web --browsers chromium
```

`playground04.json` 记录工具、源码指纹、命令、原始输入、诊断和结果。浏览器测试另存 `browser.json` 和截图。以下为 `de7c2ab` 时的 macOS arm64 开发构建记录，产物大小随前端和工具链变化。

| 范围 | 本次实测 |
|---|---|
| 原生与 Web | LLVM、C 各 32 个常规函数调用匹配独立参考。146 例工作区请求中，122 份回复与原生逐字节相同，24 例直接拒绝且错误码相同。合计 87 例预期拒绝。另通过 18 例旧编辑器测试、14 例损坏回复和 TypeScript 5.9.3 严格检查 |
| 线路 | 7 组角度使用标量 FP64 与 `sin²(θ/2)` 比较，最大绝对误差约 `1.11e-16`。页面另测 FP32 标量与 SIMD，显示 50%、0%、100% |
| 同一离线页 | Chromium 160、Firefox 162、WebKit 27.2 禁网且无跨源隔离，完成编辑、错误定位、取消、释放、重启与重载。桌面视口测试宽度为 320、390、768 和 1280 CSS 像素。没有进行实体移动设备测试 |
| 目录版 | 同源回环静态站点使用 CSP。三引擎分别通过 45、38、38 项隔离与故障断言。普通应用不含编译器。Chromium 禁用 GPU 后强制 WebGPU 返回 `NO_GPU`，随后标量执行成功 |
| 设备故障 | Chromium 使用 Apple Metal 3 WebGPU 适配器。测试在真实提交后主动调用 `device.destroy()`，验证拒绝时保留快照、允许回退时 CPU 只提交一次、后续 GPU 重开。该步骤为注入故障。原 SDK 另过 65 项检查 |
| 文件与内存 | 可选 `playground.wasm` 238,366 字节，工作区协议测试中 AW1 分配峰值 3,042,608 字节，调用结束活动字节为 0。离线 HTML 共 628,514 字节，SHA-256 为 `8ccf2a0e13608665e8a67560e8502771666f970378711c667c8b8aecf5ca4f75` |
