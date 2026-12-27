# 0.4.1 原始数据与复核方法

[巩固报告](../../CONSOLIDATION041.md) · [安全报告](../../SECURITY041.md) · [消费清单](../../CONSUMERS041.md) · [固定规则](../../../tests/consolidation041/protocol.json)

本目录只保存本轮对照和验收记录。不存在新版公开发布资产。[receipts.jsonl](receipts.jsonl)固定 D5 到 D9 各版本的打包源码、manifest、Web 清单及各工具摘要。原始进程、驱动、请求和分组记录保留在外置工程卷。提交的记录去掉测试机器的临时绝对路径、进程号和一次性身份。文件摘要是原始文件的摘要，不能当成上游作者签名。

## 0.4.1 日用实测

在仓库根目录运行 `python3 -B tests/consolidation041/daily_receipts.py`。脚本只读本目录，按设备、后端、进程与轮次复算读回中位数，并检查 22q 层次、任务回收及调度选择。它不启动设备。重新实跑见[日用验收](../../CONSOLIDATION041.md#日用验收)。

- [daily-update.json](daily-update.json) 固定 `4354385` 的安装包和复验结果。`measured_manifest_sha256` 指向首次日用测量包。`changed_payloads` 列出清单中摘要变化的文件，设备目录仅有构建来源记录变化。`smoke` 来自两机普通终端 4,096 次采样。离线脚本复核记录之间的关系，实物仍需用 `dist.py` 验证。
- `daily-update.json` 的 `windows_native` 关联同一 `windows_rebuild` 指纹，记录安装、回滚、终端、资产加载和两卡结果。[Windows 22q 逐次对照](windows-daily-reference.csv)共 36 行。每卡、每后端、每种门数含 1 次 CPU FP32 和 2 次 Vulkan FP32，均与独立 CPU FP64 参考比较。`engine` 的 1 表示 CPU，3 表示 Vulkan。`package_quantum_sha256` 固定了包外的双卡核对脚本，原包未被改写。
- [daily.json](daily.json) 固定测量时的源码、SDK 摘要、两台主机的检查结果、Web 清单和 Windows 双构建。`gate` 是 `bc40dba` 的独立包，`daily` 是 `3df66b8`。这两轮的工具、标准库、复合库与文档改动列在 `changed_payloads` 和 `linux_changed_payloads`。两个 Linux 包使用同一驱动、设备库和内核镜像。`pressure` 是前一包的压力实验。版本字段相同的包应对照摘要。
- [linux-scale.csv](linux-scale.csv) 每行一次进程，按 `run/provider/backend/kind/q/count/rep` 区分。`cuda` 与 `10de` 分别用 RTX 3060 的 CUDA、Vulkan，`1002` 用 Radeon Vulkan。`gate` 每路 80 项，`daily` 针对变更重验每路 44 项，`pressure` 每路 3 项。各路包含重复的 CPU 对照，不能把行数解读为不同 GPU 电路数。`preflight_B` 是预算估计，`peak` 是设备计量峰值，`rss` 是进程驻留量，三者不同。空单元格代表该记录未采集。时间单位为 ns，内存与传输单位为 B。
- [linux-reference.csv](linux-reference.csv) 保留 54 次独立参考对照的误差。[linux-states.csv](linux-states.csv) 保留深档、交换和压力线路逐层指标，深档每个进程七行，共享进程时间。`analytic` 在 24、26、28q 使用解析参考。[linux-tasks.csv](linux-tasks.csv) 记录批内公平性、反馈、取消、恢复和快照大小。
- [linux-readback.csv](linux-readback.csv) 每个进程先预热一对，再交替测八对，保留原始顺序。`round=0` 的预热不计时。两档各自的汇总耗时是合并样本的中位数。降幅先对每个进程分别计算 `1 − median(4 MiB) / median(1 MiB)`，再取进程中位数。`10de-tight` 每个后端仅一个进程。
- [linux-schedule.csv](linux-schedule.csv) 和 [mac-schedule.csv](mac-schedule.csv) 使用各自设备的本次校准。`engine` 和 `best` 比较同一计算目标下实测的强制执行版本，`observed_ratio` 还会受调度和重复测量影响。Mac 表只含最终包。调度耗时不用于推断端到端显示延迟。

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

## Windows 实机数据

[原生工具与保护](windows-native.json)、[168 项规模记录](windows-scale.csv)、[检查点、预算和启动探针](windows-quantum.json)、[完整状态](windows-states.json)、[显存窗口](windows-readback.json)和[调度样本](windows-schedule.json)是追加的 Windows 数据。各组的版本与指标见[实测报告](../../CONSOLIDATION041.md#windows-x64-实测)。`windows-scale.csv` 中 `headroom_B` 是启动前探测到的可用内存，`ceiling_B` 为施加保留和试验上限后的额度。`rss` 为进程峰值工作集字节数，`peak` 为运行时设备队列的峰值字节数。完整状态的 `engine=1` 表示 CPU FP32，`engine=3` 表示 Vulkan，`repeat=0/1` 对应 GPU 默认和大窗口请求。调度器保留原始 `p95_ns` 字段以核对协议，三次热样本无法估计尾延迟。本文只比较每进程的中位数。

从检出根目录执行下面的命令即可复核六份文件。无需访问 Windows 或加载外部程序。检查包摘要关联、资源拒绝、不同预算的逐段提交数、调度缓存和各组配对的降幅。最后一列为耗时或字节数降幅百分比，负数表示增加。

~~~sh
python3 -IB - <<'PY'
import csv, json, sys
from pathlib import Path
from statistics import median
sys.path.insert(0, 'tests/consolidation041')
from vulkan_readback import verify as readback
from windows_schedule import verify as schedule
p = Path('docs/results/consolidation041')
def get(key):
    return json.loads((p / ('windows-' + key + '.json')).read_bytes())
kit = get('native')
pin = kit['candidate_pins']
assert kit['rebuild']['differing'] == [] and kit['rebuild']['files'] == 657
assert kit['candidate']['manifest_sha256'] == kit['rebuild']['manifest_sha256'] == pin['manifest']
assert all(s['status'] == 0 for s in kit['candidate']['stages'])
assert [len(s['exercises']) for s in kit['stream']] == [62,70]
with (p / 'windows-scale.csv').open(encoding='utf-8') as f:
    rows = list(csv.DictReader(f))
assert len(rows) == 168 and sum(r['status']=='passed' for r in rows) == 166
assert all(r['status']=='passed' or (r['run'],r['q'],r['count'],r['status']) ==
           ('apu','22','2','blocked') for r in rows)
assert all(r['retained'] in ('', '0') for r in rows)
for v, result in get('quantum')['pressure'].items():
    assert [(c['q'],c['status']) for c in result['cases']] == [(24,'passed'),(26,'skipped'),(28,'skipped')]
    for c in result['cases'][1:]:
        assert c['plan']['combined'] > c['memory']['budget'] and not c.get('rows')
for v, d in get('states')['devices'].items():
    a = [r for c in d['cases'] for r in c.get('rows',[]) if r['engine']==3]
    assert len(a)==12 and all(r['amplitudes']==4194304 for r in a)
    assert {k:max(r[k] for r in a) for k in d['gpu_maxima']} == d['gpu_maxima']
for mode in ('tight','paired'):
    d = get('readback')[mode]
    assert d['manifest'] == pin['manifest']
    for b, s in d['summary'].items():
        a = [readback(r['rows'],d['vendor'],True,r['first_large'],d['tight'])
             for r in d['runs'] if r['backend']==b]
        assert [median(t) for t in zip(*a)] == s['median_ns']
        assert median(100*(x-y)/x for x,y in a) == s['median_reduction_pct']
d = get('schedule')
assert len(d['runs'])==13 and d['kit']==pin
for r in d['runs']:
    s = r['summary']
    assert s['provider_sha256']==pin['sha256']['runtime/device/vulkan.dll']
    assert s['runtime_sha256']==pin['sha256']['aether-schedule.exe']
    assert sum(k.startswith('reject_') and v==2 for k,v in s['exit_codes'].items())==5
    result=schedule(r['bench'],s['vendor'],s['runtime_sha256'],s['readback'])
    assert all(s[k]==v for k,v in result.items())
for metric in d['local_to_shared']:
    def column(label):
        return [(r['bench'][metric] if metric in ('cold_ns','rss_peak_bytes') else
                 median(x[metric] for x in r['bench']['samples'][1:]))
                for r in d['runs'] if r['label']==label]
    a,b = column('local'),column('shared')
    assert len(a)==len(b)==6
    drop=median(100*(x-y)/x for x,y in zip(a,b))
    assert drop==d['local_to_shared'][metric]['paired_reduction_pct']['median']
    print(metric,median(a),median(b),round(drop,2))
PY
~~~

## 外置卷与原始记录

完整开发记录在 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/consolidation-041-20261227`，以下称为 `BASE`。`PROGRESS.md` 记录开始时间、候选变更、未通过的试验和复验。D1 在根目录，后续的 `final`、`candidate`、`verified`、`daily`、`validated`、`consolidated`、`qualified`、`integrated` 依次为 D2–D9。各自的 `raw` 存放试验，`logs` 存放命令输出。`integrated` 对应 macOS 开发包，Windows 独立构建和原始记录在同级 Windows 试验目录。后者的 `summary.py` 从 `raw` 生成上述六份结果，未追加到原有 macOS 样本索引。不要在已有结果目录内重复构建。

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
