# 图形输出的逐像素比较

[图形等价模块](../stdlib/gfx_equiv.aeth) 比较两张宿主可读的图像。可以用它检查
CPU 与 GPU 的输出、融合前后的中间图或一次确定性回放。调用前等待相关 GPU
写入完成。结论只覆盖本次输入和明确选择的策略，不证明所有可能输入都等价。

## 从 C 调用

[头文件](../runtime/graphics/gfx_equiv.h) 提供版本 1 的 C ABI。以下示例先找出首个
位模式差异，再显式允许 1 ULP。两次比较都会返回完整误差报告。

~~~c
#include "gfx_equiv.h"
#include <stddef.h>

int main(void) {
    float a[2] = {1.0f, 2.0f};
    float b[2] = {1.0f, 0x1.000002p1f};
    AGEqView left = {a, sizeof a, 2, 1, 2, AG_EQ_R32F,
                     AG_EQ_DATA, AG_EQ_NO_ALPHA, AG_EQ_CLAMP};
    AGEqView right = left;
    right.data = b;
    AGEqResult report;
    if (ag_equiv_abi() != AG_EQ_ABI) return 1;
    if (ag_equiv_compare(&left, &right, NULL, &report) != AG_EQ_DIFFERENT ||
        report.first_pixel != 1 || report.max_ulp != 1) return 2;
    AGEqPolicy numeric = {.mode = AG_EQ_NUMERIC, .max_ulp = 1};
    return ag_equiv_compare(&left, &right, &numeric, &report) != AG_EQ_MATCH;
}
~~~

在源码根目录可直接构建独立对象。将上面的代码保存为 `compare.c`，并让
`AETHC` 指向当前自举编译器。使用 C 后端时把 `llvm` 改为 `c` 即可。

~~~sh
out=$(mktemp -d)
"$AETHC" build stdlib/gfx_equiv.aeth --sysroot "$PWD" --backend llvm -O2 \
  --emit-obj -o "$out/equiv.o"
clang -std=c11 -I runtime/graphics compare.c "$out/equiv.o" -o "$out/compare"
"$out/compare"
python3 -B tests/graphics/equiv.py --compiler "$AETHC" --work-dir "$out/tests"
~~~

该模块无需 GPU 设备或额外的数学库。已有图形 SDK 时可直接链接其静态库，
使用 `include/gfx_equiv.h`。不要同时链接包含同一模块的两个对象。

## 视图与标签

`AGEqView` 借用从左上角开始的只读内存，`bytes` 是可访问字节数，`stride` 是
相邻行起点之间的像素数，至少为 `width`。两张图可以使用不同的跨度和填充。
最后一行只需覆盖有效像素。比较器不读填充字节，可读取非对齐起点。
调用方保证指针和声明的范围真实有效。

| 格式 | 每像素 | 颜色标签 | Alpha 标签 |
| --- | --- | --- | --- |
| `AG_EQ_RGBA8`、`AG_EQ_BGRA8` | 一个 u32，按格式从低位到高位各 8 位 | LINEAR 或 SRGB | STRAIGHT、PREMULTIPLIED 或 OPAQUE |
| `AG_EQ_YUVA8` | 一个 u32，低位起依次为 Y、Cb、Cr、A | BT709 | 同上 |
| `AG_EQ_RGB10A2` | 一个 u32，低位起为 10、10、10、2 位 | LINEAR 或 SRGB | 同上 |
| `AG_EQ_R32F` | 一个 IEEE 754 binary32 | DATA | NO_ALPHA |
| `AG_EQ_RGBA32F` | 四个连续的 binary32 | LINEAR 或 SRGB | STRAIGHT、PREMULTIPLIED 或 OPAQUE |

表中标签使用 `AG_EQ_` 前缀。所有字以宿主字节序保存。边界标签支持 CLAMP、ZERO、
REPEAT 和 MIRROR。调用方应提供生成该图像时实际采用的语义。尺寸、格式、颜色、
Alpha 或边界标签不一致，或标签不受支持时，比较器在读取任何像素前返回
`AG_EQ_SEMANTICS`。报告的 `tags` 是相应 `AG_EQ_TAG_*` 位的组合。
比较器不会自动转换颜色空间、预乘方式或裁剪区域，也不能从像素反推出采样规则。

## 选择策略

| 模式 | 通过条件 |
| --- | --- |
| `AG_EQ_EXACT` | 所有有效像素逐位一致。NULL 策略和全零策略均选择此模式 |
| `AG_EQ_NUMERIC` | 每个通道通过绝对与相对容差，或通过显式启用的 FP32 ULP 限制 |
| `AG_EQ_VISUAL` | 限 RGBA8 和 BGRA8。Alpha 完全相同，显示 RGB 的最大码值差不超过 `absolute` |
| `AG_EQ_APPROXIMATE` | 使用数值规则，允许最多 `max_bad_pixels` 个有限值越限像素。预算不能覆盖整幅图 |

数值比较复用 [equivalence](../stdlib/equivalence.aeth) 的标量规则。
对于左右值 `x`、`y`，令 `scale = max(abs(x), abs(y))`。
通过条件为 `abs(x-y) <= absolute + relative * scale`。
整数使用原始通道码值，浮点数按其数值计算。两个容差都必须有限且非负。
`max_ulp` 为零时关闭额外的 ULP 判定。非零时只适用于浮点格式。
所有模式都会拒绝与该模式无关的非零限制。

严格比较保留正负零和 NaN 的原始位模式。数值比较把正负零视为同一个值，
同号无穷相等，两个 NaN 表示证据不足。单侧 NaN 或其他不匹配的非有限值
直接构成反例，异常像素预算不能掩盖它们。FP32 的 ULP 距离按有限值有序位模式
计算，两个零共用一个位置，负最小次正规数到正最小次正规数相距 2 ULP。

视觉规则是一个可重放的 8 位码值检查。直通 Alpha 的每个颜色通道先按
`floor((code * alpha + 127) / 255)` 在黑色背景上合成。预乘或不透明图像
直接比较存储的颜色通道。该策略要求 `absolute` 在 0 到 255 之间，
其他限制为零。它不估计人眼感知差异，不能代替显示设备的色彩管理。

## 读取证据

- `AG_EQ_MATCH` 为 0。`AG_EQ_DIFFERENT` 表示存在反例，`AG_EQ_INSUFFICIENT`
  表示空图或存在无法给出距离的 NaN 对。若同时有明确反例，优先报告反例。
  负值表示调用参数、地址范围、语义或策略错误。
- `pixels` 是完整检查的像素数。`different` 统计原始位模式不同的像素，
  `outside` 统计应用异常预算之前越限的像素，`uncertain` 统计含未决通道的像素。
  同一像素多个通道越限只计算一次。
- `first_pixel`、`first_channel` 与 `left_bits`、`right_bits` 给出首个越限通道。
  `first_uncertain` 定位首个未决像素。像素索引从零开始按行展开，
  通道索引按格式中的存储顺序排列。没有相应像素时为 `AG_EQ_NO_INDEX`，
  没有越限通道时 `first_channel` 为 UINT32_MAX。
- `max_abs`、`max_rel` 和 `max_ulp` 在全图有限值上计算。相对误差为绝对误差
  与 scale 的比值，两个值都为零时为零。对应的 `worst_*` 是首次取得非零最大值的
  扁平通道索引，即像素索引乘通道数再加通道序号。未出现相应误差时为
  `AG_EQ_NO_INDEX`。`max_visual` 只在视觉模式记录合成后 RGB 的最大码值差。
