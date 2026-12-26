# Surface 静态执行计划

`libaether_surface_plan.a` 为一个表面代次预计算像素映射，按每次提交的物理损伤生成最多 8 个裁剪区。`asurface_plan.h` 提供与 Surface ABI 1 的桥接。可选的 `asurface_plan_graphics.h` 接入 Graphics SDK 的 AG_PRESENT_ABI 1，在宿主借出的 Metal 命令缓冲区中编码。计划核心只依赖 libc，不持有原生图形对象。独立编译入口是 `stdlib/surface_plan.aeth`。

## 运行独立示例

令 `SDK` 指向本机的 Surface SDK，以下命令无需图形包。示例创建真实 Surface 事务，使用一个固定目标和小型 CPU 复制循环验证全绘、相邻损伤与空损伤三次提交。

~~~sh
work="$(mktemp -d)"
src="$SDK/examples/plan.c"
[ -f "$src" ] || src="$SDK/examples/surface/plan.c"
cc -std=c11 -O2 -I "$SDK/include" "$src" "$SDK/lib/libaether_surface_plan.a" \
   "$SDK/lib/libaether_surface.a" -o "$work/client"
"$work/client"
~~~

输出为 `pixels=130 callbacks=3 releases=3`。三次提交依次复制 128、2、0 个像素，最后一次仍保留帧回调与缓冲释放。

## 固定配置

每个 `ASurfacePlan` 只由一个串行宿主操作，绑定同一个 Surface 运行时中的一个 surface id 和 generation。使用 `asurf_plan_layout(&state)` 复制已协商的布局，填写 `ASurfacePlanConfig` 后调用 `asurf_plan_new`。创建时分配固定大小的计划，准备、回滚和确认均无需堆分配。

| 字段 | 约定 |
| --- | --- |
| surface | 原始表面标识和代次。表面销毁重建后另建计划 |
| layout | 固定逻辑与物理尺寸、整数比例、120 分母比例、变换、宿主格式码、颜色空间和 alpha 语义 |
| stride | 源行距，以 32 位像素计，不小于物理宽度。最后一个有效像素不得越过 1 GiB 的绑定范围 |
| width、height | 宿主选定的目标物理像素尺寸。源和目标每维均为 1 到 16384 |
| source_format、target_format | ASPLAN_RGBA8 或 ASPLAN_BGRA8，按内存中 4 个字节的排列解释。由宿主明确映射 layout.pixel_format |
| target_color_space | 与 layout.color_space 一致。宿主保证颜色空间和采样约定适用 |

常规方向支持 1:1 和居中最近邻的整数、非整数放大与缩小。损伤已由 Surface 层投影到物理缓冲区，计划只按实际像素尺寸做一次逆采样投影，避免重复应用比例。采样坐标使用 `floor((x * sw + floor(sw / 2)) / dw)`，纵向同理。降采样时某些源像素不被采样，可以得到空裁剪。八种方向支持按变换后的原始尺寸精确映射，90° 和 270° 要求目标宽高交换。非零变换使用 Q16.16 整数仿射系数。

图形桥接受 8 位非 sRGB Unorm 附件。宿主将 XRGB 或 XBGR 明确标为 ASURF_ALPHA_OPAQUE，结果 alpha 恒为 255。预乘输入保留数值，直通 alpha 输入按 `(channel * alpha + 127) / 255` 转为预乘。每个裁剪区执行纯替换。几何移动、窗口遮挡、输入区域、隐藏和场景合成由宿主应用。

下列情况必须由宿主选择其他路径或重建计划，不能擅自改成普通 1:1 复制。

- ASPLAN_FALLBACK 表示固定布局改变、未知像素布局、未指定 alpha、颜色空间不同、存在未解释的平台扩展、旋转或翻转叠加重采样，或需要重绘却没有新的源读取许可。已释放的旧源缓冲不能用于补绘。
- ASURF_RANGE 表示尺寸、行距或损伤范围不合法。ASURF_STALE 表示表面、提交、计划步骤或 epoch 已失效。ASURF_SYNC 表示 acquire 尚未满足。ASURF_BUSY 表示前一个步骤尚未完成。
- 目标重新分配、外部绘制、设备更新、命令失败或无法保证内容连续时，递增 epoch 并将 base_ticket 设为零。不能假设新 drawable 保留上一帧。

## 从提交到释放

