# 原生训练、混合量子层与端侧推理

训练器、特征层、优化器、模型读写和离线推理均在 AetherLang 程序里运行。普通示例只用 CPU 和平台 C 数学与文件接口。Python 用于可选的批量对照、外部框架和网页构建。以下命令从仓库根或 POSIX 开发包目录执行，`AETHC` 指向匹配的自举编译器，`OUT` 是新建的可写工作目录。

## 从数据到测试集

```sh
mkdir -p "$OUT"
"$AETHC" build examples/learning/train.aeth --sysroot "$PWD" --backend llvm -O2 -o "$OUT/train"
"$AETHC" build examples/learning/deploy.aeth --sysroot "$PWD" --backend llvm -O2 -o "$OUT/deploy"
for k in 1 2 3 4 5; do
    "$OUT/train" fit 1 "$k" 11 32 "$OUT/$k.train" > "$OUT/$k.jsonl"
    "$OUT/train" export "$OUT/$k.train" 1 "$OUT/$k.anm"
    "$OUT/train" score "$OUT/$k.anm" 0 0 7114 1
done
"$OUT/train" score "$OUT/3.anm" 256 40000 7114 1
"$OUT/train" score "$OUT/3.anm" 256 40000 7114 1 --joint
"$OUT/train" resume 1 "$OUT/3.train" 8 "$OUT/resumed.train"
"$OUT/train" fit 3 6 11 32 "$OUT/bars.train"
"$OUT/train" fit 4 7 11 32 "$OUT/attention.train"
```

`fit TASK MODEL SEED EPOCHS FILE [BUDGET_NS]` 从头训练。`resume TASK FILE EPOCHS OUT` 追加指定轮数。`export FILE PRECISION OUT` 去掉优化器和续训状态，精度 1、2、3 分别表示 FP64、FP32、对称 INT8。`score FILE SHOTS FLIP_PPM SEED REPEATS [TRIALS] [--joint]` 读取固定测试集。每次 trial 重置采样流并重放相同输入，内部 repeats 共享该采样流，默认只有一个 trial。首行含模型加载耗时，后续行只重测同一个已加载模型。计时重复不能扩大统计样本数。每个 trial 最多重复 10,000 次，所有 trial 合计也受此上限约束，trial 数最多 32。

`data TASK SPLIT` 输出标签和特征。数据由[固定生成器](../examples/learning/samples.aeth)生成，不下载样本。分区 0、1、2 分别有 128 个训练样本、48 个验证样本、128 个独立测试样本。五个训练种子共享数据划分，均未搜索超参数。学习率 0.025，AdamW 权重衰减 0.001，梯度范数上限 2，批量 16，默认 32 轮。每一轮记录训练与验证损失、正确数、梯度方差和累计训练时间。主要结果使用最后一轮。

| 任务 | 模型编号与形状 | 参数 |
|---|---|---:|
| 1 双月形、2 衰减振子相邻两次位置观测 | 1 是两输入、三隐单元、tanh 的 MLP。2 是相同角度投影的四通道正弦层 | 13 |
| 1、2 | 3 是四线混合层，4 关闭纠缠，5 冻结同分布初始化的随机量子层 | 13，冻结后可训练 5 |
| 3 带噪声的横条与竖条 | 6 是 5×5 输入、四个 2×2 卷积核、ReLU、平均池化与二分类头 | 25 |
| 4 定位标记位置的符号 | 7 是短序列、二维 Q/K/V、掩码注意力与二分类头 | 15 |

## 算子、求导与所有权

按需导入 [nn](../stdlib/nn.aeth)、[nn_ops](../stdlib/nn_ops.aeth)、[nn_model](../stdlib/nn_model.aeth) 与 [nn_training](../stdlib/nn_training.aeth)。训练算子用 CPU FP64。支持线性层、ReLU、tanh、sigmoid、正弦、稳定 softmax 交叉熵、层归一化、训练与评估两种 Dropout、SGD、AdamW、裁剪、二维卷积池化与注意力及其反向计算。模型封装使用固定的七种结构和参数登记表，最多 12 个参数块、256 个标量。原始 `NNSpan` 由调用者持有，除接口明确许可外，输入、输出与临时区间应有效且不相交。`nn_open` 对应一次 `nn_close`。不要把同一个可变模型交给多个工作线程。

