# 0.4.1 原始数据与复核方法

[巩固报告](../../CONSOLIDATION041.md) · [安全报告](../../SECURITY041.md) · [消费清单](../../CONSUMERS041.md) · [固定规则](../../../tests/consolidation041/protocol.json)

本目录只保存本轮对照和验收记录。不存在新版公开发布资产。[receipts.jsonl](receipts.jsonl)固定 D5 到 D9 各版本的打包源码、manifest、Web 清单及各工具摘要。原始进程、驱动、请求和分组记录保留在外置工程卷。提交的记录去掉测试机器的临时绝对路径、进程号和一次性身份。文件摘要是原始文件的摘要，不能当成上游作者签名。

## 查找记录

| 对照 | 本目录内容 | 解释 |
|---|---|---|
| 同源旧程序、CPU 各阶段、模型 | [d5-history-v2](d5-history-v2.csv)、[d5-paired](d5-paired.csv)、[d6-paired](d6-paired.csv)、[d7-paired](d7-paired.csv)、[d7-strided](d7-strided.csv) | 通过 `run`、`workload`、`backend`、`contrast` 区分。历史表 AB 50 行是严格的跨版本比较，其余含优化前试验和交叉组。记录在 D5 整理，未在 D5 全部重跑 |
| 表示选择与转换 | [固定与自动](d5-choices.csv)、[状态变换](d5-transitions.csv)、[追测](d5-cpu-representation.csv)、[队列](d5-queue.csv) | 支持、拒绝、执行、观测与物化成本分列。`through_observation` 包括前序阶段。空白表示无此项或样本不足 |
| 量子执行 | [门顺序](d6-ordered.csv)、[同版变参](d5-sweep.csv)、[单项关闭与历史试验](web-ablation.csv)、[主机与设备](d6-host-device.csv)、[规模](d6-scale.jsonl)、[全振幅](d6-full-state.csv) | `web-ablation` 由 Web 复核时整理，也含原生 FP32、采样及设备试验。`scale` 行是从各组成功记录按试验展开的单次验收 |
| 显式合并与摘要 | [合并前后](d9-fold.json)、[原始计时](d9-fold.csv)、[观测与采样](d8-qtools.json) | 合并试验的第 0 个样本是首次执行，后 21 个用于驻留对照。摘要请求与全量读回要求不同 |
| 调度 | [D6](d6-decisions.csv)、[D8](d8-decisions.csv)、[D9](d9-decisions.csv)、[D9 分阶段](d9-selection-phases.csv)、[驻留](d9-resident.csv)、[重放](d9-policy.jsonl) | `selected_ns` 为自动选择的引擎在固定臂的实测时间。`auto_ns` 为另一次自动执行的实测。冷启动包含选择阶段，热执行使用驻留计时 |
| 解析与冷路径 | [解析](d8-parser.csv)、[逐轮输入结果](d8-json.jsonl)、[17 键追测](d9-json-17.json)、[身份计算试验](d8-profile-pilot.csv)、[D7→D8](d78-cold.csv)、[D8→D9](d89-cold.csv) | 两轮各有独立的 `cost-input.json`。不能跨轮直接相减。`d9-json-17.jsonl` 是追加试验的原始观察 |
| 复合后端 | [计算图](d8-graphs.json)、[D5](d5-direct.csv)、[D8](d8-direct.csv)、[D9](d9-calibration.csv)、[系统 SDK](d8-systems.json) | 字布局、ABI 确认、设备传输与自动选择分列。`selected/portable` 小于一表示被选方案耗时较少 |
| 编译和开发体验 | [D5](d5-compiler.csv)、[D7](d7-compiler.csv)、[自举](d7-bootstrap.json)、[JXZ](d7-jxz.csv)、[重算](d7-ad.json) | 区分阶段、冷或热、进程或会话。JXZ 记录保留预热标志，分组时排除预热 |
| Web 与原生消费者 | [D5 浏览器](d5-browser.csv)、[D8 浏览器](d8-browser.csv)、[含 Node 的 D8 对照](web-d8-extra.csv)、[GPU 批量追测](d9-batch.csv)、[兼容重放](d8-web-checks.json) | `d8-consumer-*.json`、`d8-web-*.json`、`d8-drift.json`、`d8-sdk-three.jsonl`、`d8-replay-three.jsonl`、`d8-ui-others.jsonl` 和 `d8-wamr.jsonl` 区分真实主机与故障注入 |
| 保护语义 | [有符号](d5-signed.json)、[无符号](d5-unsigned.json)、[契约](d7-contracts.json)、[系统接口](key-interop.json)、[OpenSSL 3](d6-provider3.json)、[OpenSSL 4 与流](d8-library.json)、[资源](d8-locker.json) | 用例覆盖结果与拒绝行为。标准向量、同底层库互读、系统实现互读分别解读。`d6-guest-protection.jsonl`、`d8-cross.json` 和 `d8-linux.jsonl` 区分链接和执行 |
| 发布内容 | [库存](d9-package-integrity.json)、[上游库](d9-runtime-origin.json)、[D8 差异](d9-changes-D8.json)、[旧附件](v033-assets.json)、[对照](d9-unmarked.json)、[签发](d9-veiled.json) | D9 保留一项 `review`。FileVeil 的部分验证与 ad hoc 代码签名不表示可信正式签发 |
| 联合成本 | [LLVM](d8-protection-llvm.json)、[C](d8-protection-c.json)、[逐轮](d8-protection.jsonl)、[流和服务汇总](d9-protection.json) | 正式测量剔除各自预热。旧格式只与相同保护级别比较，分块文件比较两种相同语义的写入策略 |
| 长测 | [服务启动](d9-admission.json)、[逐轮延迟](d9-requests.csv)、[常驻样本](d9-service.csv)、[Metal](d9-mixed.json) | 服务每轮每臂一个成功请求，探针单独记账。`d9-mixed-{soak,group,isolation,rebuild}.csv` 分列反馈窗口、并发组、隔离和重开记录 |

