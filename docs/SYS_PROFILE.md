# 系统事件采样与调度选择

[接口](../runtime/systems/asys_profile.h) 使用独立静态库
`libaether_profile.a`，ABI 版本为 1。[实现](../stdlib/sys_profile.aeth) 不连接
虚拟机、图形驱动或功耗计。事件来自宿主，采集、导出与策略选择可以分时运行。

## 运行本机实例

`SDK` 为本机 Systems SDK 根目录。以下示例依赖 POSIX 线程，使用宿主进程内的
真实工作队列。它写入一个独立采集批次流和六种策略的实测记录表。

~~~sh
out=$(mktemp -d)
cc -std=c11 -O2 -pthread -I "$SDK/include" "$SDK/examples/profile.c" \
  "$SDK/lib/libaether_profile.a" -o "$out/profile"
"$out/profile" "$out/queue.avp" "$out/queue.avt"
"$SDK/bin/aether-profile" analyze "$out/queue.avp" --window-ns 250000
"$SDK/bin/aether-profile" select "$out/queue.avt" balanced > "$out/plan.json"
~~~

`select` 输出的静态计划包含工作负载 ID、候选 ID、批量、线程数、GPU 分担百分比、
融合、队列深度、等待方式、通知合并和执行计划缓存选项。运行时可用
`avp_select` 做相同选择。只有宿主可启用候选。部署前应核对工作负载和执行环境
仍匹配，按本地已验证的 ID 和配方执行。设备、驱动、输入规模或语义变化后重新建档。

## 低成本采集

每个采集器由一个写入者串行操作，例如每个 vCPU 使用一个采集器。宿主负责提供
同一时钟域内单调不减的纳秒时间戳。用 `avp_new(workload, origin, period, capacity)`
预分配 1 至 65,536 个 48 字节事件槽。非零工作负载 ID 应同时标识场景与环境。
`AVP_LOCAL` 表示本机采集，`AVP_EXTERNAL` 表示外部运行时输入，
`AVP_FIXTURE` 表示合成数据。一个采集器只接受一种来源。

- 只需发生次数时调用 `avp_count`。提供详情时调用 `avp_record`，它已包含一次计数，
  同一事件无需重复调用。两者都不执行时钟读取、锁操作、分配或热点分析。
- 每种事件独立保留第一条，随后每 period 条保留一条，最大周期 1,048,576。
  缓冲满时返回 `AVP_DROPPED`，保留准确计数并放弃新样本。
  `avp_stats` 提供累计计数、详情事件数、过滤、丢样、导出和排队数量。
- 在热路径之外调用 `avp_export`，指定每批上限。传 NULL 查询字节数。
  成功写入后才回收对应槽。宿主按导出顺序保存各批，不能拼接不同采集器；
  `avp_drop` 释放采集器。输出缓冲不得与输入或内部状态重叠。

### 事件约定

source 标识设备、线程或队列，key 由宿主稳定分配。地址与路径可先映射为匿名 ID。
下表的编号对应报告中 counts 和 sampled 数组的下标，0 保留。

|编号|类型|使用的字段|
|---|---|---|
|1|VM Exit|key 为退出原因或执行路径|
|2、13|中断、通知|key 为通知目标，允许合并才设置 AVP_MERGEABLE|
|3|MMIO|key 为寄存器，value 为值，写入设置 AVP_WRITE|
|4|定时器|key 为定时器 ID|
|5、7|队列深度、内存压力|value 为待处理数或当前压力字节数|
|6|设备延迟|duration_ns 为请求完成耗时|
|8、9|CPU、GPU 使用率|value 为 0 至 10000 的基点值，缺测输出 null|
|10|线程唤醒|value 为恢复时可处理工作数，零表示空唤醒|
|11|锁等待|duration_ns 为等待耗时，宿主可标注 AVP_AVOIDABLE|
|12|帧截止时间|value 为预算纳秒数，duration_ns 为实际耗时|
|14|可批量请求|key 为同类请求，宿主确认可合并后设置 AVP_MERGEABLE|
|15|内存访问|key 为字节地址，按 4 KiB 页聚合|

