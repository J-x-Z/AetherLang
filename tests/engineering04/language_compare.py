#!/usr/bin/env python3
"""Run four source comparisons against fixed inputs and error cases.

Compare Core, Rust and C++ for pixel layout and descriptor cleanup. Compare
Script, Python and Rust for ring positions and matrix transposition. Requires a
POSIX host with clang, clang++ and rustc on PATH. Add --zig for a fourth
files implementation using defer. No third-party Python packages.
"""
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

# Each sample separates supporting declarations from the task body. Count
# explicit declaration slots (fields, parameters, non-void results, locals),
# including the support block. Exclude casts and the generated common caller.
@dataclass(frozen=True)
class Sample:
    support: str
    body: str
    types: tuple

    def source(self):
        return self.support + self.body


PIXEL = {
    "aeth": Sample("""@repr(C)
struct Pixel { r:u8, g:u8, b:u8, a:u8 }

#[no_mangle]
""", """pub fn swizzle(src:*Pixel, dst:*Pixel, n:i32, cap:i32)->i32 {
    if n < 0 || cap < 0 { return -1; }
    if n > cap { return -2; }
    if n > 0 && (src == 0 as *Pixel || dst == 0 as *Pixel) { return -3; }
    for i in 0..n {
        let p:Pixel = src[i];
        dst[i] = Pixel{r:p.b, g:p.g, b:p.r, a:p.a};
    }
    return n;
}
""", (4, 4, 1, 1)),
    "rs": Sample("""#[repr(C)]
#[derive(Clone, Copy)]
pub struct Pixel { r:u8, g:u8, b:u8, a:u8 }

#[no_mangle]
""", """pub unsafe extern "C" fn swizzle(src:*const Pixel, dst:*mut Pixel, n:i32, cap:i32)->i32 {
    if n < 0 || cap < 0 { return -1; }
    if n > cap { return -2; }
    if n > 0 && (src.is_null() || dst.is_null()) { return -3; }
    for i in 0..n as usize {
        let p = *src.add(i);
        *dst.add(i) = Pixel{r:p.b, g:p.g, b:p.r, a:p.a};
    }
    n
}
""", (4, 4, 1, 0)),
    "cpp": Sample("""#include <stdint.h>
struct Pixel { uint8_t r, g, b, a; };

""", """extern "C" int32_t swizzle(const Pixel *src, Pixel *dst, int32_t n, int32_t cap) {
    if (n < 0 || cap < 0) return -1;
    if (n > cap) return -2;
    if (n > 0 && (!src || !dst)) return -3;
    for (int32_t i = 0; i < n; ++i) {
        auto p = src[i];
        dst[i] = Pixel{p.b, p.g, p.r, p.a};
    }
    return n;
}
""", (4, 4, 1, 1)),
}

