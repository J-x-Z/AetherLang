# 在本机加载受保护的模型与线路

此路径面向 0.4.0-dev，按需链接 OpenSSL libcrypto 与 SQLite。普通模型推理、模拟器和教学页均不依赖它。现有 [JXZ 资产命令与固定摘要](SECURITY.md) 保持原格式。另见 [提供方接口](../stdlib/crypto_provider.aeth)与[安装事务](../stdlib/asset_store.aeth)。

## 一次可重放的本地实验

在仓库根、解压后的 POSIX 开发包根目录或安装前缀的 `bin` 目录运行。`BIN` 指向含 `aethc-native`、`jxz` 和 `qisac` 的绝对目录，`OUT` 指向包外新的可写绝对路径，`O` 指向受信任的 OpenSSL 安装。Linux 可把 `LIB` 改为实际的 `libcrypto.so`，系统需提供 SQLite 3.24+ 开发库。测试夹具需 POSIX 二进制管道。先用 `python3 --version` 确认 PATH 中的默认解释器为 Python 3.10 或更新版本，安装复验和检查器会调用它。演示程序本身不调用 Python。

```sh
LIB="$O/lib/libcrypto.dylib"
python3 -E -s -B tests/engineering04/locker.py --compiler "$BIN/aethc-native" \
  --jxz "$BIN/jxz" --openssl "$O/bin/openssl" --libcrypto "$LIB" \
  --work-dir "$OUT/locker"
```

从开发包运行时，`OUT` 应在安装目录外，测试夹具从包内读取源文件与 QISA 工具。也可用 `python3 -E -s -B "$BIN/tests/engineering04/smoke.py" --package "$BIN" --work-dir "$OUT/install" --openssl "$O/bin/openssl" --libcrypto "$LIB"` 在临时前缀重装并连同普通示例复验。运行前核对安装包来源与清单，保留 Python 断言。

该命令会离线训练两个模型，生成一条实际的 QISA 线路，并创建一次性身份。可用 `--backend c` 或 `--peer /path/to/other/openssl`。保留 `provider`、`locker`、`secure-infer` 和 `locker.json`。私钥不写进文件、进程参数、记录或测试快照。清单、密文、签名和版本数据库位于测试临时目录，结束后删除。单独核实提供方可用 `tests/engineering04/provider.py`，省略 `--jxz`。对不支持 CMS ML-KEM 的 3.5.10 另加 `--expect-cms-disabled`，要求 API 和外部命令真实地封装失败。

实际部署应从可信密钥服务取得句柄或测试私钥管道。以下是已构建 CLI 的接口约定。文件路径须受调用者控制，输出允许原子替换。不要将给定输出指向输入、密钥或数据库。

```text
provider version
provider probe
provider key-id PUBLIC_SPKI_DER
provider hash FILE
provider seal TRUSTED_CERT_DER INPUT OUTPUT_CMS
locker inventory ID KIND GENERATION RECIPIENT_SPKI_DER CMS OUTPUT_JSON
provider sign JSON OUTPUT_SIG                        (stdin signing key)
provider verify PUBLISHER_SPKI_DER JSON SIG
locker install ID KIND GENERATION PUBLISHER_SPKI_DER DB JSON SIG CMS
locker read ID KIND MINIMUM_GENERATION PUBLISHER_SPKI_DER DB
```

两个数据库命令从标准输入读取接收方私钥 DER。私钥导入只适合一次性实验。可在受信宿主上用 `crypto_retain` 保留一份外部 EVP_PKEY 引用，原句柄的所有权仍属于原提供方。每个 `own ProviderKey` 的正常退出与错误返回释放一次引用。调用方保证传入的原始指针、长度、可写性、独占期、libcrypto ABI 和句柄来源真实有效。应用不能把其他库实例的 EVP_PKEY 指针传进来。