[autodiff](../stdlib/autodiff.aeth) 对可微张量操作记录一个有序图。`ad_variable` 按逻辑顺序复制视图，`ad_value` 与 `ad_gradient` 只借出图内存。`ad_jvp` 写前向切向量，`ad_vjp` 传播余切向量，累积模式只保留上次反向传播的叶子梯度。前向和反向共享工作区。一个节点被多条路径引用时，反向贡献相加。`ad_stop_gradient` 切断导数。`ad_linearized` 为给定输入点记录小型稠密雅可比，适合自定义算子。`ad_mark` 和 `ad_release` 可以释放后缀再由调用方重算，释放后的借用和节点编号立即作废，编号可能被复用。最终调用 `ad_free`。复杂视图和设备张量边界见[张量规范](TENSOR04.md)。

`ad_abs2_pairs` 把交错的实部和虚部看成两个实变量，针对实损失返回 `(∂L/∂x, ∂L/∂y)`。若写成复数，这是 `2 ∂L/∂conj(z)`。不假设全纯。可训练分类头、卷积和注意力使用各自的解析反向计算。量子链路实际创建图节点并执行 VJP。没有自动微分任意用户函数或自动混合精度训练的承诺。

### 用检查点换取较低的内存峰值

对长链先用 `ad_mark(t)` 记录边界，在一段纯计算后调用 `ad_checkpoint(t,mark,x,w)?`。这里 `x` 和 `w` 是边界之前的两个输入。只有一个输入时传两次相同编号。使用返回的新编号继续构图，旧后缀的节点和借用全部失效。输入必须保持只读。普通图沿用原来的执行路径。

```aether
let mark:u64=ad_mark(t);
let h:u64=ad_mul(t,x,w)?;
ad_tanh(t,h)?;
let y:u64=ad_checkpoint(t,mark,x,w)?;
let loss:u64=ad_sum(t,y)?;
ad_backward(t,loss)?;
```

压缩时留下末值和运算顺序，反向或前向传播时重建这一个片段。相邻片段可以串联。只重放加减乘、矩阵乘和批量矩阵乘、求和、tanh、平铺拼接、复数模方。外部第三输入、片段内新变量、停止梯度、嵌套检查点及自定义线性化返回 `AD_REPLAY`。采样、设备调用等外部操作应在片段外完成。检查点创建失败保留原图。带检查点的图暂存梯度，重算失败时原梯度、借用地址和上一次求导方向仍有效。数值顺序和共享权重的累积顺序保持不变。

[回归程序](../tests/regressions/learning04/checkpoint.aeth)覆盖 96 层、每层 4096 个 FP64 元素、共享权重和每 8 层一次检查点。M4 上保留节点从 198 减至 18，跟踪的请求堆峰值从 13,009,480 降到 2,872,216 字节。独立进程峰值 RSS 中位数从 14,647,296 降到 4,521,984 字节。自举 LLVM -O2 的整次运行从 13.874 升至 20.718 毫秒，C 从 14.186 升至 21.007 毫秒。各预热一次后交替运行九次，包含三次反传、两次前传、解析解对照和进程启动。堆统计来自另编的分配跟踪版本，排除跟踪器本身和系统库。此处应按内存需求选择是否重算。

种子与自举各自的 C、LLVM 路径都对齐了全部 8192 个偏导数，并逐个注入 68、71、68 个分配失败点，分别覆盖梯度累积、借用旧梯度做种子的 JVP 和再次反传。四组最终跟踪到的存活字节均为 0。源码树中运行 `python3 -B tests/engineering04/checkpoint.py --compiler "$AETHC" --seed "$SEED" --sanitize --repeats 9 --work-dir "$OUT/checkpoint"`。

## 混合层的实验条件

