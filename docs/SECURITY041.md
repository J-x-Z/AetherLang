# AetherLang 0.4.1 安全巩固与联合验收

2026-12-27 UTC · 日用包 `4354385` · 长测 `83fd9e4` · Windows 早期互操作 `17acd15` · [性能与复验入口](CONSOLIDATION041.md) · [接口和错误约定](PROTECTED_RELEASES.md) · [原始数据说明](results/consolidation041/README.md)

## 日用验收增量

Windows x64 也已安装 `4354385`，实测回退 0.3.3 后再切回 0.4.1。独立清单校验覆盖 655 个载荷。使用本机 OpenSSL 4.1.1 和临时测试身份，[资产契约](../tests/security_assets.py)在 C 和 LLVM 上合计执行 60 次。各后端均检查 2 个成功场景、12 种拒绝结果、回调与密钥清理，以及 1 B 和 16 MiB 的借用密钥读取。结果见[日用记录](results/consolidation041/daily-update.json)的 `windows_native.assets`。本次没有重新测量 FileVeil、DPAPI 或发行签名。

Mac mini M4 与 CachyOS x86_64 已切换 0.4.1。检查针对独立安装目录完成，原有安装与回滚入口保留。两机用普通终端再次执行 C、LLVM、Script、Core 和设备采样。[日用包指纹与复验](results/consolidation041/daily-update.json)关联[测量包](results/consolidation041/daily.json)中的 `mac_daily` 和 `daily`。修正输出文件刷新和属性诊断后，两机均重新执行顺序、边界和安全测试。此前三臂长测、FileVeil 和 Windows 扩展记录保留原修订号。

| 检查 | 本次结果 | 使用边界 |
|---|---|---|
| 编译与生命周期 | 两机各 12 个生命周期组合，12 项敏感缓冲检查，32,640 个区间检查，签名整数和无符号复合内核边界均通过 | 覆盖测试契约。没有建立通用内存安全证明 |
| 成熟库互操作 | M4 用 OpenSSL 4.0.3，Linux 用 4.1.1。各 24 项互操作及 70 项流式检查，最大 17,825,799 B。ML-DSA-65 的用例 35 接受、40 拒绝，ML-KEM-768 使用用例 26 | 用例编号不表示覆盖率。未建立全套标准认证或任意大小文件保证 |
| 设备身份与恢复 | CUDA、Metal 和三个 Vulkan 组合核对模式编号、错误输入、快照恢复与资源归还。新增 CUDA 编号保留原有数值约定 | 仅代表已验的设备、驱动与镜像。Web 设备丢失检查为注入场景 |
| 交付清单 | Linux 1,737 项，检查器返回 `verified`。Mac 2,123 项，71 个 ad hoc 签名，返回 `review` | 唯一命中仍是下文[分架构核对](results/consolidation041/d9-runtime-origin.json)的 compiler-rt 文件，摘要相同。两包均无正式发行者签署 |

Linux 动态库可用性与会话密钥服务分开探测。该会话有 libsecret，未发现正在运行的 Secret Service，未创建持久化密钥。依赖该服务的部署应先提供并验证服务，认证失败仍停止读取。

## 适用范围

**可以沿用的生产路径**是在已有可信发布者、接收者和受控主机的部署中，使用原有格式完成验签、认证读取、版本检查和显式资源释放。本轮以兼容测试和实际执行核对这些机制。新开发包可以在 M4 和 Windows x64 上隔离使用，没有完成正式签发。新增大文件流、Direct ISA 和 FileVeil 的部分验证结果应分别按下表边界试用。

**部署时最重要的两条约束**是可信公钥和最低允许代次来自受控来源，以及任何认证失败都停止本次读取。单次检查通过不会授权后续变更的对象。需要保密的业务数据不能依赖本机回环端口、普通日志或构建清单提供访问控制。

| 用户关心的抽象 | 当前可用类型与约定 | 采用方式 |
|---|---|---|
| `Secret<T>` | [`own SecretBytes`](../stdlib/secret.aeth)，明确范围内的字节所有者 | 写入运行时输入，以短借用使用，离开持有范围时清理。未提供任意泛型的安全打印或序列化 |
| `Encrypted<T>` | 已有签封对象、`EncryptedAsset` 和显式的分块记录 | 保持旧格式，新增接口不参与自动探测。持久化的是认证密文及必需的元数据 |
| `Verified<T>` | `with_release` 的回调和 `VerifiedStream` 读取回执 | 每次使用都绑定本次读取的身份、类型和代次。没有把一个可复制布尔值当作通用可信凭据 |
| 发布者与本机凭据 | 已有发布清单、CMS、Ed25519 或 ML-DSA-65、宿主提供程序 | 由外部信任锚和授权策略决定接受哪个发布者。平台密钥服务的实测范围见末尾 |

本报告用 C 表示冻结的 0.4 包，用 D 表示新开发包，G 表示同一新开发包启用受保护的资源装载。涉及编译后端时明确写“C 后端”。保护对照固定任务、数据和精度。服务按启动时认证计费，单任务按每次装载认证计费。

## 编译器与标准库的安全语义

下表按不同强度列出证据。参考结果来自语言契约、独立标量代码或外部实现。跑通一次测试不等于对所有输入完成证明。