`avp_analyze` 离线汇总观察值。重复 MMIO 只说明相邻操作的地址、值和方向相同。
同一来源、类型和 key 的相邻合并候选还需同时具备宿主许可，且不含
`AVP_BARRIER`。默认时间窗口为 250 微秒。采样缺失、丢弃、计数与样本不一致、
未完全导出或热点表溢出时，设置 `AVP_PARTIAL` 并抑制相邻关系建议。
热点表使用 2048 个槽，每个键最多探测 16 次，未跟踪次数单独列出。
CPU 和 GPU 均有样本且平均利用率相差至少 30 个百分点时提示复查负载分配。
这些提示不会消除设备操作，也不会自动改变同步规则。

## 按实测选择

每次最多 64 个不同 ID 的候选。每个配方须设置 `AVP_VERIFIED` 并提供真实试验的
任务数、轮数、总耗时以及 P50、P95、P99。过滤条件包括来源、工作负载、允许的
GPU 路径、最大线程数与深度、最少轮数和任务数，以及可选 P99 上限。
无合格候选时返回 `AVP_NO_MATCH`。运行期只在统计周期结束后重新排名。

模型输入按下标依次为 CPU 纳秒、GPU 纳秒、传输字节、缓存缺失次数、唤醒次数、
提交次数、跨进程通信次数、跨虚拟机通信次数、动态编译纳秒、空闲纳秒。
`known` 的每一位标识已观测或确认等于零的量，未知量保持零且不设位。
`AVP_MODEL` 对已知输入按宿主给出的非负整数权重求和，除以任务数向上取整。
缺少带权输入会排除候选。模型只报告相对分数。若有同一口径的真实功耗计，
可提供整轮的 `energy_nj`，选择 `AVP_METER` 或 `--meter`。
缺少读数时不自动改用模型。合成测试的纳焦值只列在 fixture 字段。

每个指标的名次为严格优于该候选的合格候选数量。按下表求加权名次和，越小越好。
平分时依次取更低 P99 和更小 ID。表中间隔为每任务平均耗时，CPU 为每任务
CPU 时间，唤醒为每百万任务唤醒数，成本取本次统一选择的模型分或每任务纳焦。

|目标|名次权重|
|---|---|
|performance|间隔 1|
|low-latency|P99 1|
|balanced|间隔 4、P95 3、成本 3|
|energy-saving|成本 1|
|background|CPU 4、唤醒 3、成本 3|
|battery-powered|成本 6、唤醒 2、CPU 2|
|headless|排除需显示的配方，间隔 5、成本 3、CPU 2|

AVP1 批次使用 8 字节前缀、192 字节累计快照及定长事件。AVT1 测量表由
`avp_trials_write/read` 保存和恢复，每份包含请求参数和测量记录。
两种格式限本版小端 64 位 ABI，均无指针或可执行代码。分析工具接受最多 64 MiB
的有序 AVP1 数据，校验记录长度、批次序号和计数一致性。

## 复验和解释

~~~sh
out=$(mktemp -d)
python3 -B tests/systems/profile.py --compiler "$AETHC" --work-dir "$out/source"
python3 -B tests/systems/profile.py --sdk "$SDK" --work-dir "$out/package"
~~~

[本机队列](../examples/systems/profile.c) 每组测三轮，每轮分 12 批投递 192 个
CPU 任务，批间请求休眠 750 微秒。逐个检查输出，最近秩计算排队至完成的延迟。
线程 CPU 时间与空闲段墙钟时间会重叠。信号次数和真实条件变量返回次数分别统计。
主动发送一次无任务信号，用于检查空唤醒。单独的跟踪轮次不进入策略排名。
示例模型权重为每工作线程 CPU 纳秒 1 分、每次唤醒 2000 分、每次通知提交 100 分，
仅演示可调整的相对成本。示例没有取得功耗计或 GPU 数据。

`profile.json` 保存原始时间、选择结果及独立排名校验。计数测试记录 100 万次调用，
事件测试记录预热后的 65,536 次写入，不计宿主取时成本。VM Exit、MMIO、GPU
和计量路径使用明确标识的合成夹具。本地线程测量不代表真实虚拟机或电池续航。