- [QLayer](../stdlib/quantum_layer.aeth) 从全零态开始。每线输入为弧度，示例的第 i 个输入角是 `1.35 (x₀ cos(π i/q) + x₁ sin(π i/q))`。先施加 RY 编码，随后两次按相反方向串联相邻 CNOT，每次串联后再逐线做可训练 RY。输出逐线 Pauli Z 期望，经经典线性头和 sigmoid 得到概率。对照正弦层使用 `sin(angle + a) cos(b)`。计时包括每行投影与编码。
- 通用层 API 允许 1 至 12 线、1 至 4 层和显式状态池预算。这是局部雅可比和工作区策略，其他模拟器有独立预算。`tied` 按线跨层共享参数，参数平移逐次处理每个门的出现，再累加到同一个槽。[AD 接口](../stdlib/autodiff_quantum.aeth)可选择 `QL_SHIFT` 或 `QL_ADJOINT`。当前只对无测量、无反馈、无噪声的这类精确酉线路提供梯度。大量任务更适合直接使用现有 vQPU API。
- 标量分类头用 `ql_vjp(layer,x,n,weights,m,y,grad)` 将余切合成一个加权观测量。一次正向、一次伴随同时得到全部 m 个未加权特征和 n 个输入及旋转槽的导数。两个输出互不重叠，均不能与任一输入部分重叠。形状错误或预算不足时保留调用者输出。`ad_quantum_linear` 接受依次排列的角度、旋转参数、头权重和偏置，记录标量节点。其导数依次为 `Jᵀw`、特征和 1，返回的特征为值副本。多输出、共享参数或需要显式矩阵时仍可用 `ql_eval` 与 `ad_quantum`。
- 训练统一用精确期望。示例的四线混合模型每个训练种子、每个数据集有 4,096 次前向线路和等量反向扫描，另有 1,536 次验证线路。冻结模型训练只需 4,096 次前向。原对照协议在评估时加入逐线独立边缘采样，每线 256 shots，可再叠加 4% 对称读出翻转。一次 128 样本评估为 131,072 次单比特抽样。所有采样开销均为本地模拟器数据。
- `--joint` 同时读出所有 Z，计数单位为完整位串。四线同样每线 256 次，只需 32,768 个位串。`nn_joint` 只支持推理，要求非零 shots。`ql_readout` 与 QISA 的末端采样共享 `qu_readout`。先把一次性状态的振幅区转为补偿累加的概率表，`qu_draw` 按 [0,1) 等概率数搜索，位 0 为最低位。表独占一份状态租约，用完调用 `qu_readout_close`。中途测量、反馈和复位继续走逐步模拟。每次读出后按比特独立翻转，翻转概率为零时仍消耗同样数量的随机数，方便与有噪声的结果配对。

在 `train fit` 或 `train resume` 末尾追加 `--full-jacobian` 可重放原来的四次伴随实现（16,384 次前向和等量反向）。ANM1 格式相同。两种求和顺序可能在末位不同，逐字节续训应保持算法、平台和数学库一致。两任务各五个种子、含纠缠及去掉纠缠共 20 对训练，最大损失差低于 2.23×10⁻¹⁶，检查点参数与优化器矩差低于 1.56×10⁻¹⁵。单独交错计时（种子 11，预热一轮完整训练后各五次）双月更新用时从 20.227 降到 7.519 ms，振子从 20.249 降到 7.588 ms，二者的状态池峰值均为 608 字节。

## 实测与推荐

在 Apple M4 上用自举编译器、LLVM、`-O2`、单线程 FP64。种子 11、23、47、83、137。表中为五次训练的测试集平均准确率，时间分别为每次训练的平均更新用时，以及单进程预热一次后五次 128 样本评估的中位数再跨种子取平均。训练计时包含洗牌、前反向和优化器。生成、每轮验证、曲线输出和保存单列或计入总时间。同时间对照用每个对应种子的混合模型更新用时作为预算，在第一个达到预算的完整轮停止，实际为 836 至 925 轮。受系统负载影响，该列不要求跨主机复现相同轮次。