| 范围 | 实际检查 | 结论和边界 |
|---|---|---|
| [所有权、借用、文件和任务](../tests/consolidation041/lifetime.py) | Rust 种子与自举编译器，C 和 LLVM，O0、O2、O3，12 格。检查资源移动、短借用、错误传播、异步推理取消与失败、重复移动和悬空视图的拒绝 | 12 格通过。共享容器继续遵守已有类型限制，借用 `&Vec` 与请求 `shared Vec` 的约束不同。保留编译错误，未引入隐式引用计数 |
| [敏感字节](../tests/consolidation041/secret_scope.py) | 同一 12 格，原版成功和失败输出，以及独立的释放前观察；两套编译器各检查 5 个非法程序 | 移动后访问、重复消费、把所有者直接传给可变参数、越过指针边界和类型不匹配均被拒绝。随机测试输入由标准输入产生，检查编译产物、IR 和进程输出，原始缓冲释放前为零 |
| [有符号运算](../tests/consolidation041/signed_edges.py) | 两前端、两常规后端、O0/O3 共 8 组，每组 20 例 | 128 个合法结果一致。除零、余零和最小有符号数对 −1 的除余共 32 次符合陷阱约定。未把这个结论套到只接受无符号运算的 ACX 内核 |
| [ACX 字布局与边界](../tests/consolidation041/unsigned_edges.py) | ARM64，C、LLVM、Direct LLVM IR、Direct ISA。每种优化级别各 19 个单核及 16 个组合方案，跨 O0/O3 执行 4,550 次 | 421,050 个输出字和独立参考一致，覆盖模减、移位、掩码、非对齐、别名和尾界。直接指令路径只在其支持的算子和 ABI 内有效 |
| [标准库契约](../tests/consolidation041/library_contracts.py) | 核对队列下标和前进、Pauli 码、稳定子大小、分块个数和区间。对 32,640 对小区间做穷举对照，C、LLVM 均在 O0/O3 复验 | 资产准入在原函数上核对，其他条目取原函数体并补局部前提。无符号商余区间支持不能推到有符号溢出。保留拒绝样本、证明重放与本机边界检查 |

现有验证入口还通过了 85 项 JXZ 检查、30 个本机陷阱、240 个 FIFO 用例、全部 65,536 对 i8 输入和 40 次本机参考运行。验证范围不包括整个并发系统、外部指针的有效性或密码算法的安全强度。

## 量子任务和共享资源

- 独立状态和随机流按实例保留。计划只复用经过结构检查的部分，参数改变时重新绑定系数。新绑定失败后禁止从旧票据读取结果。取消、释放、重新打开和模拟设备丢失单独记账。
- [任务解析](../stdlib/qisa.aeth)对可用的对齐输入做同步验证，检查格式、长度、操作数和控制流。外部缓冲的有效期只到回调返回。保留非对齐输入和异步作业的独立存储。直线程序的校验空间缩减不会省略控制流检查。
- 原生、Web 和设备状态独立核对。检查点恢复要求格式和版本符合约定，拒绝不一致状态。WebGPU 丢失设备后过期回读不能覆盖新状态。一次失败不应改变最后可恢复的状态。FP32 精度超界仍报告 `NUMERIC`，不偷偷改变后端和精度。
- 可重放的量子抽样只服务于模拟。凭据和密钥由宿主与密码提供程序管理。带固定随机输入的已知答案测试只用于功能对照，不参与生成生产材料。

## 适用的保护边界

| 对象 | 对使用者的约定 | 仍由宿主保证 |
|---|---|---|
| `own SecretBytes` | 固定容量，传值移动。借用期间不能转移所有权。`with_secret` 回调失败时清理本对象的全缓冲，成功后由持有人决定何时清理。析构时先清理再释放 | 不在调用期间缓存或外传指针，不自行打印、复制或写盘。系统换页、崩溃转储、设备缓存、物理内存和操作系统日志另行管理 |
| `EncryptedAsset` | 只借用密文字节。复制描述符不会转移底层内存。只按明确的版本和长度读取 | 保持字节在整个调用期间稳定。持有密文不会自动获得可信发布者身份 |
| 待验证的 `ReleaseData`、`with_release` | 明确指定发布者、公钥算法、接收方和预期对象。先验签，再核对内容和版本，认证解密完成后才调用使用者 | 保管独立的信任锚和最低允许代次，把业务状态的发布放在返回成功之后 |
| `VerifiedStream` | 返回已经完成的读取记录。临时明文只在回调内有效。重新打开时必须重新验证 | 不把上一次成功标记当作下一份字节的授权。回调写入的暂存区和消费失败时的回滚由应用处理 |
| 量子任务 | `qisa_visit` 只对同步、稳定、对齐的内存提供只读访问。多次验证和失败都不可泄露临时指针。异步提交使用有独立所有权的任务 | 任务与快照的格式校验只说明结构符合要求。来自外部时还要认证来源、版本和内容 |

这轮沿用 0.4 的所有权和回调契约。没有把所有泛型 `T` 解释成连续字节。泛型可含指针、资源句柄、未初始化填充和自定义析构，逐字节复制或擦除都可能违反原有语义。因此只为明确的字节缓冲建立专有所有权，密文和已经验真的结果采用用途不同的接口。普通内存释放、编译时常量和已经输出的日志不受清理函数追溯保护。

