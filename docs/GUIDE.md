# 从一条命令开始使用 AetherLang

本文使用 0.4.0-dev 的 POSIX 开发包。把 `BIN` 设为解压目录或独立安装前缀的 `bin` 目录，里面应有 `aether04`、`aethc-native`、`stdlib` 和 `examples`。从源码构建见[工程验收](ENGINEERING04.md)。开发版可和 0.3.3 并存，以下命令不改变系统 PATH。

## 读取配置，按键合计

把 `AETHER_WORK` 设为可写工作盘上的绝对路径。从任意目录运行。

~~~sh
OUT="$(mktemp -d "${AETHER_WORK:?}/aether-guide.XXXXXX")"
RUN="$BIN/aether04"
SRC="$BIN/examples/language04"
"$RUN" --version
"$RUN" --toolchain
"$RUN" check "$SRC/config.aeth"
"$RUN" build "$SRC/config.aeth" --backend llvm -O2 -o "$OUT/core"
"$RUN" build "$SRC/config.ath" --backend c -O2 -o "$OUT/script"
"$OUT/core" < "$SRC/config.json" > "$OUT/core.json"
"$OUT/script" < "$SRC/config.json" > "$OUT/script.json"
cmp "$OUT/core.json" "$OUT/script.json"
cat "$OUT/core.json"
~~~

两份程序都应输出 `{"图形":8,"Café":7,"🧪":1}`。替换输入可以测试重复的 JSON 字段、计数溢出和非法 UTF-8。出错时检查退出码和标准错误。程序在确认整批数据有效后才开始写入结果。

[Core](../examples/language04/config.aeth) 的局部类型写在绑定上。

~~~aether
use config_ops::config_totals;
use json::{ JsonInput, json_free };
use json_io::json_read_fd;

fn main() -> i32 {
    let data: JsonInput = json_read_fd(0);
    let code: i32 = config_totals(data);
    json_free(data.doc);
    code
}
~~~

[Script](../examples/language04/config.ath) 可以从导入函数的返回类型推导 `data`。它也会编译成原生程序。命令中的后端可以互换。

~~~python
from config_ops import config_totals
from json import json_free
from json_io import json_read_fd

def main():
    data = json_read_fd(0)
    code = config_totals(data)
    json_free(data.doc)
    return code
~~~

两份入口共享 [config_ops.aeth](../examples/language04/config_ops.aeth)。文档内的指针仍指向同一份存储。`config_totals` 只读取文档，自己的映射与输出向量在函数内释放。入口在取得状态码之后释放文档，因此错误返回也经过同一条清理路径。

## 从普通函数到可取消任务

- 在 Core 用 `let mut count: i32 = 0;` 声明可变计数器。分支可以直接作为初值。`let add: _ = |x:i32|x+count;` 能接收具体闭包。`_` 不能替代这里的 `i32` 计数器类型。
- [错误处理示例](../examples/error_handling.aeth)用模式匹配选择恢复方式。返回相容的 `Result` 时，`?` 可以沿用原错误，参见[张量运算](../examples/language04/math_ops.aeth)。裸指针仍须由相应的库接口释放。
- [异步例子](../tests/regressions/language04/typed.aeth)让任务持有 `own Ticket`。调用方通过 `poll()` 区分等待和完成，`cancel()` 清理仍持有的资源。`await` 与取消的边界见[异步规则](ASYNC04.md)。
- [量子示例](../examples/language04/circuit.ath)用普通函数区分线路定义、执行、期望值、采样和反馈。[混合训练](../examples/language04/learning.ath)比较三种参数更新方式。二者都能在 CPU 上运行。

## 定位错误并查看生成物

~~~sh
"$RUN" check "$SRC/math.ath" --error-format json
"$RUN" aethc-native fmt "$SRC/math.ath" > "$OUT/preview.ath"
"$RUN" build "$SRC/math.ath" --backend llvm -O2 --emit-llvm -o "$OUT/math.ll"
"$RUN" build "$SRC/math.ath" --backend c --emit-c -o "$OUT/math.c"
~~~

预览输出要写到另一个文件。编辑器和 CLI 使用同一份原生诊断，LSP 列号按 UTF-16 单元从零计数。参见[编辑与增量诊断](EDITOR04.md)、[两种写法的范围](LANGUAGE04.md)、[LLVM 版本选择](LLVM_MATRIX.md)与[独立内核竞争](COMPOSITE.md)。

## 链接 LLVM 或 JNI

下例从源码树根目录运行。`AETHC` 指向自举编译器，`LLVM_ROOT` 指向包含 `llvm-config`、开发头文件及共享库的同一套完整 LLVM。内置的编译工具子集不含这些开发文件。调用 `LLVMInitializeAll…` 头文件内联函数时先编译随附的适配器。以 LLVM 23 为例，使用 21 或 22 时也要整套切换。

~~~sh
AETHC="$BIN/aethc-native"
"$LLVM_ROOT/bin/clang" -I"$LLVM_ROOT/include" -c runtime/llvm/target_init.c -o "$OUT/target-init.o"
"$AETHC" build tests/regressions/ffi_modules/llvm_targets.aeth --sysroot "$PWD" \
  --link-object "$OUT/target-init.o" \
  --link-object "$("$LLVM_ROOT/bin/llvm-config" --link-shared --libfiles)" -o "$OUT/llvm-targets"
"$OUT/llvm-targets"
~~~

在本机 macOS 27.3.1 上，这个客户端能运行。所用 LLVM 23.1.8 开发库的部署目标为 27.2，链接 27.0 目标时出现版本警告。将带有该库的程序交付给较旧系统前，须换用匹配目标的库并在目标系统复验。

JNI 模块提供版本、状态函数，原生客户程序查询 JVM 初始化参数和已运行实例。安装 JDK 并设置 `JAVA_HOME` 后，可运行 `python3 -B tests/ffi_modules.py --compiler "$AETHC" --work-dir "$OUT/ffi"`。
