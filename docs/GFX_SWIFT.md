# Swift 宿主与 Metal 帧图

[host.swift](../examples/graphics/host.swift) 通过 AetherGraphics 的 Clang 模块调用 C ABI。编译独立示例只需 macOS Swift 工具链和包含 Metal 的图形 SDK。将 `PKG` 设为含 `sdk.json` 的目录。以下命令可以在源码树外运行。

~~~sh
PKG=$(cd "$PKG" && pwd -P)
out=$(mktemp -d "${TMPDIR:-/tmp}/aether-swift.XXXXXXXX")
mkdir -p "$out/tmp"
(
  cd "$out"
  TMPDIR=./tmp swiftc -O -module-cache-path ./tmp/swift -I "$PKG/include" \
    "$PKG/examples/graphics/host.swift" "$PKG/lib/libaether_graphics.dylib" \
    -Xlinker -rpath -Xlinker "$PKG/lib" -framework Foundation -framework Metal -o host
  ./host "$PKG/kernels/gfx_image.metal"
)
~~~

也可以静态链接图形库。双后端 SDK 的渲染器同时引用 Metal 和 Vulkan，即使宿主只使用 Metal，仍需链接并部署包内的 `libMoltenVK.dylib`。沿用上面的 `PKG` 和 `out`。

~~~sh
(
  cd "$out"
  set -- "$PKG/lib/libaether_graphics.a"
  if [ -f "$PKG/lib/libMoltenVK.dylib" ]; then
    set -- "$@" "$PKG/lib/libMoltenVK.dylib" -Xlinker -rpath -Xlinker "$PKG/lib"
  fi
  TMPDIR=./tmp swiftc -O -module-cache-path ./tmp/swift -I "$PKG/include" \
    "$PKG/examples/graphics/host.swift" "$@" -framework Foundation -framework Metal \
    -framework IOSurface -o host-static
  ./host-static "$PKG/kernels/gfx_image.metal"
)
~~~

库、头文件和着色器应来自同一套 SDK。移动 SDK 后须调整运行路径，详见[宿主部署说明](GFX_HOSTS.md)。以下源码树验证命令会在新目录构建本例所需的静态库子集，复制模块头文件并生成着色器、原始命令记录和 swift.json。

~~~sh
python3 -B tests/graphics/swift.py --compiler "$AETHC" \
  --devicec "$DEVICEC" --work-dir "$OUT/swift"
~~~

## 接入约定

- 示例中的 process 接受可选 MTLDevice、MTLCommandQueue、输入和输出 MTLBuffer。不指定设备时依次从队列、输入、输出推断，均未提供才选择系统默认设备。未传输入时填充固定测试图案。必须在同一设备上使用支持共享存储和跟踪危险的缓冲区。外部输入和输出须互不重叠，宿主先确保上一位写入者已完成。
- 本例读取紧密排列的直通 alpha BGRA8，按读 BGRA、预乘 alpha 的顺序输出 RGBA8。编译两个逐元素 pass，按实际 plan 的分组、标签和首尾绑定生成对应图像计划。此处只合并已经核对语义与次序的两个操作。任意 pass 的标签不能直接当成图像操作掩码。
- 输出首部保留 width × height × 4 字节，分离方案在后面额外放一帧临时数据，融合方案无需临时区。图计划和资源池按字节寻址，传入 AGView 前转成 u32 元素。示例在单个未提交的 Metal 帧中编码所有组，成功提交后才提交资源票据，明确未提交时回滚。返回值保持原生输出对象的强引用。
- 这是单帧、单所有者的命令行集成检查，等待真实 GPU 完成后再核对像素。连续呈现应复用 context、renderer、图计划、缓冲区和池，回调投递给事件线程。参见 [异步队列与资源轮换](GFX_POOL.md)。不要在主线程逐帧等待，也不要把 GPU 完成当成已显示。

在 Apple M4 用 Swift 6.4 实测 67 × 35 非整工作组输入。SDK 分配与宿主导入分别运行分离和融合方案。四次均逐字匹配全部 2,345 个像素，输出校验值 11234438220235802148。分离方案发起两次 dispatch，临时区 9,380 字节，融合方案一次 dispatch，临时区 0 字节。每次只提交一个命令缓冲区。外部方案直接导入两个缓冲区，运行时额外图像载荷分配及复制均为零。另验证短输入和同一缓冲区读写在提交前被拒绝。

## Cocoa-Way 接入原型的边界

只读参照 G2 历史实验的 Renderer/Presentation.swift。其 encode 已经用 bytesNoCopy 包装通过代际校验的 backing，持有现有设备和队列。若确需附加图像处理，可在取得该共享缓冲区后建立导入视图，按实际 stride、通道顺序和 alpha 选择计划，再把结果交给现有呈现路径。保留原有 backing 持有、epoch 校验、完成通知、drawable 和 ACK 顺序。已由片元着色器完成的通道转换不能重复执行，Wayland 实验强制不透明的处理也不能直接套用本例的预乘语义。标记和校验数据不属于像素区。

本例用独立的 Metal 计算命令缓冲区。它没有向已有的呈现编码器插入工作，也未替换 Venus、Guest 映射或显示协议。对只需直接采样的路径额外增加一次全幅计算可能更慢。以上是离线接入建议，未运行或修改 Cocoa-Way。