| 模型 | 双月准确率 | 振子准确率 | 双月更新 ms | 振子更新 ms | 双月评估 µs | 振子评估 µs |
|---|---:|---:|---:|---:|---:|---:|
| MLP | 91.09% | 77.34% | 0.266 | 0.282 | 4.2 | 5.0 |
| MLP 同时间 | 97.97% | 78.75% | 7.501 | 7.582 | 4.6 | 4.8 |
| 正弦 | 90.63% | 81.56% | 0.479 | 0.475 | 7.6 | 7.4 |
| 混合 | 94.38% | 80.00% | 7.498 | 7.577 | 60.6 | 60.2 |
| 去掉纠缠 | 90.47% | 80.63% | 6.889 | 6.848 | 52.8 | 53.2 |
| 冻结量子层 | 77.81% | 71.88% | 2.003 | 1.987 | 60.2 | 59.8 |

同种子配对、双侧 t 区间、自由度 4。混合层相对同轮次 MLP 的差值为双月 +3.28 个百分点（95% 区间 −0.31 到 +6.87）、振子 +2.66（−8.56 到 +13.88）。相对同时间 MLP 分别为 −3.59（−12.53 到 +5.34）和 +1.25（−9.82 到 +12.32）。这里只有五个初始化，区间没有计入重新划分数据的不确定性。独立边缘采样使两任务的混合准确率降到 93.59% 和 79.69%，叠加读出误差后均值相同，评估约 239.4 至 241.2 µs。最大训练进程 RSS 为 1,802,240 字节。**日用首选经典模型**。该实验未发现跨任务、等预算的稳定优势，不能据此推断物理量子加速。

对同一批已冻结模型做补充评估，已有完整训练目录时只运行第二条命令。

```sh
python3 -B tests/engineering04/training.py --compiler "$AETHC" --work-dir "$OUT/study"
python3 -B tests/engineering04/joint.py --compiler "$AETHC" --work-dir "$OUT/joint" --models "$OUT/study"
```

五个种子下全量混合模型联合采样的双月、振子准确率为 94.69%、79.84%，加入 4% 读出翻转后为 94.53%、79.84%。无纠缠模型在振子上为 80.31%、80.94%。三种量子模型共 60 组，独立标量参考复算了 1,966,080 个位串对应的预测，分类正确数逐组一致，最大平均损失差 1.12×10⁻¹⁶ 以内。每批 128 行推理的中位时间 857 µs，含一轮预热和五轮计时共模拟 11,796,480 个位串。联合采样还要生成四个读出翻转随机数，位串数更少并不保证更快。两项实验的随机流不同。

CNN 和注意力在各自的简单合成任务上均达到 100%，只说明这些小任务可学。独立 PyTorch FP64 重放六个模型的 32 轮更新，最大损失差 3.89×10⁻¹⁶ 以内，最大参数差 3.56×10⁻¹⁵ 以内。量子层 10 种配置、1,046 个雅可比分量，中心差分最大绝对偏差 9.68×10⁻¹¹ 以内，另有 199 个加权导数，和参数平移、PyTorch 的最大偏差分别小于 6.00×10⁻¹⁵、3.45×10⁻¹⁵。详见 `tests/engineering04/{training,curves}.py` 和 `scripts/engineering04.py references`。基线训练只需原生工具链，独立参考需要另装 Python 依赖。

## ANM1 与部署

[格式读写](../stdlib/nn_format.aeth)使用小端整数和 IEEE 754。长度上限 8,192 字节。载入时先限定总长、版本和数量，再与内建结构逐块核对。拒绝多余数据、布局不匹配、非有限值及未知算子。文件不能声明宿主回调。

