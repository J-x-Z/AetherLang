# 图像传输与实际复制量

[gfx_transfer.aeth](../stdlib/gfx_transfer.aeth) 与 [gfx_transfer.h](../runtime/graphics/gfx_transfer.h) 接受已经由宿主验证的资源视图。支持单平面 RGBA8 和 BGRA8、相同宽高、独立行跨度和同坐标半开损伤矩形。仅交换红蓝通道，不改变色彩空间、透明度语义或缩放。其他图像操作交由图像计划处理。局部写入要求宿主已在目标中保留未损伤区域的有效内容。

## 选择与执行

1. 宿主固定两个端点到操作完成，填写物理存储标识、当前代际和租期。同一对象的别名须使用同一个标识。bytes 覆盖完整分配，offset 和 alignment 按字节，stride 按 u32 像素，mapped 指向分配起点。宽高上限各 16,384，最低对齐 4 字节。请求中提供预期代际、当前非零 frame、当前所有者、实际设备能力及矩形。写操作要求输入可读、目标可写，完整视图范围不可重叠。
2. 调用 ag_transfer_plan。空矩形返回 IDLE。允许 BORROW 且存储、代际、偏移、格式、行跨度均匹配时，消费者必须可读。device 为 0 表示 CPU 消费，非零指定 GPU 设备。依据已验证的目标视图返回 REUSE、IMPORT 或 MAP。借用不会使目标成为独立副本，必须延长原租期。
3. 需要独立目标时，只有两端都在指定设备绑定、满足设备对齐且声明可执行该内核，才会选择 GPU_COPY 或 GPU_FORMAT。把计划的 src_word/src_words 和 dst_word/dst_words 配给对应 ag_metal_view 或 ag_vk_view，绑定本 SDK 的 gfx_image 内核，传入 params 和 pixels，未使用的 base 可与输入相同。宿主仍须验证后端最大范围、分组、队列和提交结果。
4. 缺少对应 GPU 能力且两端可由本机 CPU 访问时，显式允许 CAN_CPU 可选择 CPU_STAGE 或 CPU_FORMAT。调用 ag_transfer_cpu 会重新校验并实际执行，连续全行可合并为一次 memcpy，其他情况只写所选行的有效像素。CPU 执行函数拒绝 GPU 计划。若已确认没有提交，宿主可以清除 GPU 能力并重新规划。没有合法路径时返回 UNAVAILABLE，输出保持原状。
5. 在真实执行、必要的缓存维护及同步结束后，对清零的 AGTransferStats 调用一次 ag_transfer_account。成功传 0，按路径累计 completed、copies、bytes 和 avoided。最终失败只增加 failed，等待事件时无需记账。计数溢出拒绝整次更新。所有描述符、输出和统计结构由一个串行所有者管理，不能与图像字节重叠。

## 地址空间与同步

- CPU_PRIVATE 要有本进程有效地址。GPU_PRIVATE 禁止 CPU 映射。SHARED、HOST_GUEST 和 EXTERNAL 的 mapped 必须配 MAPPED，并且宿主真实持有映射或锁。GPU_BOUND 表示已经获得同设备可用的绑定。外部或跨 Guest 的 GPU 视图还需 IMPORTED。一个 FD、opaque handle、远端地址或统一内存设备标志都不能作为访问证明。
- IMPORTED、EXPORTED、ACQUIRED 需要 VERIFIED。HOST_GUEST 和 EXTERNAL 还需 EXPLICIT、正的 required 及匹配的已验证映射、导入或导出状态。两个端点各自比较 completed 与 required，不能跨队列比较。不同 owner 需已完成所有权移交，acquired_by 匹配请求方。完成后按 RELEASE_SRC、RELEASE_DST 归还相应租约。共享同一租约时去重。
- 共享存储要么 COHERENT，要么宿主先按原生协议完成缓存维护并设置 CACHE_READY。非一致目标的 CPU 写入还需 CAN_FLUSH 和执行后的 FLUSH_DST。GPU 与 CPU 的可见性、原生队列族转换及外部信号仍由后端保证。WAIT 表示尚未就绪，STALE 表示已过期。租期必须实际延续到最后一次完成及外部释放。参见 [资源池和异步回收](GFX_POOL.md)。
- Apple 共享 MTLBuffer 可通过 ag_metal_import 获取绑定。单平面 IOSurface 现有 ag_metal_from_surface 与 ag_metal_to_surface 在锁内复制指定字节，不应登记为直接导入。Vulkan 的 ag_vk_import 接受已经绑定且满足上下文要求的 VkBuffer。DMA-BUF 的 FD 导入、格式修饰符、内存类型、CPU 访问同步和所有权交接须先由真实平台适配层完成。本模块不解引用任何外部句柄，不替代原生驱动调用。

## 验证与统计口径

~~~sh
python3 -B tests/graphics/transfer.py --compiler "$AETHC" --work-dir "$OUT/transfer"
python3 -B tests/graphics/transfer.py --compiler "$AETHC" --devicec "$DEVICEC" \
  --work-dir "$OUT/transfer-metal"
~~~

使用两个空目录。第一条运行 C 和 LLVM 两后端，第二条在 macOS 同时验证真实 Metal 导入及执行，输出 transfer.json 和原始命令。Apple M4 每个后端通过 512 个随机矩形、28 个拒绝用例及统计溢出检查。对所有目标逐字节验证，包括边界、行尾和未选中像素。

| 路径 | 逻辑复制次数 | 实际处理的图像载荷 B | 相对整幅少移动 B |
| --- | ---: | ---: | ---: |
| CPU 同格式局部复制 | 256 | 46,516 | 264,524 |
| CPU 局部通道转换 | 256 | 54,832 | 244,864 |
| Metal 已验证导入复用 | 0 | 0 | 3,116 |
| Metal 局部复制 | 1 | 1,452 | 1,664 |
| Metal 局部通道转换 | 1 | 1,452 | 1,664 |

一次矩形物化计为一次逻辑复制，spans 表示连续 CPU 片段、处理行数或 GPU dispatch 数。字节按写入的像素数乘 4，比较基准为每次整幅物化。借用、映射和导入仅在底层没有隐藏复制时可登记为零。表中 Metal 为 41 × 19 图像的 33 × 11 区域，导入操作与两次 GPU 工作分别计量。没有把逻辑字节当作物理总线流量，也未包含外部生产者、显示、参数和元数据的流量。
