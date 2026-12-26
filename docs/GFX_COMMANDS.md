# 命令模板、优化与 AGC1 重放

[命令编译器](../stdlib/gfx_commands.aeth) 接收由宿主翻译的命令记录。资源与管线用宿主表中的整数 ID 表示。宿主负责记录参数块、着色器和资源的初始内容，并在重放时提供同一映射。AGC1 只存命令和动态参数，不含原生指针、程序或 GPU 内存快照。

## 调用

```sh
aethc-native build examples/graphics/commands.aeth --sysroot . --backend llvm -O2 -o /tmp/commands
/tmp/commands
python3 -B tests/graphics/commands.py --compiler "$(command -v aethc-native)" --work-dir /tmp/commands-test
```

[示例](../examples/graphics/commands.aeth) 在内存中捕获并重放两段计算。测试还会向工作目录写入独立生成的 `scene.agc`，通过 CPU 参考执行比较缓冲区、查询和外部副作用。

1. 按 [C 头文件](../runtime/graphics/gfx_commands.h) 填写 `AGCmd`。未使用字段置零。调用 `ag_cmd_compile(src,count,options,&plan)`，原始模式为 0，优化模式为 `AG_CMD_OPTIMIZE`。成功返回 0，失败返回负数并保留原输出指针。每个成功取得的计划须调用一次 `ag_cmd_drop`。
2. `ag_cmd_inputs`、`ag_cmd_count` 和 `ag_cmd_submits` 分别给出原始条数、输出条数和逻辑提交数。`ag_cmd_origin` 从输出位置映射到原始位置，`ag_cmd_reason` 解释每个原始位置发生的优化或局部回退。位置从 0 开始，越界返回 `UINT32_MAX`。
3. `ag_cmd_get` 展开单条，`ag_cmd_expand` 将静态模板一次复制到独立输出区，只修改预先记录的动态位置。返回值均为状态码。用 `ag_cmd_count` 确定记录容量。输入、输出和参数存储须互不重叠。
4. `AG_CMD_PARAM` 让 DISPATCH 的 a 或 STATE 的 b 成为参数索引。展开后相应字段为参数值，标志清零。DISPATCH 的 a 是外部 32 字参数块索引，b、c、d 为源、底图和目标视图 ID，e 是非零像素数。`ag_cmd_parameters` 表示所需参数向量的最小长度。
5. 对高频模板可用 `ag_cmd_cache_new(1..16)` 配合 `ag_cmd_cached`。缓存键为完整原始记录和选项。更换动态参数无需重新分析。命中次数由 `ag_cmd_cache_hits` 返回。主机串行管理引用和缓存。淘汰或 `ag_cmd_cache_drop` 不影响持有的计划。

## 优化范围

- 重复绑定只在已知状态相同且未失效时消除。状态和描述符槽号为 0 至 63。改变管线后保守失效。VARIANT 表示绑定通用管线 a。宿主保证在状态槽 b 等于 c 时，管线 d 与 a 行为等价。仅在静态值已知、下次重新绑定或段结束前状态不变且无未知操作时替换。特化管线由后端准备。
- CLEAR 和 COPY 默认保留。标记 `AG_CMD_LOCAL` 表示已验证范围、同尺寸整缓冲、无隐藏别名、写入次数不可观察。编译器跟踪 ID 0 至 255 的内容来源。源发生修改后不会把新复制误认为重复。绘制、计算、屏障和未知写入使内容推断失效。
- 普通 BARRIER 表示整个队列的执行与内存屏障。相邻重复屏障可合并。含额外语义的屏障、信号、查询和外部同步必须保留，使用 `AG_CMD_OPAQUE` 或外部操作记录。
- SUBMIT 只有标记 `AG_CMD_LOCAL` 才允许与同队列相邻内部提交合并。每段只允许普通 BIND、DISPATCH 和 BARRIER，且须先显式绑定。每个被合并的边界保留或插入一个完整屏障，后继段从空绑定状态重新分析。带呈现、外部信号、查询、资源释放、宿主观察或其他完成语义的提交不得标记为内部。宿主还须确保合批后的调度条数符合后端限制。
- 仅合并紧邻的内部渲染段。BEGIN 与 END 均须标有 `AG_CMD_LOCAL`，附件和渲染键相同，且每段独立绑定后绘制。此标记要求中间存取可省略，无清空、解析、布局转换或可观察边界。后端必须支持合并后的渲染语义。
- 未知操作、原子、查询、不支持的字段或 `AG_CMD_OPAQUE` 记录整条保留并清空分析状态。动态别名或未建模扩展使用该标志。宿主必须执行外部处理、走完整回退路径或明确报错。跳过未知操作会破坏重放语义。命令优化负责生成计划，实际 GPU 提交和完成由相应后端验证。

## AGC1 文件布局

所有整数均为小端无符号 32 位。头部依次为字节串 `AGC1`、头长度 24、记录长度 32、记录数、参数数、保留零。随后是每条记录的 `op flags a b c d e f` 八个字，末尾是参数向量。记录和参数分别最多 65,536 项，总长度必须精确等于 `24 + 32 × 记录数 + 4 × 参数数`。

`ag_cmd_capture` 返回所需字节数，输入无效返回 0。空目标或容量不足时不会写入。`ag_cmd_replay` 校验长度、结构、渲染段匹配和参数下标后编译，保留参数副本。重放计划传空参数和长度 0 使用捕获值，传新向量可覆盖。格式检查不能验证外部句柄、资源权限或设备限制。接入真实后端前应重新检查本次绑定。