`C` 为冻结的 0.4 SDK 及其库，`D` 为该轮候选，`E` 为新驱动加旧库，`F` 为旧驱动加新库。`A` 与 `B` 使用同一份历史源码与库，分别由 0.3.3、0.4 编译。`G` 只在服务中使用，表示 D 启用认证装载。`review` 是调查标记。`ns`、`µs`、`ms` 分别为纳秒、微秒、毫秒，`bytes` 为字节，MiB 为 2²⁰ B。百分比字段 `drop` 为耗时降幅，`gain` 为吞吐增幅，`rise` 为增幅，需要结合字段看正负。未跨不同任务或精度算总分。

## 外置卷与原始记录

完整开发记录在 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/consolidation-041-20261227`，以下称为 `BASE`。`PROGRESS.md` 记录开始时间、候选变更、未通过的试验和复验。D1 在根目录，后续的 `final`、`candidate`、`verified`、`daily`、`validated`、`consolidated`、`qualified`、`integrated` 依次为 D2–D9。各自的 `raw` 存放试验，`logs` 存放命令输出。名称描述当时工作阶段，只有 `integrated` 对应本轮最终开发包。不要在已有结果目录内重复构建。

[samples.csv](samples.csv)索引本报告使用的原始记录，路径均相对于 `BASE`。同一文件可被多个表引用，`group` 用 `+` 连接。索引保留哈希与字节数，不把外置卷的可执行程序、数据库、凭据、外部工程或全部逐帧轨迹导入 Git。以下使用 Python 3.11 或更新版本，在本机现有检出内核对索引，并从一个已完成的试验重算分位与配对。

~~~sh
set -e
cd /Volumes/WINDOWS/work/AetherLang
BASE=/Volumes/WINDOWS/work/aetherlang-upgrade-work/consolidation-041-20261227
OUT=$(mktemp -d /Volumes/WINDOWS/work/check041.XXXXXXXX)
python3 -B - "$BASE" <<'PY'
import csv, hashlib, sys
from pathlib import Path
base = Path(sys.argv[1]).resolve(strict=True)
with Path("docs/results/consolidation041/samples.csv").open() as src:
    samples = list(csv.DictReader(src))
assert samples and len({r["relative_path"] for r in samples}) == len(samples)
for row in samples:
    p = (base / row["relative_path"]).resolve(strict=True)
    assert p.is_relative_to(base) and p.stat().st_size == int(row["bytes"]), p
    with p.open("rb") as f:
        assert hashlib.file_digest(f, "sha256").hexdigest() == row["sha256"], p
print(len(samples), "sample files checked")
PY
python3 -B tests/consolidation041/evidence.py -o "$OUT/cpu.csv" "$BASE/daily/raw/cpu-dx132ah5"
python3 -B - "$OUT/cpu.csv" <<'PYCOMPARE'
import csv, sys
from pathlib import Path
with Path("docs/results/consolidation041/d5-paired.csv").open() as f:
    expected = [r for r in csv.DictReader(f) if r['run'] == "cpu-dx132ah5"]
with Path(sys.argv[1]).open() as f:
    actual = list(csv.DictReader(f))
assert len(actual) == 250 and actual == expected
print("all 250 comparisons matched")
PYCOMPARE
~~~

原始索引覆盖 1,154 个文件，共 131,204,470 B。上述 250 行复算中有 12 行触发调查。其中 7 行比较的是内容相同的可执行文件（CE 或 FD），2 行直接比较基线与候选（CD），另 3 行是交叉替换。两条 CD 均为 P95，见[追测](../../CONSOLIDATION041.md#热点与贡献)。

在其他主机上没有相应本地原始目录时，可用[复现实验入口](../../CONSOLIDATION041.md#使用与复验)在新目录构建。需要原始 SDK 及目标硬件的结果不能靠读取表格重现。