FILES = {
    "aeth": Sample("""extern "C" {
    fn acquire(which:i32, phase:i32)->i32;
    fn read_byte(fd:i32)->i32;
    fn release(fd:i32);
}
struct Handle { fd:i32 }
@drop fn dispose(h:own Handle) { release(h.fd); }
fn adopt(fd:i32)->own Handle {
    unsafe { return Handle{fd:fd} as own Handle; }
}

#[no_mangle]
""", """pub fn read_pair(mode:i32)->i32 {
    if mode < 0 || mode > 4 { return -5; }
    let x:i32 = acquire(1, mode);
    if x < 0 { return -1; }
    let first:own Handle = adopt(x);
    let y:i32 = acquire(2, mode);
    if y < 0 { return -2; }
    let second:own Handle = adopt(y);
    if mode == 3 { return -3; }
    let a:i32 = read_byte(first.fd);
    let b:i32 = read_byte(second.fd);
    if a < 0 || b < 0 { return -4; }
    return a + b;
}
""", (1, 7, 4, 6)),
    "rs": Sample("""extern "C" {
    fn acquire(which:i32, phase:i32)->i32;
    fn read_byte(fd:i32)->i32;
    fn release(fd:i32);
}
struct Handle(i32);
impl Drop for Handle {
    fn drop(&mut self) { unsafe { release(self.0) } }
}

#[no_mangle]
""", """pub unsafe extern "C" fn read_pair(mode:i32)->i32 {
    if !(0..=4).contains(&mode) { return -5; }
    let x = acquire(1, mode);
    if x < 0 { return -1; }
    let first = Handle(x);
    let y = acquire(2, mode);
    if y < 0 { return -2; }
    let second = Handle(y);
    if mode == 3 { return -3; }
    let a = read_byte(first.0);
    let b = read_byte(second.0);
    if a < 0 || b < 0 { return -4; }
    a + b
}
""", (1, 5, 3, 0)),
    "cpp": Sample("""#include <stdint.h>
extern "C" {
    int32_t acquire(int32_t which, int32_t phase);
    int32_t read_byte(int32_t fd);
    void release(int32_t fd);
}
struct Handle {
    int32_t fd;
    explicit Handle(int32_t n): fd(n) {}
    ~Handle() { release(fd); }
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
};

""", """extern "C" int32_t read_pair(int32_t mode) {
    if (mode < 0 || mode > 4) return -5;
    auto x = acquire(1, mode);
    if (x < 0) return -1;
    Handle first(x);
    auto y = acquire(2, mode);
    if (y < 0) return -2;
    Handle second(y);
    if (mode == 3) return -3;
    auto a = read_byte(first.fd);
    auto b = read_byte(second.fd);
    if (a < 0 || b < 0) return -4;
    return a + b;
}
""", (1, 8, 4, 2)),
}

ZIG_FILES = Sample("""extern fn acquire(which: i32, phase: i32) i32;
extern fn read_byte(fd: i32) i32;
extern fn release(fd: i32) void;

""", """export fn read_pair(mode: i32) i32 {
    if (mode < 0 or mode > 4) return -5;
    const first = acquire(1, mode);
    if (first < 0) return -1;
    defer release(first);
    const second = acquire(2, mode);
    if (second < 0) return -2;
    defer release(second);
    if (mode == 3) return -3;
    const a = read_byte(first);
    const b = read_byte(second);
    if (a < 0 or b < 0) return -4;
    return a + b;
}
""", (0, 5, 3, 0))

RING = {
    "ath": Sample("", """def ring(head: int, capacity: int, step: int) -> int:
    if capacity < 1 or capacity > 65536:
        return -1
    if head < 0 or head >= capacity:
        return -2
    if step < 0 or step > 2147483647:
        return -3
    return (head + step) % capacity
""", (0, 3, 1, 0)),
    "py": Sample("", """def ring(head, capacity, step):
    if not 1 <= capacity <= 65536:
        return -1
    if not 0 <= head < capacity:
        return -2
    if not 0 <= step <= 2147483647:
        return -3
    return (head + step) % capacity
""", (0, 0, 0, 0)),
    "rs": Sample("", """fn ring(head:i64, capacity:i64, step:i64)->i64 {
    if !(1..=65536).contains(&capacity) { return -1; }
    if !(0..capacity).contains(&head) { return -2; }
    if !(0..=2147483647).contains(&step) { return -3; }
    (head + step) % capacity
}
""", (0, 3, 1, 0)),
}

TRANSPOSE = {
    "ath": Sample("", """def transpose(data: Array[int, 6], rows: int, cols: int) -> Array[int, 7]:
    out = repeat(0, 7)
    if rows < 1 or rows > 6 or cols < 1 or cols > 6 or rows * cols != 6:
        out[0] = -1
        return out
    for i in range(rows):
        for j in range(cols):
            out[1 + j * rows + i] = data[i * cols + j]
    return out
""", (0, 3, 1, 0)),
    "py": Sample("", """def transpose(data, rows, cols):
    out = [0] * 7
    if not 1 <= rows <= 6 or not 1 <= cols <= 6 or rows * cols != 6:
        out[0] = -1
        return out
    for i in range(rows):
        for j in range(cols):
            out[1 + j * rows + i] = data[i * cols + j]
    return out
""", (0, 0, 0, 0)),
    "rs": Sample("", """fn transpose(data:[i64;6], rows:i64, cols:i64)->[i64;7] {
    let mut out = [0;7];
    if !(1..=6).contains(&rows) || !(1..=6).contains(&cols) || rows * cols != 6 {
        out[0] = -1;
        return out;
    }
    for i in 0..rows as usize {
        for j in 0..cols as usize {
            out[1 + j * rows as usize + i] = data[i * cols as usize + j];
        }
    }
    out
}
""", (0, 3, 1, 0)),
}