[SecretBytes 实现](../stdlib/secret.aeth)使用 [OpenSSL 清理原语](https://docs.openssl.org/3.6/man3/OPENSSL_malloc/)。[释放观察器](../tests/consolidation041/secret_scope.py)在编译器产生的文本中仅替换最终的 `free` 调用，从真实分配地址读取释放前的内容。它核对缓冲区字节、请求长度和调用计数。另测原版程序的成功和失败结果，未据此推断栈、寄存器或设备内存被擦除。

## 认证文件、模型、检查点和任务

保持原版发行清单、SQLite 表和单文件加载接口。大文件使用独立的 `aether.stream.1`，仅由显式接口选择。格式上限为 32 GiB，每块最多 1 MiB，顺序摘要索引最多 1 MiB。每块是标准库已有的 CMS 记录，整体签名覆盖身份、类型、代次、长度、块大小、接收方公钥标识和有序摘要索引。具体接口见[受保护资源说明](PROTECTED_RELEASES.md)。

1. 发行时由宿主传入获授权的收件人和发布者。写入者在一个事务内完成加密、记录、签名和代次更新。任何步骤失败都回滚。
2. 读取时先核对预期类型、代次下限、接收方与发布者，再对所有块按顺序做完整认证。同一个[只读事务快照](https://www.sqlite.org/isolation.html)内再次认证并逐块交付，避免把文件长度变成明文内存需求。多走一趟会增加读取与解密成本。消费回调仍可能因业务错误中止，调用方应在最终成功前只写私有暂存区。
3. 轮换必须匹配当前代次，在同一事务内重新认证、更换收件人和更新签名。进程中断后由有写权限的所有者执行 `store_recover`，只读应用不自动升级权限。恢复后要重新核对可信代次。操作系统、文件系统和 [SQLite 事务](https://sqlite.org/lang_transaction.html) 一起决定持久性。
4. 所有认证失败均终止当前请求。禁止转试明文、旧格式或另一个发布者。数据库整体回退到一份曾经合法的旧备份时，库内信息本身不能证明新鲜度，最低允许代次必须保存在数据库以外的可信位置。轮换也不能收回已分发的明文或旧副本。

验收把[正确性向量](../tests/consolidation041/provider.py)、[后量子公开向量](../tests/consolidation041/pqkat.py)、[系统接口](../tests/consolidation041/oskeys.py)、[CMS 互读和服务启动](../tests/engineering04/locker.py)、[分块与轮换](../tests/consolidation041/stream.py)分开。实际使用需要可用的 [CMS 解密实现](https://docs.openssl.org/3.6/man3/CMS_decrypt/)和匹配的提供程序。仅能查询到算法名称，或仅能成功验签，均不足以证明 CMS 封装可用。

## 密码库与互操作证据

| 功能 | 对照 | 判定范围 |
|---|---|---|
| HKDF-SHA256 | [RFC 5869 附录 A](https://www.rfc-editor.org/rfc/rfc5869.html#appendix-A) 前三组，空参数、重叠和输出长度边界 | 调用 [EVP_KDF](https://docs.openssl.org/3.6/man7/EVP_KDF-HKDF/)，提供程序不可用时返回错误并清理相应缓冲区 |
| AES-256-GCM | NIST GCM-AES256 第 5 组，标签拒绝，整文件与分块失败路径 | 按[认证解密完成状态](https://docs.openssl.org/3.6/man3/EVP_EncryptInit/)判定可用性 |
| Ed25519 | [RFC 8032 第 7.1 节](https://www.rfc-editor.org/rfc/rfc8032.html#section-7.1)，Apple CryptoKit 双向签验，错误消息拒绝 | 验证算法、消息字节及公开密钥格式互操作 |
| ML-DSA-65 | [NIST ACVP 签名验证](https://github.com/usnistgov/ACVP-Server/tree/112690e8484dba7077709a05b1f3af58ddefdd5d/gen-val/json-files/ML-DSA-sigVer-FIPS204)组 3 的 35、40 | 有效和无效公开样本，另跑实际库签验 |
| ML-KEM-768 | [NIST ACVP 封装](https://github.com/usnistgov/ACVP-Server/tree/3adf0837732eab0f801b387692b2db2166687208/gen-val/json-files/ML-KEM-encapDecap-FIPS203)组 2 的 26 | 仅离线测试向量使用指定随机输入，核对完整 1,088 字节密文和 32 字节输出。实际封装、解封装与 CMS 命令行另测 |

[离线向量和许可](../tests/consolidation041/pqkat.json)固定了来源版本。CLI 和 Aether 封装可能调用同一底层 OpenSSL，交叉版本和公开标准向量要分开解读。以上是功能和互操作结果，未申请或获得密码模块认证。模拟器的抽样种子和可重放随机流均不能用于生成密钥、随机数材料或生产加密参数。

### 系统服务

macOS 的 [Security 临时密钥](https://developer.apple.com/documentation/security/ksecattrispermanent)仅做 P-256 签验。另由 [CryptoKit](https://developer.apple.com/documentation/cryptokit/curve25519/signing/publickey) 与 AetherLang 双向核对 Ed25519。未访问个人钥匙串、Secure Enclave 或真实发行身份。Windows 验证程序以 [DPAPI 的禁止 UI 模式](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)处理固定公开消息。Linux 检查 libsecret 和会话总线上 [Secret Service](https://specifications.freedesktop.org/secret-service/latest/org.freedesktop.Secret.Service.html) 是否可用，不读取条目、不解锁集合。未运行的平台以验收表为准。

### 如何复核

- D5 的[有符号边界](results/consolidation041/d5-signed.json)和[无符号与内存边界](results/consolidation041/d5-unsigned.json)分别保留正常返回和拒绝路径。D6 的[顺序门回归](results/consolidation041/d6-ordered.csv)包含每个程序的摘要和独立判据。D7 的[契约回放](results/consolidation041/d7-contracts.json)区分有无前提的条件。
- D6 与 D8 分别记录 [OpenSSL 3](results/consolidation041/d6-provider3.json) 和 [OpenSSL 4、生命周期、标准库与串流互操作](results/consolidation041/d8-library.json)。D8 [原生资源对照](results/consolidation041/d8-locker.json)包含 24 项提供程序检查、5 个加密资源、31 个拒绝样本和旧签名模型重载。还测了并发发布、进程在事务提交前中断和受保护服务启动。
- [OS 临时密钥](results/consolidation041/key-interop.json)、[Linux 与 PE 构建](results/consolidation041/d6-guest-protection.jsonl)、[Linux 模拟客体](results/consolidation041/d8-linux.jsonl)和[WAMR](results/consolidation041/d8-wamr.jsonl)都保留各自的宿主或构建模式。没有用交叉链接替代执行。

### Windows 原生复验

[Windows 记录](results/consolidation041/windows-native.json)区分三组执行体。SDK 修订以各行的清单为准，后续仅保留原有结果的项目没有重记为最终包的实测。

- **D6 交叉构建的 PE** 在 Windows x64 build 26300 上加载指定的 UCRT64 OpenSSL 4.1.1 DLL。按清单固定 20 个程序、提供库与公开向量，C 和 LLVM 各跑 O0、O3，顺序、作用域、HKDF / GCM、Ed25519、ML-KEM-768 和 ML-DSA-65 均通过。另 4 个禁用正常提供程序的子进程按预期失败。当前用户 DPAPI 在禁用交互的情况下完成固定公开消息的往返，没有借用个人身份或写入持久条目。
- **`b8381db`** 在 Windows 上从源码编译。C、LLVM 各在 O0、O3 运行 20 个动态有符号除法和取余用例，64 个有效结果、16 个预期陷阱。只在指定陷阱用例接受 [`0xC000001D`](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-erref/596a1078-e883-4972-9bbc-49e60bebca55)，子进程错误提示由[测试驱动](https://learn.microsoft.com/en-us/windows/win32/api/errhandlingapi/nf-errhandlingapi-seterrormode)抑制。敏感缓冲区在 C、LLVM 各 O0、O2、O3 的优化后观察路径，每组 4 次释放前看到全部 257 字节归零。移动后访问、复制、输出所有者、裸指针和类型不匹配共 5 个编译拒绝通过。观察范围仅限指定对象。
- **`90dffcd`** 用系统 `winsqlite3.dll` 和上述 OpenSSL 构建两个 O2 实现。LLVM 写、C 读等用例 62 项，反向含大文件 70 项。核对接收者、发布者、分块顺序、末块认证失败、中途取消、读快照和双写者轮换竞争。17,825,799 B 文件提交为第三代后，在 DELETE 和 WAL 两种日志模式分别中断第四代写入，恢复后均能重新验证第三代。没有在失败时改用明文。

Windows 没有测试原来使用的 `/dev/stdin`。新增的[一次性测试端](../tests/consolidation041/stream_peer.c)用二进制管道接收临时密钥，调用 [X509 签发](https://docs.openssl.org/4.0/man3/X509_sign/)、[EVP 签名](https://docs.openssl.org/4.0/man3/EVP_DigestSignInit/)和 [CMS 解密](https://docs.openssl.org/4.0/man3/CMS_decrypt/)。每块只在认证成功后输出。双方共享密码库，这只验证格式和调用互操作。签名清单固定为 LF 字节，控制台输出单独核对平台行尾。macOS 保留原 CLI 路径，并用测试端另跑了一组，两路各 62 项通过。

## 安全与性能同组对照

用 D8 独立安装和冻结的 0.4 包重编。D9 只修改独立调度器和宿主计量，这些任务使用的库、编译器与输入未变。每次调用使用已分配的输入、同一份 440 B QISA、固定随机流和 128 次采样。每臂 8 轮，编译顺序轮换，执行顺序反转。按[实验脚本](../tests/consolidation041/security_cost.py)剔除预热，每轮核对含预热的 132 组计数及两后端摘要。观测比例 0.246922，解析概率 0.25，预设界 0.021210。测量段从输入已驻留开始，到完成任务、释放直方图和映像为止。保护组每次重新执行清单验证、身份及代次检查、认证解封和明文清理。密钥装载、磁盘读取和程序启动在这段计时外。错误发布者即使旁边有合法明文，也必须在交付前失败。

| 生成方式 | 工具链与装载方式 | 编译中位 ms | 编译峰值中位 MiB | 运行 P50 / P95 µs | 进程峰值中位 MiB | 文件 B |
|---|---|---:|---:|---:|---:|---:|
| LLVM | 0.4 普通 | 568.21 | 91.16 | 90.4 / 208.3 | 1.66 | 67,976 |
| LLVM | 0.4.1 普通 | 596.48 | 92.22 | 48.3 / 146.2 | 1.61 | 67,976 |
| LLVM | 0.4 原有保护 | 726.45 | 101.60 | 166.9 / 252.3 | 5.06 | 87,272 |
| LLVM | 0.4.1 完整保护 | 775.85 | 103.28 | 142.4 / 198.5 | 5.02 | 87,320 |
| C | 0.4 普通 | 555.10 | 115.27 | 83.3 / 143.0 | 1.62 | 51,480 |
| C | 0.4.1 普通 | 566.51 | 115.64 | 46.2 / 100.1 | 1.61 | 68,024 |
| C | 0.4 原有保护 | 757.76 | 133.44 | 166.0 / 207.5 | 5.06 | 70,584 |
| C | 0.4.1 完整保护 | 769.35 | 134.88 | 141.4 / 185.9 | 5.02 | 87,208 |

这次 LLVM 版的完整保护比同版普通路径每次多约 94 µs。与原版的相同保护相比，运行中位耗时下降 14.7%，冷编译增加 6.8%。C 版保护的运行中位耗时下降 14.8%，但尾部差异和共享主机负载有关。单个进程的 RSS 未累加整个进程树。C 产物均增大约 16 KiB。`llvm-size -m` 显示普通和保护的 `__text` 分别增加 1,856 和 2,432 B，两组 `__TEXT` 都跨过了一个 16 KiB 对齐边界。原始摘要、分组和样本索引见[数据目录](results/consolidation041/README.md)。

独立测量 213 B 清单和 1 MiB 记录，OpenSSL 4.0.3。每次验签只测一个算法。表中完整保护任务走 Ed25519 的发布清单，ML-DSA-65 作为独立发布者选项另测。吞吐按有效明文计算，包括库封装和拆封，不代表磁盘传输带宽。

| 后端 | 版本 | Ed25519 中位 µs | ML-DSA-65 中位 µs | 封装 MiB/s | 认证打开 MiB/s |
|---|---|---:|---:|---:|---:|
| LLVM | 0.4 | 40.0 | 73.1 | 2660.3 | 1519.6 |
| LLVM | 0.4.1 | 40.0 | 73.1 | 2667.4 | 1539.8 |
| C | 0.4 | 40.7 | 73.0 | 2688.7 | 1544.4 |
| C | 0.4.1 | 40.5 | 73.1 | 2662.4 | 1531.7 |

## 流式文件的代价

[同一接口、不同写缓存策略](../tests/consolidation041/stream_scale.py)的对照只隔离 `243b593`。0.4 原版没有这个接口。OpenSSL 4.0.3，块长 1 MiB，1 MiB 组恰满一块，17 和 128 MiB 组再加 7 B 计入尾块。排除预热后交替运行 6 对。每个单元格给出原候选到调优后进程中位数。读取包括交付前的全对象验证和交付时的再次认证。

| 文件和操作 | 耗时 ms | 有效吞吐 MiB/s | 峰值 RSS MiB |
|---|---:|---:|---:|
| 1 MiB 写 | 50.22 → 50.19 | 21.00 → 21.06 | 10.47 → 10.45 |
| 17 MiB 写 | 521.83 → 524.98 | 32.62 → 32.40 | 28.29 → 11.79 |
| 128 MiB 写 | 3873.52 → 3837.21 | 33.05 → 33.36 | 95.76 → 13.15 |
| 128 MiB 读 | 385.84 → 389.93 | 331.75 → 328.40 | 11.84 → 11.55 |
| 128 MiB 换收件人 | 4352.11 → 4428.65 | 29.41 → 28.90 | 102.47 → 16.17 |
| 128 MiB 轮换后读 | 400.39 → 396.43 | 319.73 → 322.89 | 13.45 → 12.27 |

收益主要在写入和轮换的内存。轮换耗时增加约 1.8%。使用约 2 MiB 的连接级[页缓存建议值](https://sqlite.org/pragma.html#pragma_cache_size)，允许事务内[写回脏页](https://sqlite.org/pragma.html#pragma_cache_spill)，保留 `synchronous=FULL`。这会改变锁等待，不能当成进程内存硬上限。128 MiB 轮换的数据库从 128.59 增至 257.17 MiB，写日志和备份还需要空间。边写边消费大量并发数据、异常断电和 32 GiB 格式上限没有实测。

Rust 种子走 C 后端生成的程序与自举驱动分别在 OpenSSL 3.6.5 和 4.0.3 上交接过记录。补测包含损坏末块、错误接收方和发布者、回调中断、陈旧代次、错误类型、WAL 与回滚日志的进程中断。两种日志路径恢复后均完成后续轮换和第三代重读。受损内容不会以明文交付。回调自己抛错时仍需丢弃已写的私有暂存数据。

## 三组常驻服务

[相同服务代码](../tests/consolidation041/service_contrast.py)分别用冻结版 C、D9 普通版 D 和 D9 受保护版 G 构建。G 在启动时认证两个模型，成功后才监听回环接口。三组使用相同输入，逐项比较输出概率和隐藏特征。先各预热一次，然后按六种顺序轮换构建与启动。最末另起一次进程用于长测。[启动样本](results/consolidation041/d9-admission.json)与[汇总](results/consolidation041/d9-protection.json)分开保存。

| 组别 | 编译中位 ms | 编译峰值中位 MiB | 文件 B | 到服务就绪 ms | 就绪 RSS MiB | 首个推理 / 模拟 µs |
|---|---:|---:|---:|---:|---:|---:|
| C | 811.56 | 97.35 | 71,384 | 2.711 | 2.00 | 242.2 / 174.6 |
| D | 818.85 | 97.40 | 71,432 | 2.675 | 2.00 | 232.3 / 166.7 |
| G | 972.18 | 108.62 | 90,584 | 6.605 | 5.77 | 279.1 / 176.9 |

长测为一次连续 3,600.00 s 的并存运行，每组进程身份和服务代次始终相同。单个客户端轮换三组，推理和混合模拟交替发起，每轮有约 50 ms 空闲。共 61,480 轮，每组 62,508 个已接收任务，包含初始两项和 513 对取消与超时。每次故障循环还检查旧票据和错误形状。最后每组提交数等于归还数，活动任务、未归还任务字节和内部错误均为零。

| 组别 | 推理 P50 / P95 / P99 µs | 模拟 P50 / P95 / P99 µs | RSS 初值 / 末值 / 采样最高 MiB | 文件描述符范围 |
|---|---:|---:|---:|---:|
| C | 465.4 / 1172.5 / 1285.8 | 510.9 / 1266.2 / 1385.7 | 2.031 / 2.234 / 2.234 | 6–6 |
| D | 465.4 / 1159.4 / 1285.4 | 506.7 / 1268.9 / 1382.0 | 2.031 / 2.203 / 2.203 | 6–6 |
| G | 465.6 / 1167.7 / 1285.8 | 508.5 / 1277.0 / 1384.1 | 5.797 / 5.906 / 5.906 | 6–6 |

[逐请求时间](results/consolidation041/d9-requests.csv)不含启动、空闲和故障探针，包含客户端到回环服务的交互。[61 次进程快照](results/consolidation041/d9-service.csv)在请求之间采集，不能捕获两个快照之间所有短时内存峰值。以上是同一小时的稳定性和分布记录，不把单次驻留当作多轮独立的性能试验。

从 D 到 G，额外的保护代码和依赖让编译中位耗时增加 18.7%，编译峰值中位数增加 11.5%，可执行文件增加 19,152 B。加载并认证后服务就绪多用 3.93 ms，运行期间的 RSS 采样峰值高出约 3.70 MiB。需要低延迟时，可在接受请求之前完成模型准入，让服务进程在自己的生命周期内复用已解码的私有模型。这只适用于启动时固定模型的服务。需要逐次授权的场景仍要支付前面逐任务测试中的认证成本，不能用启动成功替代后续校验。

## 可复现性与 FileVeil 公共互操作

- D9 的[直接构建对照](../tests/consolidation041/mark.py)中，两个驱动、两个后端、优化与是否去符号的 32 对同路径构建，整文件和输出均为 32/32 相同。涉及 QISA 的 16 对逐字节相同。64 个 Mach-O 均通过严格本机签名检查。32 个独立对照文件均没有检出水印。
- D9 的[带标记对照](../tests/consolidation041/issued.py)使用固定的 FileVeil 公开插件与 CLI，先生成未优化 C 或 IR，再通过与插件匹配的 LLVM 21 做 O2、O3、LTO 和去符号测试。24/24 带标记样本检出，24/24 普通对照未检出。逐一核对测试凭证签名、作品与副本字段、原输入摘要和 QISA 结果。插件总状态均为 `partially_verified`。这些样本来自同一计算族，不估计总体误认率，也没有验证 LLVM 23 直接加载 LLVM 21 插件。
- D4 与 D5 的 Rust 种子之间曾出现 UUID 和签名差异，其他区段按偏移比对一致。`8fe8a9d` 将种子链接时的去调试处理移到生成 UUID 之前。随后 D6、D7、D8、D9 的两种种子分别与独立构建的同配置参考整文件一致，均通过 `codesign --verify --strict`。这不代表整个 SDK 能在任意工具链中完全复现。
- 文件加密控制持有密钥时的读取，认证与签名绑定内容及身份，构建清单说明文件集合，水印用作来源线索。接收者能解密的内容仍可能被复制。以上机制不能单独承担权属认定或防止逆向。未修改 FileVeil，未导入正式签名身份。

## 已发布版本、构建路径和来源

对 [v0.3.3 发行页](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.3) 做了独立只读核对。以 GitHub 资产 API 返回的标签、非草稿状态、文件名、大小和 SHA-256 匹配本机已有的 10 个附件。`SHA256SUMS` 覆盖 7 个归档，`MANIFEST-SHA256SUMS` 覆盖各自的内部清单。没有从归档执行代码。

| 归档 | 普通文件 | 与发布提交相同的源码文件 | 可复核的差异 |
|---|---:|---:|---|
| macOS arm64 | 500 | 265 | 两个 Rust 种子包含挂载卷路径标记 |
| Linux arm64、x86-64 | 每包 506 | 每包 265 | 每包两个 Rust 种子包含用户目录标记 |
| Windows x86-64 | 434 | 364 | 其中 29 个是按发行布局放置的 JXZ 源文件与测试，已匹配原提交 |
| Android arm64 | 178 | 146 | 该项检查了原生资产 |
| Web、离线页 | 44、6 | 未作生成物到源码的反向推断 | 两份压缩包的发布记录均匹配 |

[只读检查器](../tests/consolidation041/public_records.py)共读取 2,174 个文件。按指定后缀筛选的 1,305 份源码均与 `8fa8005` 中的 Git 对象逐字节匹配。113 个识别出的单架构原生映像经 `llvm-readobj --sections` 检查，未出现所查的 DWARF 调试节。二进制中出现调试节名称字符串并不表示该节真实存在。检查没有发现所列环境配置、私钥文件名、私钥文本头或独立调试文件。以上范围不能涵盖任意字节中的秘密，也不能证明旧版本从未泄露过路径。没有替换线上附件。

新包将 Rust 种子的工作区、目标目录和依赖目录用 [rustc 路径映射](https://doc.rust-lang.org/rustc/remap-source-paths.html) 等措施隔离，开发工作树的默认行为保留。清单散列必须从独立可信通道固定。下载地址、同位置的校验表和本机 ad hoc 签名都不承担发行方身份证明。

### 当前开发包的来源记录

- [D9 包清单复核](results/consolidation041/d9-package-integrity.json)覆盖 2,123 项，总计 334,050,571 B。没有缺项和多余项。1,095 个按源码分发的文件与打包提交逐字节相同。71 个独立 Mach-O 映像的本机临时签名通过。源码对应、二进制指纹和可信发布者签名各自独立。本包未建立正式发布者身份。
- **检查器仍给出 `review`。** 命中的是 `llvm/lib/clang/23/lib/darwin/libclang_rt.osx.a`。该库与旧 SDK、本机固定的 LLVM 23.1.8 文件逐字节相同。[分架构核对](results/consolidation041/d9-runtime-origin.json)显示 5 个架构、75 处临时构建路径均在 `__TEXT,__cstring`，后缀属于 `compiler-rt/lib/builtins` 的 14 个上游源码文件，未见 `__debug*` 节。保留原文件与告警，正式分发前应对上游产物作出明确处置。未改写第三方二进制规避检查。
- [直接构建样本](results/consolidation041/d9-unmarked.json)与[带标记样本](results/consolidation041/d9-veiled.json)分别记录编译选项和结果。FileVeil CLI 与公开插件摘要前缀分别为 `d56243357e42` 和 `2012b484b9eb`。没有把只有部分凭证得到验证的对象提升为完整信任。
- [历史附件复核](results/consolidation041/v033-assets.json)固定检查时可获得的资产。此轮不改历史归档。升级后的路径处理只对新生成的文件生效。

## 平台覆盖和部署结论

| 平台 | 实际跑了什么 | 不能据此声称的能力 |
|---|---|---|
| Mac mini M4，macOS 27.3.1，arm64 | LLVM 23.1.8 与 C，Rust 种子和自举前端。OpenSSL 3.6.5、4.0.3 的标准向量、签验、CMS 互操作、敏感缓冲生命周期和密钥轮换。系统 Security 临时 P-256 和 CryptoKit Ed25519 实测 | 未使用个人钥匙串、持久化系统密钥、硬件信任根、正式签名身份或公证 |
| CachyOS x86_64 实机 | LLVM 23.1.5、C、OpenSSL 4.1.1、CMS、版本轮换、中断恢复，NVIDIA CUDA、Vulkan 与 AMD Vulkan | 会话 Secret Service 未运行。没有持久化密钥、GPU 硬件故障和功耗实测 |
| x86_64 / arm64 Linux | [无盘 Linux 客体](../tests/consolidation041/portable.py)，QEMU TCG，Debian 13 用户态，OpenSSL 3.5.9。两个架构各 20 个程序，C / LLVM、O0 / O3、顺序计算、敏感字节、HKDF 与 GCM、Ed25519、ML-KEM 和 ML-DSA 公开样本。另跑编译器、JXZ、模型及服务 | 该组没有跑 CMS 大文件。没有桌面总线、Secret Service 解锁、GPU 驱动、原生机器时延或功耗结果 |
| Windows x64 | [原生运行](#windows-原生复验)公开向量、拒绝路径、DPAPI、缓冲区清理与流式轮换。独立 SDK 完成自举、JXZ、两种 GPU 的 Vulkan 实测 | 未测跨账号恢复、硬件密钥托管、真实发行签署或 Windows 长时间服务。此处没有 Windows 三组性能对照 |
| Apple M4 图形和 Web | 硬件 Metal、经 MoltenVK 的 Vulkan，浏览器与 Node 验证 Web 状态隔离和显式故障处理。版本与试验范围见[性能报告](CONSOLIDATION041.md) | 注入设备丢失不会断开实体硬件。Web 运行时未提供与原生 OpenSSL/CMS 等价的密钥保管功能 |
| Fold6，Android 17 | 通过已授权的无线 ADB 在 WAMR 执行标量 WebAssembly，11 个输出逐字节相同，预算拒绝符合约定 | 手机处于休眠显示状态，未接管其浏览器，也未测手机 WebGPU、Adreno 或 Android Keystore |

**可在已验证的条件下采用**。编译检查、显式所有权、兼容的原生签名及认证读取、固定信任锚的本地资源加载均有成功和拒绝用例。部署方仍应固定提供程序版本，检验目标格式的完整读写能力，独立管理发布者、公钥、接收方私钥和代次。对同机其他进程不可见的敏感推理需要宿主隔离。示例回环服务本身没有认证调用者。

**先限范围试用**。`aether.stream.1` 是新增接口。只应在已有可信配置、暂存回滚、数据库空间和恢复演练的部署中试用。Direct ISA 的算子覆盖、FileVeil 的部分验证状态、浏览器故障注入和模拟器里的跨平台结果都不构成独立的生产保证。当前候选没有经过生产认证或正式发行审批。

### Windows 复验

使用[相同的 Windows 工具链和测试目录](CONSOLIDATION041.md#windows-x64-实测)。这里的 `$Ssl` 是与导入库和 DLL 版本匹配的 UCRT64 OpenSSL 4 开发目录。命令从检出根目录运行。`$Pe` 是由 `portable.py` 产生并另行固定清单摘要的 D6 公开样本目录。仅最后一条命令依赖该目录及其原始 DLL，不能把其他版本的摘要代入。测试进程只使用一次性材料，勿传入真实密钥。

~~~powershell
$T = "tests\consolidation041"
$env:CC = $Clang
$env:AETHER_PATH = "$Kit\stdlib"
$env:PATH = "$Ssl\bin;$(Split-Path $Clang);$env:PATH"
$Crypto = "$Ssl\lib\libcrypto.dll.a"
python -B "$T\oskeys.py" --work-dir "$Out"
python -B "$T\signed_edges.py" --kit "$Kit" --work-dir "$Out"
python -B "$T\secret_scope.py" --kit "$Kit" --cc "$Clang" --libcrypto "$Crypto" --work-dir "$Out"

$sym = Select-String -Path "$Kit\stdlib\asset_store.aeth" -Pattern 'fn (sqlite3_\w+)' -AllMatches
$names = $sym.Matches | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique
@("LIBRARY winsqlite3.dll","EXPORTS") + $names | Set-Content -Encoding ascii "$Out\winsqlite3.def"
& "$(Split-Path $Clang)\llvm-dlltool.exe" -m i386:x86-64 -d "$Out\winsqlite3.def" -l "$Out\sqlite.a"
& $Clang -std=c11 -O2 -I "$Ssl\include" "$T\stream_peer.c" "$Crypto" -o "$Out\peer.exe"
foreach ($b in "llvm","c") {
    & "$Kit\aethc.exe" build "$T\stream.aeth" --sysroot "$Kit" --cc "$Clang" -I examples\security --backend $b -O2 --link-object "$Crypto" --link-object "$Out\sqlite.a" -o "$Out\stream-$b.exe"
    if ($LASTEXITCODE) { throw "stream build $b" }
}
$shared = @("--work-dir","$Out","--openssl","$Ssl\bin\openssl.exe","--pipe-peer","$Out\peer.exe")
python -IB "$T\stream.py" @shared --program "$Out\stream-llvm.exe" --peer "$Out\stream-c.exe"
python -IB "$T\stream.py" @shared --program "$Out\stream-c.exe" --peer "$Out\stream-llvm.exe" --large

python -IB "$T\windows_pe.py" --pe-dir "$Pe" --dll-dir "$Ssl\bin" --out "$Out\pe.json" --manifest-sha256 e756db6e09faca9c30c0a8810bba2c2d076f9b9b39f31b06cd86aae88ffe286c --expect-version "OpenSSL 4.1.1 1 Dec 2026"
~~~

本机复验时 SDK 主机只有 OpenSSL 运行库和导入库，辅助对象由 M4 上的 Zig 使用 OpenSSL 4 开发头文件交叉编译，随后在 Windows 链接和执行。上面的全本机构建写法适用于已装配套开发头文件的机器。

## 单项复验

使用[主报告的环境设置](CONSOLIDATION041.md#固定-d9-对照包)。下列测试全部使用一次性测试身份或公开向量。`T` 指源码树下的测试目录。生成的结果保存在独立目录中。不要提供个人密钥。

~~~sh
T=tests/consolidation041
sh "$T/run.sh" security "$KIT" "$OUT"
sh "$T/run.sh" edges "$KIT" "$OUT"
for be in llvm c
do
  python3 -B "$T/security_cost.py" --candidate "$KIT" --frozen "$OLD" --backend "$be" \
    --work-dir "$OUT" --pairs 8 --openssl "$OPENSSL" --libcrypto "$LIBCRYPTO"
done
python3 -B "$T/oskeys.py" --compiler "$KIT/aethc-native" --sysroot "$KIT" \
  --work-dir "$OUT" --openssl "$OPENSSL" --libcrypto "$LIBCRYPTO"
"$PYTHON" -B "$KIT/tests/engineering04/locker.py" --compiler "$KIT/aethc-native" \
  --work-dir "$OUT/locker" --backend llvm --jxz "$KIT/jxz" \
  --openssl "$OPENSSL" --libcrypto "$LIBCRYPTO"
~~~

在有适用原生环境的 Windows 或 Linux 上，使用带 Python 3 的相同检出运行 `python3 -B tests/consolidation041/oskeys.py --work-dir <已有的临时目录>`，单独记录是否实际可用。功能探测与真实持久化密钥管理分开。Mac 上离线运行两个 Linux 客体和 PE 链接使用已经冻结的外置资源。需要匹配 [providers.tsv](../tests/consolidation041/providers.tsv) 的发行版文件、QEMU、UCRT64 库及 SDK。

~~~sh
D="$W/engineering-04-20261226"
P="$G/llvm-modern/toolchains/llvm/23.1.8"
python3 -B "$T/portable.py" --kit "$KIT" --cc "$P/bin/clang" \
  --linux-dir "$D/work/linux04" --provider-dir "$BASE/candidate/linux-libs" \
  --work-dir "$OUT/portable" --windows-provider "$W/security-033-20261223/windows/openssl/ucrt64" \
  --readobj "$P/bin/llvm-readobj"
~~~

对既有长测和分块性能记录的离线复验不会启动服务或访问密钥。脚本使用新输出文件，并核对样本顺序、记录数量、响应分布、归还计数与原始数据摘要。

~~~sh
python3 -B "$T/protection_evidence.py" --stream "$BASE/final/raw/stream-scale-ro0o0t5p" \
  --service "$R/raw/qa041-service.6i5zF42I/loopback-9ow32vwa" -o "$OUT/protection.json"
~~~
