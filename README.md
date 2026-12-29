# PageForge　文档解析工作台

[![verification](https://github.com/wwt1733/pageforge/actions/workflows/verify.yml/badge.svg)](https://github.com/wwt1733/pageforge/actions/workflows/verify.yml)　[接口定义](pageforge/api.py) · [故障演练](tests/test_worker.py) · [并发结果](sample/workload.json) · [设计参考](SOURCES.md)

把 PDF、Office 文件和图片转换成可核对的分页正文。一个租户批量提交耗时文件时，其他租户仍能提交任务。文件损坏、解析器卡死或工作节点退出时，任务保留可追溯的执行记录。

![工作台中三份演示文件及文本复核界面](sample/preview.png)

## 三分钟试用

使用 Python 3.12 与独立虚拟环境。在仓库根目录执行下面两条命令，浏览器打开 [本机工作台](http://127.0.0.1:8211)。默认数据写在 `var/`，只监听本机。

```sh
python -m pip install -r requirements.txt
python -m pageforge serve
```

点击「载入示例文档」，翻到第 2 页，再打开「执行记录」。再次点击示例会复用同一份结果。选取一份内容损坏的 PDF 可以看到明确的错误码。试用文件完全由本机生成。

- PDF 先读文字层。启用 OCR 后，仅对没有文字层内容的页面做本机 CPU 识别。PNG、JPG、JPEG 需要 OCR。
- DOCX 按正文与表格顺序合并，XLSX 每张工作表一个单元，PPTX 每张幻灯片一个单元，UTF-8 文本按换页符拆分。Markdown 下载按单元输出标题和正文，不保留原始版式。
- 本机开启 OCR 需安装 `requirements-ocr.txt`，启动前设置环境变量 `ENABLE_OCR=1`。无图形界面的 Linux 需准备 OpenCV 系统库。图片识别以实际清晰度和语言为准。

## 共享部署

```sh
python checks/setup_env.py
docker compose up --build -d --wait
docker compose ps
```

在本机工作台输入新生成的私有 `.env` 里的 `TENANT_KEY`。Compose 使用独立 API、工作节点、PostgreSQL 16 与输入文件卷。需要多节点时执行 `docker compose up -d --scale worker=2`。可在 `.env` 中设置 `ENABLE_OCR=1` 后重新构建。使用 `docker compose down` 停止，数据卷保留。

```mermaid
flowchart LR
  A[浏览器或客户端] --> B[FastAPI]
  B --> C[(PostgreSQL)]
  B --> D[共享卷或 S3]
  C --> E[领取任务与续租]
  E --> F[独立解析子进程]
  D --> F
  F -->|有大小上限的管道| E
  E -->|分段写入及最终发布| C
```

| 配置 | 作用 |
| --- | --- |
| `TENANT_KEYS` | 原生进程采用逗号分隔的 `名称=密钥`，每个密钥至少 24 个 ASCII 字符。Compose 默认映射到 team。 |
| `DATABASE_URL` | 共享部署使用 PostgreSQL DSN。留空时使用本机 SQLite WAL，供单机演示。 |
| `DATA_DIR`、`S3_BUCKET`、`S3_ENDPOINT` | 默认共享本地目录。指定桶时使用 Boto3 的凭据链和可选服务端点，桶需预先建立。 |
| `CAPACITY`、`PARALLEL_PER_TENANT` | 每租户默认最多 48 个排队中和运行中任务，其中最多 2 个运行中。所有节点应使用相同配额。 |
| `WORKERS`、`JOB_TIMEOUT` | 每节点默认 2 个处理槽，每个文档默认 120 秒硬超时。 |
| `LEASE_MS`、`MAX_ATTEMPTS` | 默认租约 15 秒，临时故障最多执行 3 次。 |
| `MAX_UPLOAD_MB` | 默认 20 MiB。另有限制解压大小、单元数、单页文本、像素数和总输出的检查。 |

### 接口与一致性

写请求需要 `X-API-Key` 和 Content-Length。单机免密模式可使用 `X-API-Key: local`。部署时按租户签发密钥，放在请求头，避免写入 URL 和访问日志。

```sh
curl -H 'X-API-Key: local' -H 'Idempotency-Key: invoice-001' -F file=@sample/receipt.txt http://127.0.0.1:8211/api/jobs
```

上例使用仓库内的合成 UTF-8 文件。返回体给出 `job.id`，响应头 `Location` 指向任务。也可以直接上传 PDF、DOCX、XLSX 或 PPTX。

| 请求 | 语义 |
| --- | --- |
| `POST /api/jobs` | 新建返回 202。按租户、内容摘要、格式和 OCR 开关去重，重复返回 200。相同幂等键绑定到不同输入返回 409，容量已满返回 429 和 Retry-After。 |
| `GET /api/jobs/{id}`、`/events`、`/history` | 状态、SSE 快照和持久执行记录。SSE 连接结束可重连，当前状态以数据库为准。 |
| `GET /api/jobs/{id}/pages?after=0&limit=10`、`/markdown` | 按序号分页或流式导出。仅在全部单元写入且状态为 done 时开放，跨租户读取返回 404。 |
| `POST /api/jobs/{id}/cancel`、`/retry` | 取消后立即撤销租约、清除半成品。重试要求任务已失败或已取消，并重新检查容量。 |
| `GET /live`、`/ready`、`/api/capacity` | 检查 API 可用性、近期工作节点心跳、租户剩余容量和节点槽位。 |

1. 上传在文件落盘前检查容量，持久化对象后在租户锁内重新判定并登记任务。存储 I/O 在锁外进行。不同格式或 OCR 模式可共享同一份输入。
2. PostgreSQL 通过行锁与 `SKIP LOCKED` 协调领取，优先选择上次领取时间更早的租户。任务每次领取产生新租约，续租和写入均校验令牌与数据库时间。
3. 守护线程负责持有租约，子进程只负责读入、校验和解析。进程异常退出或存储读取失败后延迟重试。超时会终止子进程并显式失败，避免坏输入反复占用槽位。整个节点消失时由巡检线程回收过期任务。
4. 执行可能重复。逐页写入只接受连续编号，旧租约无法覆盖新结果。最后一个完整事务把结果切换为可读。

## 如何复验

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m checks.workload
python -m playwright install chromium
python -m checks.dashboard
```

指定独占的 `TEST_DATABASE_URL` 可验证 PostgreSQL，库名必须为 `pages_test`。测试会清理该库里的项目测试表。默认在临时目录使用 SQLite。安装 `requirements-s3test.txt` 后执行 `python -m checks.object_store`，通过回环 HTTP 连接 Moto 模拟的 S3，覆盖正常读写、内容损坏和缺失对象。安装 OCR 依赖后运行 `python -m checks.ocr` 复核一份混合 PDF。

[本机合成负载](sample/workload.json)使用 PostgreSQL、16 个 HTTP 客户端线程、两个处理节点实例，每个节点两个槽位。先暂停处理，48 次重复请求只建 1 个任务，此后 24 个新请求中 11 个接收、13 个被限流。第二租户仍可接收 12 个。启动处理后，24 个任务共 360 个文本单元按序校验通过。该组数据衡量排队行为，不能外推 OCR 吞吐。

## 运维边界

- 输入对象、正文和审计记录默认保留。对象写入与数据库提交分属两个系统，进程中断或并发争抢最后名额可能遗留无引用对象。清理前需停止写入并核对所有租户引用，备份时同步保存数据库与输入对象。
- 子进程有超时和结果上限，仍与父进程共享操作系统权限。处理不可信文件时需配合隔离的容器、内存和进程数限制、访问控制、恶意文件扫描及网络策略。
- 公开接入前配置反向代理的 TLS、上传限制、速率限制和密钥轮换。预览采用纯文本，导出的 Markdown 仍需由下游以安全模式渲染。
