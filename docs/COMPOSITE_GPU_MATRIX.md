# LLVM 21–23 宿主与 GPU 的桥接实测

在同一台 macOS arm64、Apple M4 上运行 [常驻逐元素库](COMPOSITE_DEVICE.md)。
自举编译器 0.4.0-dev 用 LLVM 后端输出一次未优化宿主 IR，
依次用各版 `opt -passes=verify` 校验，由同版 Clang 用 `-O2 -mcpu=apple-m4` 生成宿主目标文件。
通用加载器、计时调用方和链接均固定为系统 Apple Clang 21.0.0。
Metal 侧用相同的 MSL 映像和系统 Metal 编译链，Vulkan 侧用相同的 SPIR-V 映像和 MoltenVK。
LLVM 版本号只指宿主代码生成。两条 API 路径共用同一块物理 GPU。

## 实测结果

每组预热 3 轮，保留 33 轮。每轮 65,537 个 U32，执行 `(x + y) × y + x`。
三个节点按次序提交，每次提交后等待，中间数组留在设备上。
下表的单位均为微秒。原生计时段覆盖两次上传、三次提交和等待、一次读回。
各列单独取分位数。中间三段合计含驱动和宿主等待时间。

| API | 宿主 LLVM | 上传 P50 | 提交与等待 P50 | 读回 P50 | 总 P50 | 总 P95 | 总 P99 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Metal | 21.1.8 | 7.416 | 606.542 | 5.125 | 619.084 | 1151.666 | 1229.792 |
| Metal | 22.1.8 | 7.500 | 607.542 | 5.000 | 620.000 | 1066.875 | 1184.625 |
| Metal | 23.1.8 | 7.500 | 607.750 | 5.125 | 620.333 | 1031.000 | 1102.458 |
| Vulkan | 21.1.8 | 7.542 | 623.917 | 4.917 | 636.334 | 980.666 | 1250.875 |
| Vulkan | 22.1.8 | 7.458 | 629.625 | 4.958 | 642.417 | 1065.209 | 1152.583 |
| Vulkan | 23.1.8 | 7.541 | 628.292 | 5.125 | 641.333 | 819.083 | 1227.042 |

每轮改变一个输入元素，按模 2³² 逐字节核对完整输出。各版本按轮次轮换执行顺序，
六组全部匹配。每轮显式上传 524,296 字节、下载 262,148 字节，
中间传输与额外暂存字节均为零。provider 计费峰值分别为 Metal 1,130,496 字节、
Vulkan 1,048,624 字节。统计范围排除驱动内存。传输值为 API 逻辑字节量。

原生单调时钟排除装载、分配、编译、Python 调用开销和结果校验。
分位数使用最近秩法，33 个样本的 P99 即最大值。此次差异不足以给 LLVM 版本排序，
也不能推断其他 GPU、平台或纯着色器执行时间。

## 复验

`SDK` 指完整 0.4 工具目录。`ADK` 可直接指向 `tests/composite/device.py` 的输出，
或单独用以下循环准备四个映像。`LLVM23` 指向 23.1.8 树根。

~~~sh
ADK=$(mktemp -d)
for target in metal vulkan; do
    for op in add mul; do
        "$SDK/aether-device" "tests/composite/device_$op.aeth" \
            --target "$target" --devicec "$SDK/devicec" -o "$ADK/$target-$op.adk"
    done
done
python3 -B tests/composite/dev_matrix.py --compiler "$SDK/aethc-native" \
    --llvm-prefix /opt/homebrew/opt/llvm@21 --llvm-prefix /opt/homebrew/opt/llvm@22 \
    --llvm-prefix "$LLVM23" --adk-dir "$ADK" --host-cc /usr/bin/clang \
    --metal-provider "$SDK/runtime/device/metal.dylib" \
    --vulkan-provider "$SDK/runtime/device/vulkan.so" --work-dir "$ADK/measured"
~~~

`samples.csv` 保存负序号预热行、各段纳秒计时、传输量和逐轮摘要。
`results.json` 含各版目标文件、共用 IR、映像和 provider 的摘要与分位数。
`commands.json` 保存本机绝对工具路径，适用于本地复查。
