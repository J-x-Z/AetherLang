# AetherLang 浏览器开发台

这个可选工具在 v0.3.2 发布之后加入源码树。桌面 SDK、三个示例和两份 v0.3.2 网页 ZIP 都不依赖它。日常分发仍建议直接使用 [aether-web](../../docs/WEB.md)。如果只需编辑量子线路，可以直接打开离线版 `lab.html`。

开发台在浏览器里执行真正的源码编译。选择 Core 或 Script，改动 `main` 后按 **编译运行**。Fit 可以改动拟合函数或六个输入值，Lab 可以编辑入口函数和便携量子任务。只修改输入会复用生成的模块。检查通过后可以下载生成的 C，完整编译后还能下载 AW1 标量模块。下载的模块需要 [AW1 宿主](../../runtime/web/core.mjs) 和匹配的输入格式。每个示例在本页保留独立草稿，刷新前用“下载源码”保存。

## 构建静态目录

在当前源码根目录执行。构建机需要 0.3.2 自举编译器、宿主 C 编译器、带 wasm32 目标的 Clang、wasm-ld、Python 3.12+ 和 Node.js 20+。以下为 macOS 实测路径，其他环境通过 `CC`、`AETHER_WEB_CC` 和 `AETHER_WEB_LD` 指定等效工具。npm 依赖只装在本工具下。

```sh
out="$(mktemp -d "$PWD/studio-build.XXXXXX")"
export WEB_COMPILER="$(command -v aethc-native)"
# 没有已装的自举编译器时，从同一检出构建
if [ -z "$WEB_COMPILER" ]; then
  export WEB_COMPILER="$out/aethc-native" CARGO_TARGET_DIR="$out/target"
  sh scripts/build_web.sh compiler "$WEB_COMPILER"
fi
if [ -x /opt/homebrew/opt/llvm@21/bin/clang ]; then
  export AETHER_WEB_CC=/opt/homebrew/opt/llvm@21/bin/clang
fi
npm ci --ignore-scripts --prefix tools/web-studio
python3 tools/web-studio/build.py "$out/site"
(cd "$out/site" && shasum -a 256 -c SHA256SUMS)
python3 -m http.server 8000 --bind 127.0.0.1 --directory "$out/site"
```

打开 `http://127.0.0.1:8000/`。发布时可以把 `site/` 内容原样复制到独立的静态站点或子目录。请让服务器按 JavaScript MIME 提供 `.mjs`、`.js`，按原样提供 `assets/bin/*.gz`。本页需要 HTTP(S) 和 Worker。页面只请求站内静态资源，无登录、源码上传、外部 CDN 或服务端编译。生产环境请使用 HTTPS。回归使用如下限制。

```text
default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'
```

## 语言与资源边界

- 一份 `.aeth` 或 `.ath` 入口文件，可以引用内置标准库。浏览器使用与自举编译器相同的词法、语法、类型、能力检查和 C 生成代码。程序使用无参数 `main`，或按 Fit / Lab 选择对应的 `WebRequest` 输入输出。Script 的 `def main():` 返回 i32，显式的 `int` 是 i64。终端 `print` 依赖宿主标准输出，开发台请使用返回值或显式日志。
- “检查”在独立 Worker 里加载 `compiler.wasm` 和标准库，编译到 C。编译器以 wasm32 布局构建，WASI 仅用于这个编译器的内存文件系统。`compat.c` 在 64 位宿主长度与 wasm32 的 `size_t` 之间检查转换。用户代码始终经 `web_check`。
- “编译运行”再加载随站点分发的 [Clang 与 LLD](https://github.com/live-codes/clang-wasm)。首次构建需加载约 29 MiB 静态资源，建议用桌面浏览器。编译前端的线性内存上限为 192 MiB，Clang、链接器与浏览器自身另占内存。源码和每份输入各限 64 KiB，生成的 C 和 WASM 分别限 8 MiB。加载和编译共限 120 秒。
- 用户模块在另一个可终止的 Worker 中运行。每次运行使用新实例、64 MiB 线性内存上限、1 MiB 请求结果缓冲和 5 秒超时。开发台只启用标量 CPU 和文本日志，未授予文件、网络、计时、随机源或图形访问权。`aw_log` 按 AW1 的事件数量与字节配额收集成功结果，页面最多显示前 4096 个 UTF-16 码元。日志只作为文本显示。停止或超时会终止对应 Worker。预算约束不代表整个浏览器进程的内存上限。

```aether
use web_host::*;
fn main() -> i32 {
    aw_log("Hello", 5)
}
```

## 验证

停止本地预览后在同一终端运行下列命令。已按[网页测试指南](../../docs/WEB.md)安装 Playwright 时可复用 `PWROOT` 和 `PLAYWRIGHT_BROWSERS_PATH`，跳过安装。

```sh
export PWROOT="$out/test-tools" PLAYWRIGHT_BROWSERS_PATH="$out/browsers"
npm install --prefix "$PWROOT" --no-save playwright@1.66.0
"$PWROOT/node_modules/.bin/playwright" install chromium firefox webkit
MINIMAL=1 node tests/web/studio.cjs "$out/site" "$out/studio.json"
```

[回归](../../tests/web/studio.cjs)将浏览器导出的 Fit 和 Lab 的 C 源码逐字节与桌面编译结果比较，检查两种语法、执行结果、输入重算、导出、错误位置、可达调用链、资源限制、取消、死循环超时、恢复、日志转义和未授权宿主调用。测试服务器只提供静态文件。结果见[独立开发页记录](../../docs/results/web-studio.json)。