- 64 字节头依次为四字节 `ANM1`、十一个 u32（版本 1、总长、算子集 1、模型编号、宽度、输入数、精度、块数、参数总数、是否检查点、`dataset << 16 | 1`）、两个 u64（轮数和洗牌状态，只读导出置零）。
- 每个块的 48 字节表项为零填充的 16 字节名称、六个 u32（名称编号、元素偏移、行、列、是否训练、行主序 1）和 FP64 比例。表后紧接全部权重。INT8 逐块对称量化，范围 −127 到 127，其他精度比例为 1。
- 可选的训练状态仅允许 FP64，含 32 字节的步数、两个衰减乘积、算法编号与版本，后接每个参数的两个 FP64 矩。继续训练需使用相同数据和超参数。
- 末尾 32 字节为前面内容的 SHA-256。它能检出意外损坏，无法鉴别发布者。分发请按[受保护发行流程](PROTECTED_RELEASES.md)认证后才解析。`nn_load(path,false)` 丢弃优化器状态，`nn_load(path,true)` 要求有效检查点。七种结构的中途保存再续训都和连续训练得到相同权重与优化器状态。

```sh
"$OUT/train" export "$OUT/1.train" 2 "$OUT/float.anm"
"$OUT/train" export "$OUT/1.train" 3 "$OUT/int.anm"
"$OUT/deploy" predict "$OUT/float.anm" fp32 '{"rows":[[0.25,-0.5]]}'
limit=$("$OUT/train" data 1 0 | LC_ALL=C awk '{for(i=2;i<=NF;i++){v=$i<0?-$i:$i;if(v>m)m=v}} END{printf "%.17g",m}')
"$OUT/deploy" predict "$OUT/int.anm" int8 '{"rows":[[0.25,-0.5]],"calibration":'"$limit"'}'
"$OUT/deploy" export "$OUT/float.anm" "$OUT/mlp.onnx"
"$OUT/deploy" import "$OUT/mlp.onnx" "$OUT/roundtrip.anm"
"$OUT/deploy" predict "$OUT/roundtrip.anm" fp32 '{"rows":[[0.25,-0.5]]}'
"$OUT/deploy" bench "$OUT/float.anm" fp32 1500
```

文件精度与计算模式分开选择。普通 `train score` 解码到 FP64。`deploy` 的专用路径接受宽 1 到 12 的两输入 MLP，批量 1 到 128。INT8 点积用 i32 累加，非线性用 FP32，输入绝对上限只从训练集取得，返回 `clipped` 数。两任务各五个种子，FP64、FP32、INT8 权重文件分别为 392、340、301 字节。FP32 和 INT8 平均测试准确率 84.22%、84.30%，相对 FP64 最大概率差分别为 1.39×10⁻⁷ 和 0.0601 以内。两种模式各 50 轮独立计时，每轮一次预热后重复 1,500 次，128 行一批的中位时间为 1.066 和 1.679 µs，约为每秒 1.20 亿和 7,620 万行。加载、准备和 JSON 输出单列。这个微型网络上 INT8 节省空间，速度更慢，概率偏差也更大。