# Small shared POSIX callers. They own and verify all external effects.
PIXEL_CALLER = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <assert.h>

typedef struct Pixel { uint8_t r, g, b, a; } Pixel;
_Static_assert(sizeof(Pixel) == 4 && _Alignof(Pixel) == 1 &&
               offsetof(Pixel, b) == 2 && offsetof(Pixel, a) == 3, "layout");
extern int32_t swizzle(const Pixel *, Pixel *, int32_t, int32_t);

int main(void) {
    const Pixel original[4] = {{1,2,3,4}, {255,0,127,128}, {0,255,14,0}, {8,7,6,5}};
    const Pixel expected[3] = {{3,2,1,4}, {127,0,255,128}, {14,255,0,0}};
    // n, capacity, form (0 disjoint, 1 in-place, 2-4 null), expected return
    const int cases[][4] = {{3,3,0,3},{2,3,1,2},{3,3,1,3},{0,0,4,0},
                            {-1,3,0,-1},{0,-1,0,-1},{3,2,0,-2},
                            {1,1,2,-3},{1,1,3,-3},{2,1,4,-2}};
    for (size_t i = 0; i < sizeof(cases)/sizeof(*cases); ++i) {
        Pixel src[4], dst[4], want[4];
        const int *c = cases[i];
        memcpy(src, original, sizeof(src));
        memset(dst, 0xa5, sizeof(dst));
        Pixel *target = c[2] == 1 ? src : dst;
        memcpy(want, target, sizeof(want));
        if (c[3] > 0) memcpy(want, expected, c[3] * sizeof(Pixel));
        int result = swizzle(c[2] == 2 || c[2] == 4 ? NULL : src,
                             c[2] >= 3 ? NULL : target, c[0], c[1]);
        assert(result == c[3] && !memcmp(want, target, sizeof(want)));
        if (c[2] != 1) assert(!memcmp(src, original, sizeof(src)));
        printf("%d\n", result);
    }
}
"""
FILES_CALLER = r"""
#include <stdint.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdio.h>
#include <assert.h>

extern int32_t read_pair(int32_t);
static int slot[3] = {-1,-1,-1};
static int attempts, opened, reads, order;