1. 按提交先后处理同一表面的事务。同步子表面须等祖先锁存，只有 COMMITTED 且已取得 acquire 的帧可以进入计划。宿主先等待实际信号，再调用 `asurf_acquire`，从 `asurf_frame` 读取最新快照。
2. 在 `ASurfacePlanTarget` 中填入非零纹理标识、代次、单调的非零 epoch 和 base_ticket。只有明确知道目标仍完整保留上一已确认提交、没有跳过中间可见提交，且本次损伤相对该内容时，才可使用上次票据作 base。首次使用或无法确认时传零。源标识或代次、目标标识或代次、epoch、base 任一不符，有读取许可的提交将做全帧刷新。低于已记录 epoch 的请求会被拒绝。
3. 单帧使用 `asurf_plan_prepare`。多表面可先用 `asurf_batch` 得到事务顺序，以该顺序填入 `ASurfacePlanMember`，调用 `asurf_plan_batch` 统一预检。每个成员需要独立的计划与不重叠的输出目标。预检失败会撤回本次已经准备的成员，尚未编码时保留旧的可复用内容。不得从前一个失败调用继续执行残留的 step。
4. ASPLAN_DRAW 处理 step.clips，ASPLAN_KEEP 复用完整附件，ASPLAN_HIDE 由宿主隐藏或移除旧内容，ASPLAN_CONTROL 仅应用无内容的状态。后面三种均无需绘制。矩形只有在并集完整覆盖外接矩形时才会合并。非矩形交叠允许重复写同一结果，pixels 统计实际派发像素，可能含交叠。任何合并都只发生在本次提交内部。
5. 宿主逐一确认所有成员的工作成功并在适当时刻调用一次 `asurf_present`。确需放弃时按顺序调用 `asurf_discard`。保留原来的 `asurf_callbacks` 调度，按 Surface 规则独立处理。即使 KEEP 或空损伤，也不能吞掉提交或回调，不能用回调代表 GPU 已停止读取。
6. 实际读操作全部结束后，逐票调用 `asurf_complete`，再在释放前调用 `asurf_plan_finish` 确认复用状态。它只接受已呈现或已丢弃且已完成的票据。正常呈现后保存 step.ticket 作为下一次候选 base。按原顺序调用 `asurf_release` 与 `asurf_retire`，只在 release.emit 为 1 时对外回收共享缓冲。销毁表面后仍要排空关联票据，不得向重用的标识投递旧回调。
7. 若预检后决定不执行且确定没有任何写入，可用 `asurf_plan_unstage` 撤回本次准备。若可能已经写入，则用 `asurf_plan_abort` 使缓存失效。两者都只结束计划步骤，不完成 Surface 事务，也不消除宿主等待、丢弃、回调与释放责任。每次重试获得独立 serial，旧步骤不能确认新工作。停止使用后调用 `asurf_plan_drop`。

## 借用 Metal 命令缓冲区

宿主需要同时加入两个 SDK 的 include 路径，并链接上述两个静态库、Graphics SDK 的 `libaether_graphics.a` 和 Metal、Foundation、IOSurface 框架。完整可运行客户端在 `tests/surface/plan_metal.m`。

- 用匹配的可信 `kernels/gfx_present.metal` 和宿主设备创建 `AGPresent`。每个未完成的裁剪绘制占用一个槽。零初始化 `ASurfacePlanGraphics` 和每次使用的 `ASurfacePlanSubmission`。首次 DRAW 通过 `asurf_plan_encode` 延迟创建单步零中间图像的 AGImage，也可预先对该次步骤调用 `asurf_plan_warm`。只变更损伤时复用同一 AGImage。宽度不匹配的绘制可使用通用着色器。
- 用 `ASurfacePlanViews` 将源与目标的标识、代次和 epoch 关联到宿主管理的实际对象。源须为共享的 MTLBuffer，offset 与 count 均以 32 位像素计。目标为受跟踪的独立 2D RenderTarget，像素格式与配置匹配。宿主负责排除隐藏别名，保证非全绘区域已初始化，并保证 GPU 完成前对象存活和源内容稳定。
- 命令缓冲区须未提交且保留资源引用。只在编码器之间传入 AG_PRESENT_BETWEEN_ENCODERS。一次调用可将多个裁剪编码到同一缓冲区，适配器不提交、不等待。AG_PRESENT_IDLE 代表没有绘制，无 GPU 票据。AG_FULL 表示等待槽位，AG_UNAVAILABLE 表示能力不足，例如总槽数小于单帧裁剪数。
- 编码出错时放弃整条尚未提交的命令缓冲区，释放其所有 submission，包括可能部分编码的当前项。成功后由宿主提交。调用 `asurf_plan_poll` 返回 AG_PRESENT_PENDING 时仍须等待。全部完成后检查返回值。失败时整张目标失效。用 `asurf_plan_submission_drop` 释放每组票据，最终用 `asurf_plan_graphics_drop` 和 `ag_present_release` 释放图形计划和 pass。释放票据本身不会等待或提交命令。

## 验收

~~~sh
python3 -B tests/surface/plan.py --compiler "$AETHC" --work-dir "$work/source"
python3 -B tests/surface/plan.py --sdk "$SDK" --graphics-sdk "$GFX" --work-dir "$work/joint"
~~~

源码模式分别编译 C 与 LLVM 后端，检查每个计划库仅导出 8 个计划函数，执行独立客户端和事务、坐标回归。SDK 模式只链接给定的库。两种模式均可追加 `--graphics-sdk`，需要真实 macOS Metal 设备和匹配的 Graphics SDK，源码模式只在 LLVM 产物上执行一次 GPU 测试。指定图形包时不可用会报错。未指定时报告中明确记录未请求 Metal。

12 个离屏场景覆盖双通道排列、三种 alpha、伸缩与所有变换。借用的每条命令同时包含增量和全帧对照，两侧加入宿主标记。增量源未损部分故意写入不同数据，每帧逐像素比对两张纹理和独立 CPU 结果，包括跳过绘制时的目标。额外热帧由 `--rounds 1..64` 控制。结果位于 `plan.json`、`commands.json` 与 `metal.csv`。计时为纳秒，plan_ns 只包含准备步骤，encode_ns 与 full_encode_ns 分别记录增量和全帧的 CPU 编码，paired_wall_ns 和 paired_gpu_ns 包含共同提交的两路工作。多个局部绘制可能比一次全帧绘制花费更多 CPU 编码时间。离屏结果不代表显示器刷新或端到端合成延迟。