[ONNX 入口](../stdlib/onnx_mlp.aeth)只实现 [IR](https://onnx.ai/onnx/repo-docs/IR.html) 8、标准 opset 17 的 FP32 单图，`[N,2] → MatMul → Add → Tanh → MatMul → Add → Sigmoid → [N,1]`。大小上限 65,536 字节。ONNX 不携带本地训练数据编号，导入后用 `predict` 指定输入。按数据编号生成测试集的 `bench` 只接收含该编号的原生文件。外部数据、额外节点、属性、自定义域及其他网络均拒绝。用 [ONNX Runtime](https://onnxruntime.ai/docs/api/python/api_summary.html) 复核，最大概率差小于 1.20×10⁻⁷。保留 27 种错误导入样本及旧文件完整性检查。

## 离线比较页

```sh
python3 -B scripts/hybrid_fixture.py --trainer "$OUT/train"
python3 -B scripts/aether-web.py examples/web/hybrid.aeth --compiler "$AETHC" \
  --scalar-only --ui examples/web/hybrid --out-dir "$OUT/page" \
  --single-file -o "$OUT/compare.html"
```

构建网页还需带 wasm32 的 Clang 和 wasm-ld。打开 `compare.html` 即可离线输入或选点。公开示例只内嵌种子 11 的合成双月训练点及两个只读模型。图形为 SVG，计算为单线程标量 WASM。可以实时切换独立采样（操作码 0）与四位联合采样（操作码 2）。原生与 WASM 对照覆盖 268 次调用，最大差 2.23×10⁻¹⁶ 以内，拒绝 26 个非法请求。页面没有持续动画。公开模型校验脚本默认只比对，更新夹具需显式写入。

可选的本机测试使用 [Web Crypto](https://www.w3.org/TR/webcrypto/) 的 [AES-GCM 解密](https://developer.mozilla.org/en-US/docs/Web/API/SubtleCrypto/decrypt)。只接受用户提供的 32 字节原始测试密钥、12 字节 IV、密文及其末尾的 16 字节标签，无附加数据，明文为任务 1 的四线混合 ANM1。密钥和 IV 由外部提供方管理，同一把密钥下不可重复使用 IV。缺少安全上下文或认证失败时不能加载。页面不处理 CMS、不验证发布者、不持久化密钥，浏览器对临时副本的擦除没有保证。正式加密发行使用原生流程。

## 可选的批量量子训练

[批量训练器](../examples/learning/batch.aeth)使用同一套模型、数据生成器、损失、AdamW 和 ANM1。每轮用 128 个样本做一次更新。下例在 macOS 的仓库根执行，`C` 指向 0.4 开发编译器，`OUT` 指向新建的绝对路径。在 Linux 上给第一个 `build` 追加 `-l dl`。

```sh
clang -std=c11 -O2 -c runtime/compute/loader.c -o "$OUT/loader.o"
"$C" build examples/learning/batch.aeth --sysroot "$PWD" --backend llvm -O2 \
  --link-object "$OUT/loader.o" -o "$OUT/batch"
"$C" build examples/learning/train.aeth --sysroot "$PWD" --backend llvm -O2 -o "$OUT/train"
"$OUT/batch" fp64 1 12 7 "$OUT/ref.anm"
"$OUT/batch" cpu 1 12 7 "$OUT/cpu.anm"
"$OUT/train" score "$OUT/cpu.anm" 0 0 11 1
"$OUT/train" resume 1 "$OUT/cpu.anm" 1 "$OUT/resumed.anm"
```

`fp64` 用复数精确态算法，`cpu` 使用实数 FP32，均不打开设备插件。基础训练器 `train.aeth` 可完全省去动态加载器。在包含 Metal 的开发包中设置 `KIT` 为编译器所在目录后可运行以下命令。Vulkan 需要相应的供应库和 `qlayer-vulkan.adk`。要求设备时加载失败即返回错误。

```sh
"$OUT/batch" metal 1 12 7 "$OUT/metal.anm" \
  "$KIT/runtime/device/metal.dylib" "$KIT/runtime/device/qlayer-metal.adk"
```

`ad_quantum_batch` 与 `ad_quantum_device` 的每行输入为角度槽、每线一个 Z 权重和一个偏置。输出是一列分类分数。模拟与局部导数为 FP32，头、归约、磁带与优化器为 FP64，求导不包含舍入操作。`ad_linearized_rows` 只保存独立样本的对角块，128 行、每行 73 个输入和 1 个输出时，导数数据从 1,196,032 B 降为 9,344 B。关闭设备会话后仍能计算 JVP 与 VJP。共享权重通过广播反传求和，不对含噪或含测量反馈的线路使用本核。

在 [M4 测试](HETERO04.md)中，LLVM 宿主对任务 1 的 12 线和任务 2 的 8 线各训练 7 轮，种子 11。对照 FP64，CPU FP32、Metal 和 Vulkan 的最大权重误差低于 3.31×10⁻⁷，优化器矩误差低于 6.76×10⁻⁹。两项独立测试集分别命中 60/128 和 104/128。切回标量训练器后，第 8 轮使用原来的八个小批次，优化步从 7 到 15。这个短实验用于核对混合精度、保存与续训。上文固定五个种子的对照实验决定模型推荐。