int32_t acquire(int32_t which, int32_t phase) {
    ++attempts;
    assert(which == attempts && which <= 2 && slot[which] == -1);
    const char *path = which == phase ? "absent.bin" :
        which == 1 ? "a.bin" : phase == 4 ? "empty.bin" : "b.bin";
    int fd = open(path, O_RDONLY);
    if (which == phase) assert(fd == -1 && errno == ENOENT);
    else { assert(fd >= 0); ++opened; }
    return slot[which] = fd;
}
int32_t read_byte(int32_t fd) {
    ++reads;
    assert(reads <= 2 && fd >= 0 && fd == slot[reads]);
    uint8_t c;
    ssize_t n = read(fd, &c, 1);
    assert(n >= 0);
    return n ? c : -1;
}
void release(int32_t fd) {
    int which = fd == slot[1] ? 1 : 2;
    assert(fd >= 0 && fd == slot[which]);
    int rc = close(fd);
    assert(rc == 0 && fcntl(fd, F_GETFD) == -1 && errno == EBADF);
    order = order * 10 + which;
    slot[which] = -1;
}
int main(void) {
    for (int mode = 0; mode <= 5; ++mode) {
        attempts = opened = reads = order = 0;
        int n = read_pair(mode);
        assert(slot[1] == -1 && slot[2] == -1);
        printf("%d %d %d %d %d\n", n, attempts, opened, reads, order);
    }
}
"""

RING_CASES = [(3, 5, 2), (0, 1, 0), (65535, 65536, 2147483647),
              (1, 0, 1), (0, 65537, 0), (-1, 2, 1), (2, 2, 1),
              (0, 2, -1), (0, 2, 2147483648), (1, 7, 9), (-1, 0, -1)]
SHAPES = [(1, 6), (2, 3), (3, 2), (6, 1), (0, 3), (-1, 6),
          (2, 4), (7, 1), (6, 0), (1, 7)]
DATA = [-2147483648, -7, 0, 2, 3, 2147483647]


def script_calls(task, lang):
    """Generate calls that print scalar values, outside the measured function."""
    rust = lang == "rs"
    lines = ["fn main() {" if rust else "def main():"]
    if task == "ring":
        for args in RING_CASES:
            call = "ring" + str(args)
            lines.append('    println!("{}", ' + call + ');' if rust else f"    print({call})")
    else:
        for k, (rows, cols) in enumerate(SHAPES):
            call = f"transpose({DATA}, {rows}, {cols})"
            if rust:
                lines.append("    for v in " + call + ' { println!("{}", v); }')
            else:
                lines.extend([f"    result{k} = {call}",
                              "    for j in range(7):", f"        print(result{k}[j])"])
    lines.append("}" if rust else "    return 0")
    if lang == "py":
        lines.append("main()")
    return "\n" + "\n".join(lines) + "\n"


def transposed(rows, cols):
    if (rows, cols) not in {(1, 6), (2, 3), (3, 2), (6, 1)}:
        return [-1] + [0] * 6
    grid = [DATA[i:i + cols] for i in range(0, 6, cols)]
    return [0] + [v for column in zip(*grid) for v in column]


TASKS = {
    "pixel": (PIXEL, "src", PIXEL_CALLER, [[n] for n in (3, 2, 3, 0, -1, -1, -2, -3, -3, -2)]),
    "files": (FILES, "mode", FILES_CALLER,
              [[18, 2, 2, 2, 21], [-1, 1, 0, 0, 0], [-2, 2, 1, 0, 1],
               [-3, 2, 2, 0, 21], [-4, 2, 2, 2, 21], [-5, 0, 0, 0, 0]]),
    "ring": (RING, "head", "", [[n] for n in (0, 0, 65534, -1, -1, -2, -2, -3, -3, 3, -1)]),
    "transpose": (TRANSPOSE, "data", "", [transposed(*p) for p in SHAPES])
}

# Common lexical convention, not the native parser's token count. No comments
# or escaped newlines appear in the measured fragments.
TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[A-Za-z_][A-Za-z_0-9]*|\d+|\.\.=|\.\.|->|::|!=|==|<=|>=|&&|\|\||\+\+|\+=|\S')
TYPE_NAMES = ("fields", "parameters", "nonvoid_returns", "locals")


def effective(source):
    return sum(bool(line.strip(" \t{};")) for line in source.splitlines())


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def measure(sample):
    source = sample.source()
    return {"sha256": sha(source), "lines": effective(source), "tokens": len(TOKEN.findall(source)),
            "type_count": sum(sample.types), "types": dict(zip(TYPE_NAMES, sample.types)),
            "support_lines": effective(sample.support), "body_lines": effective(sample.body)}


def run(args, cwd, expect_error=False):
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=60)
    if proc.returncode != (1 if expect_error else 0):
        raise RuntimeError(f"{args} exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return (proc.stderr + proc.stdout) if expect_error else proc.stdout


def diagnose(work, sample, key, lang, driver, check, phase):
    # Keep every line in place. The declaration changes but its uses do not.
    bad = work / ("bad." + lang)
    param, use = list(re.finditer(r"\b" + key + r"\b", sample.body))[:2]
    declaration = len(sample.support.splitlines()) + 1
    first_use = declaration + sample.body[:use.start()].count("\n")
    if "\n" in sample.body[:param.start()]:
        raise ValueError("parameter is not on the declaration line")
    mutated = sample.body[:param.end()] + "_renamed" + sample.body[param.end():]
    bad.write_text(sample.support + mutated + driver)
    text = run(check(bad), work, True)
    if lang == "py":
        if f"NameError: name '{key}' is not defined" not in text:
            raise ValueError(text)
        line = int(re.findall(r'File ".*bad\.py", line (\d+)', text)[-1])
        message = f"NameError: name '{key}' is not defined"
    elif lang == "zig":
        match = re.search(r"bad\.zig:(\d+):\d+: error: (.*)", text)
        if not match or f"undeclared identifier '{key}'" not in match[2] or int(match[1]) != first_use:
            raise ValueError(text)
        line, message = int(match[1]), match[2]
    elif lang == "rs":
        errors = [json.loads(row) for row in text.splitlines()]
        first = next(d for d in errors if d.get("level") == "error")
        if first["code"]["code"] != "E0425" or key not in first["message"]:
            raise ValueError(text)
        line = next(s["line_start"] for s in first["spans"] if s["is_primary"])
        message = "E0425 " + first["message"]
    else:
        match = re.search(r"bad\.\w+:(\d+):\d+: (.*)", text)
        # Core and Script share the mutation, but the Rust seed reports
        # E2001 (Core) or a before-assignment diagnostic (Script).
        if not match or not re.search(r"unknown value name|undeclared identifier|undefined variable|before assignment",
                                      match[2], re.I):
            raise ValueError(text)
        line, message = int(match[1]), match[2]
    return {"phase": phase, "message": message, "renamed": key, "declaration_line": declaration,
            "first_use_line": first_use, "diagnostic_line": line,
            "distance_lines": abs(line - declaration)}


def one(work, opt, task, cc, cxx, rust):
    samples, key, caller, expected = TASKS[task]
    work.mkdir()
    if caller:
        (work / "caller.c").write_text(caller)
        run(cc + ["-O2", "-std=c11", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
                  "-c", "caller.c", "-o", "caller.o"], work)
    if task == "files":
        if opt.zig:
            samples = {**samples, "zig": ZIG_FILES}
        for name, data in (("a", b"\x07"), ("b", b"\x0b"), ("empty", b"")):
            (work / f"{name}.bin").write_bytes(data)
    report = {"cases": len(expected), "checked_output": expected, "samples": {}}
    for lang, sample in samples.items():
        driver = "" if caller else script_calls(task, lang)
        source = work / ("sample." + lang)
        source.write_text(sample.source() + driver)
        output = work / ("sample-" + lang)
        target = work / "sample.o" if caller else output
        builds = {}
        phase = "compile"
        if lang in ("aeth", "ath"):
            for backend in (("llvm", "c") if opt.backend == "both" else (opt.backend,)):
                builds[backend] = [opt.compiler, "build", source, "--sysroot", opt.repo,
                                   "--backend", backend, "-O2", "--cc", cc[0], "-o", target]
                if caller:
                    builds[backend].append("--emit-obj")
            def check(bad):
                return [opt.compiler, "check", bad, "--sysroot", opt.repo]
        elif lang == "rs":
            crate = ["--crate-type", "lib"] if caller else []
            builds["rustc"] = rust + crate + (["--emit=obj"] if caller else []) + ["-O", source, "-o", target]
            def check(bad):
                return rust + crate + ["--emit=metadata", "--error-format=json", bad, "-o", "bad.rmeta"]
        elif lang == "zig":
            zig = [opt.zig, "build-obj", "-O", "ReleaseFast", "-fno-compiler-rt", "--color", "off"]
            builds["zig"] = zig + [source, f"-femit-bin={target}"]
            def check(bad):
                return zig + [bad, "-fno-emit-bin"]
        elif lang == "cpp":
            builds["clang++"] = cxx + ["-O2", "-fno-exceptions", "-fno-rtti", "-c", source, "-o", target]
            def check(bad):
                return cxx + ["-fsyntax-only", bad]
        else:
            phase = "runtime"
            builds["python"] = []
            def check(bad):
                return [sys.executable, "-B", bad]
        for tool, build in builds.items():
            if build:
                target.unlink(missing_ok=True)  # Never reuse a previous backend's object.
                run(build, work)
            if caller:
                run(cc + ["caller.o", target, "-o", output], work)
            text = run([output] if build else check(source), work)
            if list(map(int, text.split())) != [v for row in expected for v in row]:
                raise ValueError(f"{task} {tool} unexpected output\n{text}")
        report["samples"][lang] = {
            **measure(sample), "passed": list(builds), "driver_sha256": sha(caller or driver),
            "diagnostic": diagnose(work, sample, key, lang, driver, check, phase),
        }
    return report

METHOD = {
    "scope": "每例仅统计函数、必要声明与包装。测试输入、C 调用端、打印、断言都不计。使用 POSIX 文件接口。",
    "lines": "非空物理行，忽略仅含花括号和分号的行。所有源片段无注释。",
    "support_lines": "人工划分的支撑声明行，含头文件、属性、数据类型、资源包装及外部声明。包含在总行数内。",
    "tokens": "用统一正则逐项匹配字符串、标识符、数字、组合运算符和标点。忽略空白及缩进，未使用各语言词法器。",
    "token_regex": TOKEN.pattern,
    "types": "人工按显式声明槽计数，含支撑代码。一个声明有多个字段则分开数，数组与嵌套类型各按一处，排除转换、推断类型及 self。",
    "diagnostics": "只重命名首个形参，保留原引用及行号。距离是首个错误位置到被改声明的物理行数差。Python 使用首个有效输入运行，其余为前端检查。",
    "limits": "按源码记录可见分配、复制与阻塞点。未对运行时堆、系统缓冲、锁或机器码插桩。没有进行性能比较。"
}

NOTES = {
    "pixel": {
        "contract": "RGBA 与 BGRA 交换，比较返回值、逐字节输出、原地写回和越界保护字节。输入与输出仅测试同址或完全分离。",
        "resources": "调用方持有缓冲区，每次先取一个像素再写回。函数内没有显式堆分配或同步。",
        "reading": "Core 和 Rust 的布局属性标明 C 约定，Rust 的指针签名还区分只读输入与可写输出。"
    },
    "files": {
        "contract": "依次测试成功、首个和第二个打开失败、提前返回、第二个文件 EOF 及非法模式。",
        "columns": ["return", "open_attempts", "opened", "reads", "close_order"],
        "resources": "打开、读和关闭均为真实同步调用。用 fcntl 验证关闭。21 表示先关第二个再关第一个。未测试异常或进程终止。",
        "reading": "Core 的 adopt 将裸句柄转成 own，Rust 用 Drop，C++ 用析构并禁复制。三者的正常返回和早退都省去手写清理分支。"
    },
    "ring": {
        "inputs_head_capacity_step": RING_CASES,
        "contract": "按容量、当前位置、步长的顺序检查边界。合法输入使用非负整数取余。",
        "resources": "仅显式标量，无同步。CPython 的整数运算可能创建对象，输入和中间结果均能装入 i64。",
        "reading": "Python 链式比较直接表达上下界，Rust 显式区间区分闭端和开端，Script 用 or 组合上下界。"
    },
    "transpose": {
        "inputs": {"row_major": DATA, "shapes": SHAPES},
        "contract": "对固定六个整数按行主序转置。首元素为状态，形状错误时其余六项全零。",
        "resources": "Python 创建列表，Script 和 Rust 的固定数组按值传递和返回，可能产生复制。函数内没有显式同步。",
        "reading": "Script 和 Rust 在签名中声明输入及输出长度。Python 依赖调用方提供六项，三者都显式验证行列。"
    },
}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--compiler", required=True, type=Path, metavar="PATH",
                   help="path to aethc-native or the Rust seed aethc")
    p.add_argument("--repo", default=Path(__file__).resolve().parents[2], type=Path, metavar="DIR",
                   help="Aether sysroot (default tree containing this script)")
    p.add_argument("--backend", default="both", choices=("llvm", "c", "both"),
                   help="Aether -O2 builds to check (default both)")
    p.add_argument("--zig", nargs="?", const="zig", metavar="PATH",
                   help="also compare Zig on files (default executable zig on PATH)")
    p.add_argument("--work-dir", type=Path, required=True, metavar="DIR",
                   help="build in a temporary subdirectory and save results.json here")
    opt = p.parse_args()
    opt.repo, opt.compiler = opt.repo.resolve(strict=True), opt.compiler.resolve(strict=True)
    if opt.zig is not None:
        path = shutil.which(opt.zig)
        if not path:
            p.error(f"cannot find Zig executable: {opt.zig}")
        opt.zig = Path(path).absolute()
    dst = opt.work_dir.resolve()
    dst.mkdir(exist_ok=True, parents=True)
    binaries = {k: shutil.which(k) for k in ("clang", "clang++", "rustc")}
    if not all(binaries.values()):
        p.error("requires clang, clang++ and rustc on PATH")
    if os.name != "posix":
        p.error("files uses a POSIX caller")
    with tempfile.TemporaryDirectory(dir=dst) as tmp:
        work = Path(tmp)
        os.environ.update(TMPDIR=tmp, CLANG_MODULE_CACHE_PATH=str(work / "modules"), LC_ALL="C")
        # Both Aether front ends search AETHER_PATH before the requested sysroot.
        os.environ.pop("AETHER_PATH", None)
        if opt.zig:
            os.environ.update(ZIG_LOCAL_CACHE_DIR=str(work / "zig-local"),
                              ZIG_GLOBAL_CACHE_DIR=str(work / "zig-global"))
        sdk = []
        if sys.platform == "darwin":
            root = os.environ.get("SDKROOT") or run(["xcrun", "--sdk", "macosx", "--show-sdk-path"], work).strip()
            os.environ["SDKROOT"] = root
            sdk = ["-isysroot", root]
        cc = [binaries["clang"], *sdk]
        cxx = [binaries["clang++"], *sdk, "-std=c++17"]
        rust = [binaries["rustc"], "--edition=2021", "-C", "panic=abort"]
        versions = {k: run([v, "--version"], work).splitlines()[0] for k, v in binaries.items()}
        versions.update(python=platform.python_version(), aethc=run([opt.compiler, "--version"], work).strip(),
                        compiler_sha256=hashlib.sha256(opt.compiler.read_bytes()).hexdigest())
        if opt.zig:
            versions["zig"] = run([opt.zig, "version"], work).strip()
        tasks = {name: {**NOTES[name], **one(work / name, opt, name, cc, cxx, rust)}
                 for name in TASKS}
        report = {"schema": 1, "host": [platform.system(), platform.machine()], "tools": versions,
                  "build": "Aether -O2, C11/C++17 -O2, Rust 2021 -O panic=abort, Python -B",
                  "method": METHOD, "tasks": tasks}
        if opt.zig:
            report["build"] += ", Zig build-obj -O ReleaseFast -fno-compiler-rt (files)"
            tasks["files"]["reading"] += " Zig 在每个文件成功打开后用 defer 登记关闭，离开作用域时逆序执行。"
        result = work / "results.json"
        result.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        result.replace(dst / result.name)
        print("task language cases lines tokens types support first-error-distance phase")
        for task, data in tasks.items():
            for lang, row in data["samples"].items():
                diag = row["diagnostic"]
                print(task, lang, data["cases"], row["lines"], row["tokens"], row["type_count"],
                      row["support_lines"], diag["distance_lines"], diag["phase"])


if __name__ == "__main__":
    main()