- ID 和代次是正的有符号 64 位整数。种类 1 是数据文件，2 是只读 ANM1，3 是训练检查点，4 是 QISA。不同种类不能替换同一个 ID。模型示例在解码后使用首两项为 0.375、−0.25、其余为 0 的输入计算预测。检查点还还原优化器与训练轮次。线路只解析和检查，执行示例见 [protected_aqi](../examples/security/protected_aqi.aeth)。
- 使用 [OpenSSL CMS](https://docs.openssl.org/3.6/man1/openssl-cms/) 与已有的 [RFC 9936](https://www.rfc-editor.org/rfc/rfc9936.html) 限定格式。ML-KEM-768 用于封装，HKDF 与 AES 密钥包装由库执行，AES-256-GCM 提供内容机密性和认证。随机源为 [RAND_bytes](https://docs.openssl.org/3.6/man3/RAND_bytes/)，CMS 生成内容密钥和 nonce。没有提供方时不写出明文替代品。
- 独立的 [EVP 签名](https://docs.openssl.org/3.6/man3/EVP_DigestSignInit/) 对清单原始 UTF-8 字节做 Ed25519 或 [ML-DSA-65](https://docs.openssl.org/3.6/man7/EVP_SIGNATURE-ML-DSA/) 分离签名。由受信策略另行提供发布者公钥与接收方证书。示例不替调用者做 PKI 路径验证或撤销。只凭接收方公钥即可制作密文，因此接收者不能将解密成功当作发布者签名。
- 先验签，再解析清单。比对 ID、种类、代次、长度、密文 SHA-256、接收人 SPKI SHA-256 和 CMS 格式。清单上限 1 KiB，明文上限 16 MiB。认证前不解析明文。调用方保证整段密文在检查和消费期间不可被修改。BIO 只在认证和长度校验后向同步回调开放，回调禁止保留指针。验证回调不得发出外部效果，提交后才能交付结果。
- 写入使用同一个受信 SQLite 文件与本地文件系统。先取写事务，再检查并[严格递增代次](https://www.sqlite.org/lang_upsert.html)，用[原子提交](https://www.sqlite.org/atomiccommit.html)同时替换密文、清单和签名。轮换需要调用者独立更新可信公钥并使用正确的新接收者。更高代次的错误文件不会覆盖旧记录。受信版本库被删除、替换或恢复到旧备份时需外部可信下限。离线无状态加载没有防回滚能力。
- 显式清零可写的私钥输入、解密 BIO、模型参数与优化器的正常消费副本，不保证清除 Python 测试进程、系统缓冲、寄存器、异常退出或其他内存副本。解密后的宿主可以看到数据。记录的 SHA-256 是测试指纹。计算差分与模型准确率单独核对，均不能做身份认证。网页公开权重与 BB84 教学数据不参与这里的密钥管理。

## 受保护的本机推理

`locker.py` 会自动签发测试凭证，从数据库启动[受保护服务](../examples/security/serve.aeth)，用独立 FP64 实现核对结果并测试错误输入。加 `--soak-seconds 3600` 可在撤除临时文件后继续运行同一进程一小时，额外需要 psutil。一次性密钥由测试进程生成，程序通过标准输入接收 DER，不需要准备自己的密钥。

已经用 `locker install` 安装两个模型时，可以单独构建和使用服务。下面假定 ID 15 是 MLP，ID 12 是混合模型，最低代次均为 2，发布者公钥由可信渠道提供。启动命令从标准输入读取一个接收者 DER 私钥直到 EOF，必须由可信提供方通过匿名管道输入。不要在命令行、环境变量或普通文件里传递私钥。

```sh
AETHC="$BIN/aethc-native" sh scripts/build_inference.sh --protected "$LIB" "$OUT/secure-infer"
"$OUT/secure-infer" "$DB" "$PUBLISHER_DER" 15 2 12 2 18132 2 16 65536
```

两条记录在同一只读事务内逐份验证。回调只填充未对外可见的工作区。全部完成后才监听 IPv4 回环端口，首行 `generations` 为实际代次。检查点、模型类型或数据集不符、第二份验签失败、提供方不可用都会终止启动。程序不会改读明文。每个客户端仍按[原协议](TASKS04.md)连接。回环访问没有身份认证，同机可达进程可以调用服务。退出时先合并线程，再清零参数、优化器和服务结构。

两个 ID 各有代次下限。读快照不把两次独立写入变成联合发布。协调轮换时先完成两条安装，更新受信的公钥、接收者和下限，再重启服务。已有进程继续使用原模型。默认日志模式不变。对于已启用 WAL 的本地数据库，写入器请求 [SQLite 持久保留 WAL 与共享内存文件](https://www.sqlite.org/c3ref/c_fcntl_begin_atomic_write.html#sqlitefcntlpersistwal)。移动和备份时请遵守 [SQLite 的 WAL 规则](https://www.sqlite.org/wal.html#the_wal_file)。外部程序移除辅助文件后，只读客户端在某些系统会报 66，须由受信写入端恢复。

开发包可在本页第一条 `locker.py` 命令末尾加 `--soak-seconds 3600`，使用新的工作目录。下面的总入口仅供源码树使用。只传其中一个 OpenSSL 选项会在构建前报错。两个选项都省略时，`long` 跑公开模型。

```sh
python3 -B scripts/engineering04.py long --compiler "$BIN/aethc-native" --jxz "$BIN/jxz" \
  --openssl "$O/bin/openssl" --libcrypto "$LIB" --out "$OUT/long-protected"
```

在 M4 上，受保护模型服务用两个工作线程、16 槽队列，在第 2 代模型上运行 3,600.011 秒。开始计时前已删除临时密钥、明文文件和测试数据库。接收、完成终态和回收均为 61,973 项，遗漏为 0，结束时任务占用为 0 字节。60,955 条推理与模拟请求的回环延迟 p50/p95/p99 为 953/1,222/1,332 微秒。RSS 从 6,062,080 字节起，采样峰值和结束值均为 6,193,152 字节，描述符 6 个。CPU FP64 路径没有设备内存分配。模型只在启动时解密，延迟不含每次重新加载的成本。

## 认证后执行一次可取消推理

前面的 `locker.py` 也会编译[单请求示例](../examples/security/async_infer.aeth)，把同一公开模型经本地受保护存储加载到一个 `own Deployment`。用 `--backend c` 和默认 LLVM 各跑一次时请选择不同的 `--work-dir`。下面的补充检查只将公开样本的摘要、输入和概率用于比对。需要 Node、Clang 和 `wasm-ld`。带 LLVM 的完整开发包可直接指定以下两个工具，其他包请提供宿主路径。

~~~sh
export AETHER_WEB_CC="$BIN/llvm/bin/clang" AETHER_WEB_LD="$BIN/llvm/bin/wasm-ld"
python3 -E -s -B tests/engineering04/hybrid_web.py --compiler "$BIN/aethc-native" \
  --async-report "$OUT/locker/locker.json" --work-dir "$OUT/web-check"
~~~

`hybrid.json` 中的 `checks.protectedDeltas` 分别对应 O0、O2。可重复传入 `--async-report` 增加另一后端。`--browsers chromium firefox webkit` 需要额外的 Playwright 和浏览器。独立 Web 页面只使用随包的公开模型，不接收本机数据库、密钥、解密内存或主机任务句柄。

单请求程序的参数依次为 `DB ISSUER_PUBLIC ID MIN_GENERATION TIMEOUT_NS POLL_LIMIT X_MILLI [Y_MILLI]`，接收方私钥 DER 由测试二进制管道提供。模型需要两个坐标，`370 -250` 表示 `(0.37, -0.25)`。省略第二维用于检查输入维度错误。默认测试不保留私钥和数据库。

1. `store_read` 验证发布身份、种类、代次和内容后才回调。回调内解码并检查模型结构，回调返回后不再持有输入字节。存储操作后续失败时也清理临时模型。
2. `load(a)?` 成功后才创建任务。单调时钟从加载完成后开始计时。`infer` 在 `score(&d,row)?` 前后各挂起一次。轮询上限 0、1、2 或超时 0 均返回 75，时间充足且上限为 3 时成功。取消是协作式，正在运行的 `nn_predict` 会先执行完。
3. `@drop` 在任务结束、取消和提前退出时释放已接管的模型。示例核对解码和释放计数，成功时输出 `generation`、`polls`、`released` 与 `probability`。失败路径不输出预测结果。`tests/engineering04/deployment_types.py` 检查整个所有者的误打印、复制、重复移动、跨挂起借用和裸字段访问。

`own` 约束移动与清理。模型的只读策略必须由加载器和运行时维护。显式使用 `unsafe` 得到指针后，别名、外部修改、内存清理和宿主进程边界仍由提供者负责。把类型命名为 `Secret<T>` 或 `Verified<T>` 本身无法实现这些性质。

## 检查证据与边界

复制到工作目录后验证和运行，以免在安装目录生成 `target`。开发包中 `aether-verify` 与 `jxz` 同目录。自建工具链可在复制前设置 `export AETHER_VERIFY="$PWD/tools/verify/aether-verify"`。

```sh
mkdir -p "$OUT"
GATE="$(mktemp -d "$OUT/gate.XXXXXX")"
cp -R examples/security/gate/Jxz.toml examples/security/gate/src "$GATE/"
( cd "$GATE" && export AETHC="$BIN/aethc-native" && "$BIN/jxz" verify --strict && "$BIN/jxz" run --frozen )
```

三个函数实际用于 [secure_asset](../stdlib/secure_asset.aeth)。[局部检查器](VERIFY.md) 验证返回许可需要三个条件、长度受两个上界限制、成功释放后剩余计数为零。测试另外穷举全部 8 个状态组合。调用次序、外部释放结果、清理降低及加密实现仍受信，回调顺序与错误处理由 `tests/security_assets.py` 验收。

本机 macOS arm64 使用 [RFC 8032 第一组向量](https://www.rfc-editor.org/rfc/rfc8032.html#section-7.1)、SHA-256 的 abc 向量及 OpenSSL CLI 双向互操作。CLI 复用了同一系列库。3.5.10 可发现算法并通过签名测试，实际封装失败。3.6.5 与 4.0.3 均完成签名、CMS、旧版格式互读和事务测试。4.1.1 完成签名、封装与 CLI 解密测试。四进程同代发布恰有一个成功。独立测试在真实更新写入回滚日志、尚未提交时杀死子进程，随后校验完整性并重新加载上一代。此项覆盖进程中断，断电及损坏存储介质未测。

## 分块安装和轮换

`asset_store` 的分块接口只处理字节流，模型、检查点和 QISA 仍须各自的解析和语义校验。旧版单文件接口、`installed` 和清单格式不变。分块使用独立的 `stream_head` 和 `stream_body` 表及独立版本下限。迁移时从受信任的部署状态传入最低代次，不能凭空从旧表推导版本。

- `store_stream_write` 要求已认证的收件人证书、发行方私钥、长度和同步源。源必须填满指定区域，否则返回非零状态。[文件适配器](../examples/security/stream_file.aeth) 检查短读和多余字节。调用方应提供稳定的源快照。单个流为 1 字节到 32 GiB，每块最多 1 MiB，摘要表最多 1 MiB。32 GiB 是格式上限。事务日志、SQLite 页缓存和提供方工作区需另算。
- 每块通过 OpenSSL 生成独立的标准 CMS 信封，沿用既有的收件人和 AES-256-GCM 参数。[清单](../stdlib/asset_stream.aeth)由发行方签名，绑定格式、编号、用途、代次、总长度、分块大小、收件人 SPKI 和有序摘要表。摘要覆盖完整 DER。库不会从输入推导可信发行方，也不负责证书链、到期或吊销策略。
- `store_stream_read` 在同一 SQLite 读事务内先验清单和全部信封，再逐块重新认证后同步回调。末块损坏时不会提前交付首块。回调仅在调用期间借用指针，不得重入数据库或保留指针。第二遍仍可能遇到设备、读取或应用中止。应用应暂存输出，只有最终 `Ok` 才提交。`VerifiedStream` 是该次成功读取的回执，不能再次授权。`EncryptedAsset` 是密文视图，可以复制其描述符，所有者必须保存底层存储。
- 流式写入和轮换使用独立的 SQLite 连接，将 [页缓存目标](https://sqlite.org/pragma.html#pragma_cache_size) 设为约 2 MiB。超过目标后允许[提前写出脏页](https://sqlite.org/pragma.html#pragma_cache_spill)，页内只有密文和公开元数据。保留 `synchronous=FULL` 和现有日志模式。页缓存是建议值，不能据此限制进程峰值。回滚日志模式下，写入者可能更早申请排他锁。需要并发快照的应用应由数据库所有者提前配置和验证 WAL，并为新旧两代与日志预留空间。
- `store_stream_rotate` 在同一写事务中核对当前代次和签名，认证全部旧块，分块更换收件人，重签新代次并清理旧索引。新发行方和收件人的授权由宿主负责。切换前应保留旧密钥和可用的受信备份，轮换不会撤销已分发的副本或擦除介质中的旧页。失败后重试整个事务，不续写半成品。
- 发生异常中止或外部写入器清走 WAL 辅助文件时，授权宿主可显式调用 `store_recover` 以读写模式打开已有库，交给 SQLite 恢复日志。此操作既不创建文件库，也不认证内容。随后仍须执行完整的可信读取。只读加载器不会自动提权、降级到明文或接受旧版本。参见 [SQLite 只读 WAL 条件](https://www.sqlite.org/wal.html#read_only_databases)。
- `secret` 的 `own SecretBytes` 持有固定容量内存。传值移动，借用期内不得移交，显式清理和析构均调用 `OPENSSL_cleanse`。`with_secret` 的回调失败会清理缓冲。没有默认内容格式化或持久化接口。通过裸指针复制、系统换页、崩溃转储与硬件残留都超出此保证。生产密钥优先由系统或可信提供方持有。

以下测试只用一次性密钥和合成数据。日志只记状态、长度与版本，密钥走管道。测试命令依赖 Python，原生接口不依赖 Python。

```sh
python3 -B tests/consolidation041/provider.py --compiler "$BIN/aethc-native" \
  --openssl "$O/bin/openssl" --libcrypto "$LIB" --work-dir "$OUT/evp"
python3 -B tests/consolidation041/stream.py --compiler "$BIN/aethc-native" \
  --openssl "$O/bin/openssl" --libcrypto "$LIB" --work-dir "$OUT/stream" --large
```
