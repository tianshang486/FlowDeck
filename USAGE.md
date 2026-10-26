# FlowDeck 使用与运维手册

> FlowDeck 是一个自研 Python 调度框架：APScheduler 3.x 的现代化前台，FastAPI + SQLite 后端，Vue3 构建的 Web 控制台已内置在 Python 包中（无需 Node 环境，开箱即用），并兼容 plombery 的 Python API。

## 1. 简介

FlowDeck 的核心能力：

- **代码即配置**：`@task` 定义任务、`register_pipeline(...)` 注册流水线，Cron/Interval 触发器随代码声明
- **Web 控制台**：仪表盘、流水线管理、实时日志终端、运行统计图表、停机日历、通知规则管理，全部内置
- **界面配置任务**：SQL / 存储过程任务直接在 Web 上编写，存数据库、保存即热注册进调度器（免重启）
- **补数与重跑**：指定历史日期区间逐日回填（`${data_date}` 自动覆盖）；失败 run 一键重跑整条或从失败任务断点续跑
- **暂停留痕**：UI 暂停后定时触发记为 SKIPPED（有迹可查），手动触发不受影响，重启后状态保持
- **停机日历**：节假日 / 维护窗口按日期区间自动跳过定时触发（全部任务或指定任务），手动运行与补数不受影响
- **失败告警**：failed / succeeded / timeout / missed 四类事件推送到 webhook（企业微信模板开箱即用）
- **漏跑巡检**：每小时自动对比「预期触发数 vs 实际运行数」，漏跑即告警
- **本地时间**：日志与数据库统一使用本地时区（根修 plombery 的 UTC 缺陷）

## 2. 环境要求与安装

- Python **>= 3.10**
- 无需 Node.js（前端产物已嵌入包内 `src/flowdeck/static/`）

### 方式 A：源码 editable 安装（开发与试点用）

```bash
# 在 FlowDeck 项目根目录（d:\py\FlowDeck）
python -m venv .venv
.venv\Scripts\Activate.ps1
uv pip install -e .
# 没有 uv 时可换：pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple
```

editable 模式下改 `src/` 代码立即生效，无需重装。

### 方式 B：安装 whl 包（分发给其他机器用）

whl 是自包含的分发包（后端 + 已构建的前端 UI 全部打包在内，约 0.9 MB），目标机器**无需源码、无需 Node**：

```bash
# 1. 在开发机打包（FlowDeck 项目根目录，产物在 dist/ 下）
uv build    # 产出 dist\flowdeck-0.2.0-py3-none-any.whl 与 .tar.gz

# 2. 把 whl 拷到目标机器，任意目录执行
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install 路径\flowdeck-0.2.0-py3-none-any.whl -i https://pypi.tuna.tsinghua.edu.cn/simple
```

安装后即拥有后端 + Web UI + 调度器 + `flowdeck` 命令（见第 3 节）。打包流程细节（版本号、验证步骤）见 DEVELOPMENT.md 第 9 节。

> 已验证：纯净 venv 安装 whl 后 `flowdeck` 一键启动，health 接口与 Web UI 首页均正常——开箱即用闭环成立。

## 3. 5 分钟上手

### 一键启动（安装后即有的 `flowdeck` 命令）

```bash
flowdeck                     # 默认 127.0.0.1:8655
flowdeck --host 0.0.0.0 --port 9000    # 自定义监听地址与端口
```

启动后浏览器访问 **http://127.0.0.1:8655**（交互式 API 文档见 http://127.0.0.1:8655/docs）。

**注意定位**：`flowdeck` 命令只启动「控制台 + 调度器」，**不加载任何业务流水线**（没有 pipeline 注册代码可 import）。它适合：验证安装是否成功、作为纯控制台查看历史运行数据、管理通知规则。**要跑自己的业务流水线，必须用下面带注册代码的入口方式。**

### 跑 demo（了解 FlowDeck 全部能力）

```bash
# 在 FlowDeck 项目根目录
.venv\Scripts\python.exe example\demo_app.py
```

demo 注册了 5 个流水线，覆盖全部典型用法：

| 流水线 | 触发方式 | 演示内容 |
|---|---|---|
| demo_heartbeat | 每 30 秒 | 多级别日志、任务输出数据 |
| demo_report | 每天 08:00 | pydantic 参数表单、手动带参运行 |
| demo_etl | 纯手动 | 三任务链（抽取→转换→加载）、上游输出流向下游 |
| demo_flaky | 纯手动 | 约 50% 概率失败（失败告警/重试演示） |
| demo_timeout | 纯手动 | sleep 60 秒 + 超时 1 秒（超时中断演示） |

页面总览：左侧边栏六个入口——**总览 / 流水线 / 任务配置 / 停机日历 / 通知规则 / 设置**；顶栏为当前页标题与主题切换按钮。

![总览仪表盘：统计卡 / 失败榜 / 未来 24h 执行时间线](docs/images/usage-dashboard.png)

## 4. 把 FlowDeck 接入自己的项目

最小示例（可直接参考 `example/demo_app.py`）：

```python
from apscheduler.triggers.cron import CronTrigger
from flowdeck import Trigger, get_logger, register_pipeline, task


@task
async def my_job():
    logger = get_logger()   # 任务函数内调用，自动写入本次运行的日志
    logger.info("开始干活")
    return {"ok": True}     # 返回值自动落盘为任务输出，UI 可查看


register_pipeline(
    id="my_pipeline",
    tasks=[my_job],                          # 多任务按顺序执行，上游返回值传给下游
    triggers=[Trigger(id="daily", schedule=CronTrigger(hour=8))],  # 省略则纯手动
)
```

常用参数：

| 参数 | 说明 |
|---|---|
| `id` | 流水线唯一标识（重复注册幂等跳过） |
| `tasks` | 任务列表，顺序执行；下游任务声明位置参数即可接收上游输出 |
| `params` | pydantic BaseModel 类，声明后 UI/API 手动运行可传参（定时运行用默认值） |
| `triggers` | `Trigger(id=..., name=..., schedule=CronTrigger/IntervalTrigger(...))` 列表 |
| `timeout_seconds` | FlowDeck 扩展：单次运行超时秒数，超时标记失败并发 timeout 事件 |
| `Trigger(paused=True)` | 代码级暂停：该触发器完全不进调度器 |

任务级失败重试（FlowDeck 扩展）：

```python
@task(retries=3, retry_delay=5)   # 失败后最多再试 3 次、每次间隔 5 秒（固定间隔）
async def fetch_data():
    ...
```

- `retries`：额外重试次数（总尝试 = retries+1），默认 0 不重试，按需配置；
- `retry_delay`：每次重试前等待秒数，默认 0；
- 仅普通异常触发重试；pipeline 超时取消不重试；重试期间占用 `timeout_seconds` 预算；
  重试过程写入运行日志（`Task xxx failed (attempt 1/3), retrying in 5s`），全部尝试耗尽才记任务失败。

启动方式（uvicorn factory）：

```python
# app.py 末尾
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("flowdeck:get_app", host="127.0.0.1", port=8655, factory=True)
```

关键点：只要 `import` 到注册代码的模块被加载（如上例顶层注册），`flowdeck:get_app` 启动时会自动挂好调度器、数据库与 Web UI。

> **为什么业务项目不用 `flowdeck` 命令启动？** 命令行入口无法加载你的注册代码（它不知道你的模块在哪）。带流水线的项目一律以「自己的 python 脚本」为启动入口（如 `python app.py`、`python app_flowdeck_pilot.py`）；`flowdeck` 命令留给纯控制台场景（见第 3 节）。

## 5. 配置参考

配置加载优先级：**init 参数 > 环境变量（`FLOWDECK_` 前缀）> yaml 配置文件 > 默认值**。

yaml 文件路径：环境变量 `FLOWDECK_CONFIG` 指定，默认 `./flowdeck.config.yaml`（相对启动目录）；文件不存在时静默使用默认值。

> **嵌入已有项目的部署（如 TotalScheduled）可以不建此文件**：宿主应用把数据源注入 `settings.datasources`（如 sql_jobs.yaml 的 databases 段经 `inject_datasources()` 合并）后，数据源即单点维护在宿主配置里；系统设置类字段（保留天数/认证等）走设置页存数据库，通知规则在通知规则页维护（存 DB）。

**yaml 与 DB 的分工**（哪些配置放哪，不是「全部进 DB」）：

| 配置项 | 载体 | 为什么 |
|---|---|---|
| `database_url` / `storage_dir` / `allowed_origins` | yaml / env | **启动引导**：连接数据库之前就要用到（鸡生蛋问题），DB 存不了 |
| `datasources` / `api_credentials` | yaml / env（宿主项目可代码注入） | **密钥铁律**：连接串与密钥绝不入库——DB 里的任务/凭证只存名称（引用表，ADR-13） |
| `retention_days` / `auth` / `smtp` / 时间显示 | yaml/env 给**初始默认值**，设置页（DB）**覆盖** | 运行期可在线改、重启保持；yaml 只决定第一次启动前的默认 |
| 通知规则 | 仅 DB（通知规则页 / API，即时生效） | 0.3 起移除 yaml 双轨，规则单点维护在界面 |

项目根**没有** `flowdeck.config.yaml` 时一切走默认值 + DB，完全合法（本项目当前即是此状态）。

| 字段 | 默认值 | 说明 | 环境变量 |
|---|---|---|---|
| `database_url` | `sqlite:///./data/flowdeck.db` | SQLAlchemy 连接串（相对启动目录） | `FLOWDECK_DATABASE_URL` |
| `allowed_origins` | 三个本地地址 | CORS 允许来源列表；前端 dev 模式需加 `http://localhost:5173` | `FLOWDECK_ALLOWED_ORIGINS`（JSON 数组） |
| `storage_dir` | `.flowdeck` | 运行产物目录（日志 JSONL、任务输出 JSON） | `FLOWDECK_STORAGE_DIR` |
| `retention_days` | `90` | 数据保留天数；每日 01:00 自动清理过期 runs 与文件产物；`0` 或负数 = 不清理 | `FLOWDECK_RETENTION_DAYS` |
| `auth` | 不配置 | Basic Auth（见下）；不配置即不启用 | `FLOWDECK_AUTH`（JSON 对象） |

| `datasources` | `{}` | 数据源连接串表（名称 → ODBC 连接串或 SQLAlchemy URL，见下方模板），任务配置页的 SQL/存储过程任务按名称引用；凭证只在配置文件维护，任务定义只存名称不落库 | 建议写 yaml |

> 复杂字段（列表/对象）建议直接写 yaml，环境变量方式需传 JSON 文本，以 `config.py` 为准。

> **SQL Server 任务前置依赖**：`pyodbc` 是 Python 库，会随 FlowDeck 自动安装；但 **Microsoft ODBC Driver for SQL Server 是系统级驱动，Windows 不自带**，需在服务器上手动安装（[官方下载](https://learn.microsoft.com/zh-cn/sql/connect/odbc/download-odbc-driver-for-sql-server)）。未安装时任务报 `IM002 / Data source name not found`（错误信息已转译为中文指引）；任务配置页的数据源下拉也会实时标注「驱动未安装」。

**数据源配置模板**（`datasources` 段，凭证不落库；界面定义的任务按名称引用）：

```yaml
datasources:
  # 模板式（推荐）：type 三选一（mssql / mysql / postgres），填信息即用，
  # 驱动由 FlowDeck 决定，无需关心驱动安装；未知字段直接报错防拼错
  报表库:
    type: mssql
    host: 192.168.x.x
    database: Report
    username: user
    password: password
  MySQL库:
    type: mysql
    host: 192.168.x.x
    port: 3306          # 可选，缺省 3306
    database: dbname
    username: user
    password: password
  PG库:
    type: postgres
    host: 192.168.x.x
    database: dbname
    username: user
    password: password
  # 自定义连接串（逃生口）：数据库特殊或需特殊参数时直接写，
  # 支持 ODBC 连接串 / SQLAlchemy URL，启动时校验格式，非法直接拒绝启动
  特殊库: "DRIVER={ODBC Driver 18 for SQL Server};SERVER=192.168.x.x;DATABASE=Report;Trusted_Connection=yes"
  # 其他有 ODBC 驱动的数据库（ClickHouse / 达梦 / 人大金仓等）同样走字符串逃生口：
  ClickHouse: "DRIVER={ClickHouse ODBC Driver (Unicode)};SERVER=192.168.x.x;PORT=8123;DATABASE=default;UID=user;PWD=password"
```

模板字段：`type`（必填）/ `host`（必填）/ `database`（必填）/ `port`（可选，mssql 1433、mysql 3306、postgres 5432）/ `username`、`password`（可选）/ `driver`（可选，mssql 缺省 ODBC Driver 17 for SQL Server）。

驱动安装：**包本体不预装任何数据库驱动**，按数据源类型按需安装（SQL Server 的 pyodbc 为 pip 包，MySQL/PostgreSQL 驱动为纯 pip 包无系统级依赖；SQL Server 另需系统级 ODBC Driver，Windows 不自带，[官方下载](https://learn.microsoft.com/zh-cn/sql/connect/odbc/download-odbc-driver-for-sql-server)）：

```bash
pip install "flowdeck[mssql]"      # → pyodbc（SQL Server 及一切走 ODBC 逃生口的库）
pip install "flowdeck[mysql]"      # → PyMySQL
pip install "flowdeck[postgres]"   # → psycopg[binary] 3.x
```

**三条执行路径（连接串形态自动分派，零迁移）**：

| 路径 | 连接串形态 | 支持的库 | 边界 |
|---|---|---|---|
| PEP 249 直连（pip 驱动，首选） | `mysql://`、`mysql+pymysql://`、`postgresql://`、`postgresql+psycopg://`、`postgresql+psycopg2://` | MySQL、PostgreSQL、Doris（MySQL 协议 9030 端口，直接用 mysql 模板/URL） | 驱动按 URL 声明精确执行，不偷换；URL query（charset/ssl 等）完整透传 |
| SQLAlchemy 通用方言（特殊库首选） | 其余一切 `scheme://` URL（`clickhouse+connect://`、`hive://`、`oracle://`、`ibm_db+ibm_db://`…） | 支持面 = 你 pip 装的方言包（`clickhouse-connect`、`pyhive`、`ibm-db-sa`、达梦 `db-dm` 等），Airflow/Superset 同思路 | 仅 SQL 脚本任务（存储过程语法各异仍走专用路径）；多语句受方言限制；连接超时建议 URL query 写 `connect_timeout=30`，整体兜底为任务超时 |
| pyodbc（备选兜底） | 传统 ODBC 串 `DRIVER={...};SERVER=...` 与 `mssql+pyodbc://` URL | SQL Server 生产路径；一切有系统级 ODBC 驱动的库 | 需系统级 ODBC 驱动（非 pip） |

特殊库示例（ClickHouse / Doris / Hive）：

```yaml
datasources:
  # ClickHouse：pip install clickhouse-connect 后直接可用（官方 SQLAlchemy 方言）
  clickhouse: "clickhouse+connect://user:pass@ch-host:8123/default"
  # Doris：MySQL 协议（FE 9030），零额外依赖，直接走 mysql 模板
  doris:
    type: mysql
    host: doris-fe-host
    port: 9030
    database: analytics
  # Hive：pip install "pyhive[hive]"（Windows 下 sasl 依赖可能需额外处理）
  hive: "hive://user@hive-host:10000/default"
```

未安装时任务报中文提示并附对应安装命令；任务配置页数据源下拉实时标注驱动可用性（mssql 按 pyodbc 包与本机 ODBC 驱动对照，mysql/postgres 按 URL 声明的驱动精确判定，通用路径按 SQLAlchemy 方言注册探测），选中未安装的数据源会弹窗提醒；下拉框旁的「测试连接」按钮可在保存前验证真实连通性（与任务执行同一路径）。存储过程任务的多结果集采集在 mssql/mysql/postgres 路径语义一致（每结果集最多保留 20 行）；通用方言路径的 engine 按连接串全局缓存复用连接池（借出前自动探活，数据库重启不残留死连接）。

**运行时配置（Web 设置页在线修改，存 DB，优先级高于 yaml/env）：**

- **数据保留天数**：设置页「数据管理」，保存后立即生效
- **时区校验期望偏移**（`expected_utc_offset`）：设置页「服务配置」，格式 `+HH:MM`/`-HH:MM`，留空关闭检测；保存后即时生效
- **CORS 允许来源**（`allowed_origins`）：设置页「服务配置」，每行一个来源（支持 `*`）；保存后**需重启服务生效**（中间件启动时绑定）
- **Basic 认证**：设置页「服务配置」，可在线启用/停用/改凭证，保存后即时生效（密码仅写入、永不回显）；忘记密码时删除 DB `app_settings` 表 `auth_config` 行即可恢复

**开启 Basic Auth**（公网/局域网暴露时建议启用）：

```yaml
# flowdeck.config.yaml
auth:
  username: admin
  password: "换成你自己的密码"
```

或直接在 Web 设置页「服务配置 → Basic 认证」中启用。启用后所有 `/api/*` 端点要求认证（`/api/health` 与 WebSocket 除外）。浏览器首次访问受保护数据时，前端会弹出一个原生认证小窗口，登录成功后自动刷新页面。

## 6. Web UI 使用指南

侧边栏导航：**总览 / 流水线 / 任务配置 / 停机日历 / 通知规则 / 设置**。

> 下文截图为 demo 环境真实运行画面（暗色主题为默认；浅色主题见 6.9 节）。

### 6.1 总览（仪表盘，路由 `/`）

- 顶部 4 张统计卡：**今日运行 / 今日成功率 / 运行中 / 近 7 天**（含成功、失败、跳过分类计数）
- **失败榜**：最近 10 条失败运行，点击流水线名或 Run 号可跳转详情；无失败时显示绿色安抚文案
- **未来 24h 执行时间线**：按时间排序的即将运行计划，1 小时内的条目琥珀色高亮
- 页面每 30 秒自动刷新（切到后台标签页时暂停，回到前台立即补刷）

![总览仪表盘](docs/images/usage-dashboard.png)

### 6.2 流水线列表（路由 `/pipelines`）

- 顶部**搜索框**按 id/名称实时过滤；旁边状态 chips：**全部 / 运行中 / 已暂停**
- **批量操作**：首列勾选框支持单选/多选/表头全选；勾选后列表顶部浮出操作条——**批量恢复 / 批量暂停 / 清除选择**，并显示已选数量
- 每行显示：描述、状态、最近运行、下次执行、触发器摘要；**暂停的行在状态列显示「暂停至 {时间}」徽标**（设置了定时恢复时）
- 行尾操作按钮：
  - **立即运行**：无参数的流水线直接触发并跳转运行详情页；有参数的跳到详情页填表单
  - **暂停 / 恢复**：点暂停弹对话框，两种模式——**一直暂停**（需手动恢复）/ **暂停至指定时间**（到时后下一次定时触发自动恢复执行）；批量暂停同样走该对话框，可统一设定恢复时间；恢复按钮直接生效
- 点击行任意位置进入流水线详情页

![流水线列表：状态 chips + 每行操作按钮（demo_flaky 显示「暂停至」徽标）](docs/images/usage-pipelines.png)

表头全选后浮出批量操作条：

![批量勾选后的操作条](docs/images/usage-pipelines-batch.png)

### 6.3 流水线详情（路由 `/pipelines/{id}`）

- 头部操作组：**立即运行**（有参数时弹出参数表单弹窗，按 pydantic 校验后提交）、**暂停/恢复**、**查看统计**链接
- **任务列表**：展示每个任务的 id/名称/描述
- **触发器区**：每个触发器一行，点击展开**未来执行计划**（未来 5 次触发时间）；行内有**禁用/启用**按钮（带确认弹窗），只关单个触发器不动整条流水线
- **运行历史表**：状态筛选下拉（全部/成功/失败/…）、上一页/下一页（每页 15 条）、30 秒自动刷新；点击行进运行详情

![流水线详情：任务列表 / 触发器区 / 运行历史表](docs/images/usage-pipeline-detail.png)

点击触发器行展开未来执行计划：

![触发器的未来执行计划](docs/images/usage-pipeline-triggers.png)

### 6.4 运行详情（路由 `/runs/{runId}`）

- 头部：状态徽标、耗时、开始/结束时间、触发来源徽标（**scheduled=定时，api=手动**）、输入参数折叠块
- **运行中显示「停止」按钮**：点击并确认后向正在执行的 run 投递取消（kill）——run 落 FAILED 终态（错误注明 `run cancelled by user (kill)`），任务级错误同步留痕，之后可正常走「重新运行 / 断点续跑」；取消在任务最近的 await 点生效，纯同步阻塞型任务会在执行完后才终止
- 失败时显示醒目错误块，可展开完整 traceback
- **任务进度列表**：每个任务的耗时与状态，点击展开该任务的**输出数据**（JSON 美化展示）
- **日志终端**：先拉全量日志，运行中通过 WebSocket 实时追加新行，运行结束自动收尾；头部有错误/警告计数
- 右上**重新运行**按钮，两种模式（均复用原 run 的输入参数快照，并记录「重跑来源」链接到原 run）：
  - **整条重跑**：从第一个任务完整再跑一遍
  - **断点续跑**：仅对失败的 run 可用——已成功任务不重复执行，从失败任务开始跑；已成功任务的输出数据直接复用原 run 落盘的产物（原产物文件已被保留期清理时续跑直接失败，宁可失败也不带错数据继续）
  - ⚠️ 重跑是真实执行（SQL 会再次写库）：带写操作的流水线重跑前务必确认幂等性或先清理已写入的数据，页面警示文案中已提示

![运行详情（成功）：任务输出 JSON 展开 + 日志终端](docs/images/usage-run-detail.png)

失败运行：顶部错误块显示失败原因。下例为 pipeline 超时被中断（可展开完整 traceback）：

![运行详情（失败）：错误块 + traceback](docs/images/usage-run-failed.png)

下例为用户在运行中点击「停止」后的留痕（错误注明 kill、任务级错误、日志 WARNING）：

![运行详情（失败）：停止后的错误块 + 任务留痕 + 日志 WARNING](docs/images/usage-run-stop.png)

### 6.5 运行统计（路由 `/pipelines/{id}/stats`）

- 头部周期切换：**30 / 90 / 365 天**
- 汇总指标卡：总运行、成功率、平均耗时、最大耗时
- **时长趋势折线图**（成功/失败分色散点）、**状态分布环形图**（ECharts）
- **日历热力图**：按天着色运行量，点击某日展开当日运行明细列表

![运行统计：指标卡 + 时长趋势 + 状态环形 + 日历热力图](docs/images/usage-stats.png)

### 6.6 任务配置（路由 `/ui-tasks`）

不写代码、不改配置文件重启，直接在 Web 上维护三类任务：**数据库任务**（SQL 脚本 / 存储过程两种执行方式）/ **HTTP 请求** / **Python 脚本**。

- **列表页**：表格列出全部任务（id、名称、类型徽标、目标、cron、超时、重试、启用开关、「已注册」状态）；右上**新建任务**为下拉菜单（数据库任务 / HTTP 请求 / Python 脚本——SQL 与存储过程本质都是数据库，合并为一项，弹窗内再选执行方式），每行**编辑 / 补数 / 删除**操作（删除有确认弹窗）
- **「目标」列按类型显示**：SQL / 存储过程显示数据源名，HTTP 请求显示所引用的 API 凭证名（无认证显示 `—`），Python 脚本显示 `—`

![任务配置列表](docs/images/usage-ui-tasks.png)

- **编辑形态按类型分派**：SQL / 存储过程走**弹窗表单**（沿用原有交互）；HTTP 请求 / Python 脚本走**独立全屏编辑页**（左配置 / 右「渲染预览 + 真实测试」双栏，两者布局与 SQL 差异大，不复用弹窗）

#### SQL 脚本 / 存储过程（弹窗编辑）

- **编辑表单**字段：
  - **id**：唯一标识，字母/数字/下划线（不能以 `__` 开头，系统保留）；创建后不可改
  - **执行方式**：`SQL 脚本` = 直接执行 SQL 脚本；`存储过程` = 调用存储过程，只需填过程名（两者底层执行路径不同，故保留双选项；产品层合并为「数据库任务」）
  - **数据源**：下拉选择，选项来自配置文件 `datasources` 段（连接串/凭证不出配置文件、不落库）
  - **SQL 脚本 / 过程名**：多行文本框直接写，支持 `${变量}`（见下）
  - **参数**：仅存储过程类型——键填过程形参名（如 `@数据日期`），值支持 `${变量}`
  - **cron**：5 段式表达式，每行一个（多行 = 多个定时触发）；留空 = 纯手动
  - **超时秒数 / 重试次数 / 重试间隔 / 并发策略**：与代码任务的 `timeout_seconds` / `retries` / `retry_delay` / `concurrency` 同语义——超时默认不限制、0 次重试；**并发策略三选一**：`跳过本次`（默认，上次尚未结束时放弃本次触发并留痕）/ `取消旧运行`（终止在跑的上次再执行本次）/ `允许并行`（互不等待）；HTTP / Python 全屏编辑页的「并发策略」与调度选项同区（共享同一组控件）
  - **启用开关**：关闭后任务从调度器移除（「已注册」变否），定义保留在库中，随时可再启用

![任务编辑表单：类型 / 数据源 / 脚本 / cron / 超时重试](docs/images/usage-ui-task-edit.png)

- **预览**：不连数据库，即时渲染变量替换后的最终脚本/参数，保存前确认将要执行的内容
- **测试连接**：数据源下拉框旁按钮——与任务执行走**完全相同的路径**建立真实连接并执行 `SELECT 1`（地址 / 凭证 / 库存在一次验全）；成功显示耗时，失败就地显示转译后的修复指引（缺 pip 驱动 / 系统级 ODBC 驱动 / SQLAlchemy 方言未装等），保存任务前即可确认数据源可用，不用等到第一次运行才暴露问题
- **保存即生效**：新建/修改/删除都实时注册或注销进调度器，**无需重启服务**
- **补数/回填**：对指定历史日期区间**逐日各执行一次**（每日自动把 `${data_date}` 覆盖为该日期、其它变量取默认值）；日期严格串行防同表并发写入；单个日期失败不中断后续日期；每次补数受 90 天区间上限保护；手动动作不受 UI 暂停影响（与「立即运行」一致），可配合暂停功能「提前暂停定时 + 手动补数」修复历史数据

![补数/回填对话框：选择日期区间逐日回填](docs/images/usage-ui-task-backfill.png)

#### HTTP 请求（全屏编辑页）

调内网 / 外部接口（ERP、报表网关、内部服务），左栏填请求、右栏即刻渲染预览与真实试跑：

![HTTP 请求任务全屏编辑页：左侧请求配置 / 右侧渲染预览与测试](docs/images/usage-ui-task-http.png)

- **请求配置**字段：
  - **方法**：`GET` / `POST` / `PUT` / `PATCH` / `DELETE` / `HEAD` / `OPTIONS`
  - **URL**：支持 `${变量}`（如 `https://api.x.com/v1/orders?d=${data_date}`）
  - **认证**：`无认证` / `使用凭证`（下拉选项来自配置文件 `api_credentials` 段，**只列名称与摘要，绝不下发密文**）
  - **查询参数 / 请求头**：键值表，每行可**单独启用/停用**，可标记为 `secret`（掩码标记；渲染预览与任务输出里的该值恒为 `***`）
  - **请求体**：按模式切换——`无` / `JSON`（保存/预览时校验 JSON 合法性，非法即 422 并指出位置）/ `表单（form）` / `multipart（文本字段）` / `文本（text，可自定义 Content-Type）`
  - **请求选项**：超时秒数、校验 TLS（内网自签证书可关闭）、是否跟随重定向、最大重定向次数
  - **成功判定**：**状态码范围**（如 `200-299`、`200,201`，支持逗号分隔多段）+ **JSON 断言**列表（路径如 `$.code` / `$.items[0].id`；运算符 `存在` / `等于` / `不等于` / `包含` / `正则` / `大于` / `小于`；每行可启用/停用）
  - **响应处理**：响应体截断上限（KB，防大响应撑爆存储）、需采集的响应头白名单、是否存储响应体（JSON）
- **右侧面板**：**渲染预览**（脱敏后的方法/URL/请求头/查询/请求体，密钥显示 `***`）、**测试请求**（真实发一次，展示状态码 / 耗时 / 响应头 / 响应体，失败就地给出中文可操作文案）、**保存**、**返回**
- **任务输出**（落 run 详情，可直接阅读）：`request`（方法/URL/脱敏请求头/体预览）、`status_code`、`elapsed_ms`、`response_headers`、`body`、`body_bytes`、`body_truncated`、`verify`（`passed` + 每条断言明细 + 失败原因）
- **判定不通过**：run 记 FAILED，错误直接指明失败项（如 `$.code 期望 0 实际 3`）并附响应摘录
- **明确不做**：文件上传（multipart 仅文本字段）、分页/轮询抓取、Cookie/登录会话、OAuth2 授权码与 refresh、代理（走环境变量）、按状态码重试（统一交给任务的「重试次数」）

#### Python 脚本（全屏编辑页）

把一小段一次性脚本（清洗、比对、通知前处理）直接贴进平台跑，免开工程：

![Python 脚本任务全屏编辑页：脚本正文框 / 右侧渲染预览与测试](docs/images/usage-ui-task-python.png)

- **脚本正文**：等宽文本域直接写，支持 `${变量}`（执行前渲染）
- **脚本可用对象**：`params`（本次最终变量表 dict）、`logger`（`info`/`warning`/`error`/`debug`：既写 run 日志，也在测试面板回显；只接受单条消息，如 `logger.info(f"x={x}")`，不支持标准库 printf 多参写法 `logger.info('%s', x)`）、`json`、`datetime`、`re`
- **结果契约**：把要留档的结果赋给 `result` 变量即作为任务输出落盘；未赋值不算失败（输出里带一句提示）
- **右侧面板**：**渲染预览**（渲染后脚本 + 语法检查结果）、**测试脚本**（真跑一次，展示 `result` 与回显日志；超时会立即返回而不拖住页面）、**保存**、**返回**
- **语法预检**：保存时即用 `compile()` 校验，语法错返回 422 并给出**行号与该行原文**，不必等到运行才暴露
- **运行期报错**：自动剥掉框架内部栈帧，只保留脚本自身的调用链并映射回脚本行号，形如 `第 2 行: ZeroDivisionError: division by zero` + 该行原文，再走既有的 run FAILED + 通知链
- **不做沙箱（如实声明）**：能贴脚本的人 = 能读写本机文件/网络/环境变量，任务配置页因此是**高权限入口**，生产环境务必靠平台认证 + 内网部署保护；`超时秒数` 对已进入 C 扩展或死循环的线程**杀不掉**，只会把 run 记为 FAILED（与 SQL 阻塞路径同一限制）

#### 动态参数（四类任务共用）

四类任务共用同一套「声明式动态参数」：在任务里声明一张参数表，参数即可用 `${参数名}` 在 **SQL 脚本 / 存储过程参数值 / HTTP 的 URL·查询·请求头·请求体 / Python 脚本** 里通用，并**自动出现在「立即运行」弹窗**中供填写，无需额外改动前端。

- **参数表字段**：`参数名`（须与 `${}` 占位符一致：字母/下划线开头，仅字母数字下划线）/ `默认值`（可留空，**支持嵌套引用**，见下）/ `是否必填` / `用途说明`
- **从主体提取参数（按用声明）**：编辑页参数表旁的**「从主体提取参数」按钮**——静态解析任务主体反推参数建议（Python 用 AST 识别 `params['x']` → 必填、`params.get('x', 字面量)` → 选填+默认值；SQL / 存储过程 / HTTP 用正则扫 `${占位符}`，内置时间变量除外），**只解析不执行**。建议以勾选列表呈现（已声明的名字自动排除），勾选后点「添加选中项」合并进参数表，声明由你确认而非自动生效。识别不了的写法（动态键、非字面量默认值、对 `params` 重新赋值）如实标注「请人工声明」，绝不猜；脚本有语法错误时提示先修复再提取

![动态参数：参数定义表 + 从主体提取参数建议](docs/images/usage-ui-task-params.png)

- **取值优先级**：**本次运行/补数传入 > 参数默认值 > 内置时间变量默认值**
- **嵌套引用**：默认值与传入值里的 `${引用}` 会**递归展开为实际值**——如默认值填 `${data_date}`，运行时自动变成实际数据日期，补数覆盖 `data_date` 后该参数**自动跟随**；支持链式引用（A 的默认值引用 B）；引用未定义的名字或循环引用（A→B→A）直接报错并给出完整引用链，占位符绝不原样送进任务
- **必填校验**：必填且既未传入又无默认值时，执行前明确报错并指明参数名
- **拼错保护**：未声明的名字写成 `${xxx}`，或运行时透传未声明的变量，都直接报错拒绝执行，不会把占位符原样送出

**内置时间变量**（始终可用）：

| 变量 | 含义 | 示例值 |
|---|---|---|
| `${data_date}` | 业务数据日期 = 昨天（T-1，对齐「源数据次日完整」的数仓惯例） | `2026-10-15` |
| `${today}` | 当前日期 | `2026-10-16` |
| `${now}` | 当前日期时间 | `2026-10-16 08:30:00` |

- 定时运行按触发时刻计算；手动运行/补数可传 `{"data_date": "2026-10-01"}` 覆盖（补数自动覆盖）
- 补数区间内若任务本身有按天删除重写的逻辑，脚本写法示例：
  `DELETE FROM dbo.report WHERE data_date = '${data_date}';` + `INSERT ... SELECT ... WHERE data_date = '${data_date}'`
- **补数对 HTTP / Python 任务的副作用警示**：补数会**逐日重复发起真实外部请求或执行脚本**，可能产生不可逆副作用（写库、下发、扣费）。对话框会就地给出醒目警示，请确认任务幂等可重放后再补数

**前置配置**：声明数据源与 API 凭证（改后需重启）。独立部署写 `flowdeck.config.yaml`；嵌入部署（如 TotalScheduled）在宿主配置维护（sql_jobs.yaml 的 databases 段，模板与字符串连接串均可）：

```yaml
datasources:
  dws: "DRIVER={ODBC Driver 17 for SQL Server};SERVER=10.0.0.5;DATABASE=DWS;UID=report;PWD=***"
  erp: "DRIVER={ODBC Driver 17 for SQL Server};SERVER=10.0.0.6;DATABASE=BOZ_REPORT;Trusted_Connection=yes"
  main_sqlite: "sqlite:///D:/path/to/flowdeck.db"   # 特殊库逃生口：SQLAlchemy URL 原样
```

**API 凭证**（HTTP 任务专用，四种常用认证；任务定义里只存凭证**名称**，密钥绝不入库）：

```yaml
api_credentials:
  erp_api:            # HTTP Basic
    type: basic
    username: apiuser
    password: "***"
  report_gw:          # 静态 Bearer Token
    type: bearer
    token: "***"
  bi_key:             # API Key：in 指定放请求头还是查询参数
    type: api_key
    in: header        # header（默认）或 query
    key: X-API-Key
    value: "***"
  oauth_svc:          # OAuth2 客户端凭证模式（执行时换 token，带缓存）
    type: oauth2_client_credentials
    token_url: https://sso.example.com/oauth2/token
    client_id: flowdeck
    client_secret: "***"
    scope: read       # 可选
```

**安全声明**：任务配置页 = 高权限入口。凭证与连接串只在配置文件维护、绝不落库也不出现在任何接口响应里（渲染预览 / 试跑 / 凭证列表均已脱敏）；但 SQL、存储过程、HTTP、Python 都是「能配置即能执行」的能力，请务必开启平台认证并把服务部署在内网受信环境。


### 6.7 停机日历（路由 `/schedule-exceptions`）

节假日、数仓维护窗口这类「当天就别跑定时任务」的场景，用停机日历按**日期区间**集中声明，不用逐条去暂停流水线：

- **列表页**：表格列 **日期区间 / 原因 / 生效范围 / 状态 / 创建时间**，每行**编辑 / 删除**操作（删除有确认弹窗）；右上**新建停机**按钮
- **状态列**由区间与当日日期实时派生，共三种：**生效中**（今天落在区间内）/ **未开始**（区间在未来）/ **已结束**（区间已过）
- **新建 / 编辑表单**字段：
  - **停机日期区间**：日期范围选择器，**含首尾两日**；单日停机选同一天即可
  - **停机原因**：必填，**最长 100 字**（如「国庆节假期」「数据库维护」），会写入被跳过 run 的错误信息，便于追溯
  - **生效范围**：**全部任务**（区间内所有任务的定时触发都被跳过）/ **指定任务**（勾选具体流水线，至少选一个）
- **拦截语义**（与暂停机制的边界，务必分清）：
  - **只拦定时触发**：命中的 run 记为 **已跳过（SKIPPED）**，错误信息为 `downtime calendar: <停机原因>`，每次拦截都有留痕
  - **手动「立即运行」与补数不受影响**：`reason=api` 走独立通道，停机日也能手动跑（适合「停机期间手动补一次」）
  - **与暂停/禁用叠加**：executor 拦截顺序为「触发器禁用 → 流水线暂停 → 停机日历」，任一级命中即跳过，三级互不冲突
  - 停机记录持久化在数据库 `schedule_exceptions` 表，重启后依然生效；随保留期无关，长期有效直到手动删除

![停机日历：日期区间 + 生效范围（全部任务 / 指定任务）+ 实时状态](docs/images/usage-schedule-exceptions.png)

### 6.8 通知规则（路由 `/notifications`）

- 表格列：事件标签（失败/成功/超时/未按计划）、匹配流水线、**投递目标**（webhook 地址 / 邮件渠道显示 ✉ 收件人列表）、模板、**启用开关**、操作
- 右上**新建规则**按钮；编辑/删除在每行操作列，删除有确认弹窗

![通知规则：投递目标 + 启用开关 + 邮件渠道收件人展示](docs/images/usage-notifications.png)

**投递渠道**（新建/编辑表单中以卡片二选一）：

- **Webhook**（默认）：企微 / 飞书 / 钉钉等群机器人，填地址 + 选模板（通用 JSON / 企微文本 / 企微 Markdown），企微模板可配 @ 名单
- **邮件**：发送到指定邮箱，填收件人列表（逗号分隔多个）。**总开关门控**：需先在「设置 → SMTP 邮件」配置并启用，未启用时邮件卡片置灰显示「未启用」徽标、无法选择，直接调 API 创建邮件规则也会被 422 拒绝并提示先去设置页

![新建规则：渠道卡片（Webhook 高亮）](docs/images/usage-notification-modal-webhook.png)

选中「邮件」后表单切换为收件人输入（Webhook 地址与企微模板区隐藏）：

![新建规则：邮件渠道 + 收件人字段](docs/images/usage-notification-modal-email.png)

### 6.9 设置（路由 `/settings`）

共 7 个分区，除「关于」外所有修改立即生效并持久化：

- **外观模式**：两张大预览卡，点击切换**暗色控制室**（默认）/ **浅色工作日**（存浏览器）

![设置页：7 个分区的在线配置](docs/images/usage-settings.png)

SMTP 邮件分区（邮件渠道总开关 + 测试邮件）：

![设置页：SMTP 邮件分区](docs/images/usage-settings-smtp.png)

浅色主题下的仪表盘（同一份数据、同一批令牌变量，仅主题覆写）：

![浅色主题总览](docs/images/usage-dashboard-light.png)

- **界面语言**：**中文**（默认）/ **English**，切换即生效无需刷新（存浏览器）
- **时间显示**：**服务器本地**（默认，显示服务器时区标签）/ **UTC** / **跟随浏览器**；纯显示层换算，存储语义不变；选择**存数据库**（换浏览器不丢）
- **数据管理**：
  - **数据保留天数**：在线修改（存数据库，立即生效、重启保持，优先级高于 yaml/env 默认值）；设 0 关闭自动清理
  - **存储占用**：日志文件 / 运行数据 / 合计的体积与文件数、数据库运行记录总数、超过保留期待清理条数
  - **删除 N 天前数据**：手输天数执行一次清理（DB 与文件同步删，不受保留策略开关影响）
  - **清空全部数据**：初始化用——删除全部运行记录、日志与任务输出（含未过期数据），二次确认后执行，不可恢复
- **服务配置**：时区校验偏移 / CORS 允许来源 / Basic 认证在线修改（存数据库，优先级高于 yaml/env；CORS 例外需重启生效）+ 启动级只读配置展示（数据库路径 / 存储目录，仅展示不可改）
- **SMTP 邮件**：邮件通知渠道的**总开关**——启用并保存后，「通知规则」页才能创建邮件渠道规则；字段：服务器地址 / 端口（留空按加密方式取默认）/ 加密方式（SSL 465 / STARTTLS 587 / 不加密）/ 登录账号（留空用发件人地址）/ 密码（**已保存时留空 = 不修改**，永不回显）/ 发件人地址；保存后可填收件人点**发送测试邮件**实测配置（失败就地显示服务端返回的中文错误）。QQ/163 邮箱需使用授权码作为密码
- **运行时信息**：后端版本、健康状态、服务器时区、API 基址（来自 `/api/health`）
- **关于 FlowDeck**：一句话定位与技术栈

## 7. HTTP API 速查

交互式文档：http://127.0.0.1:8655/docs（Swagger UI）。所有业务端点在 `/api` 前缀下；启用 Basic Auth 后需携带凭证（`curl -u <用户名>:<密码>`）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查，返回版本与服务器时区（免认证） |
| GET | `/api/pipelines` | 流水线列表（含暂停状态/恢复时间、下次执行、最近运行） |
| GET | `/api/pipelines/{id}` | 详情：tasks、params_schema（JSON Schema） |
| POST | `/api/pipelines/{id}/run` | 手动运行，body `{"params": {...}}`，返回 `{"run_id": n}` |
| GET | `/api/pipelines/{id}/next-runs?count=5` | 每个触发器未来触发时间（count 1–100） |
| POST | `/api/pipelines/{id}/pause` | 暂停调度；body 可选 `{"resume_at": "YYYY-MM-DD HH:MM"}` 定时自动恢复，返回 `{"paused": true, "resume_at": ...}` |
| POST | `/api/pipelines/{id}/resume` | 恢复调度，返回 `{"paused": false, "resume_at": null}` |
| POST | `/api/pipelines/batch-pause` | 批量暂停，body `{"ids": [...], "resume_at": 可选}`，返回 `{"updated": n}` |
| POST | `/api/pipelines/batch-resume` | 批量恢复，body `{"ids": [...]}`，返回 `{"updated": n}` |
| POST | `/api/pipelines/{id}/triggers/{tid}/disable` | 禁用单个触发器 |
| POST | `/api/pipelines/{id}/triggers/{tid}/enable` | 启用单个触发器 |
| GET | `/api/pipelines/{id}/stats?days=90` | 按日聚合统计 + 最近 200 条 run（days 1–3650） |
| GET | `/api/runs?pipeline_id=&status=&page=1&page_size=20` | 运行列表（page_size ≤ 200） |
| GET | `/api/runs/{run_id}` | 运行详情：task_runs、input_params、error |
| GET | `/api/runs/{run_id}/logs` | 运行日志 JSONL（text/plain） |
| GET | `/api/runs/{run_id}/data/{task_id}` | 单任务输出数据（JSON） |
| POST | `/api/runs/{run_id}/kill` | 停止运行中的 run（投递取消）；run 落 FAILED（error 注明 kill），非 running 或不在执行队列返回 422 |
| POST | `/api/runs/{run_id}/rerun` | 重跑；body `{"resume": true}` 断点续跑（仅失败 run）/ 缺省整条重跑，返回新 `run_id` |
| GET / POST | `/api/ui-pipelines` | UI 任务列表 / 新建（存 DB + 热注册进调度器） |
| GET | `/api/ui-pipelines/datasources` | 数据源列表（含驱动可用性标注，不含连接串） |
| POST | `/api/ui-pipelines/datasources/{name}/test` | 测试数据源连通性（真实连接 + SELECT 1）；失败也返回 200 + `{"ok": false, "error": "中文提示"}` |
| POST | `/api/ui-pipelines/preview` | 预览时间变量渲染结果（不执行） |
| PUT / DELETE | `/api/ui-pipelines/{id}` | 修改 / 删除 UI 任务（保存即生效） |
| POST | `/api/ui-pipelines/{id}/backfill` | 补数回填，body `{"start_date": "YYYY-MM-DD", "end_date": ...}`（单次 ≤ 90 天） |
| GET | `/api/ui-pipelines/credentials` | API 凭证列表（只含名称/类型/非密文摘要，绝不下发密文） |
| POST | `/api/ui-pipelines/render` | HTTP/Python 任务渲染预览（脱敏请求或渲染后脚本 + 语法检查，不执行不发送） |
| POST | `/api/ui-pipelines/params/extract` | 从任务主体静态提取参数建议（只解析不执行；语法错返回 `syntax_ok: false` 而非 422） |
| POST | `/api/ui-pipelines/http/test` | HTTP 任务真实试跑（与定时执行同一条链路）；失败返回 200 + `ok:false`，配置非法才 422 |
| POST | `/api/ui-pipelines/python/test` | Python 脚本真实试跑（真跑一次，超时早退）；失败返回 200 + `ok:false` |
| GET | `/api/dashboard/summary` | 今日/近 7 天汇总、最近失败、未来 24h 计划 |
| GET / POST | `/api/schedule-exceptions` | 停机日历列表 / 新建，body `{start_date, end_date, reason, scope, pipeline_ids}`；区间非法或 scope 校验失败返回 422 |
| PUT / DELETE | `/api/schedule-exceptions/{id}` | 修改 / 删除停机记录（改完即时对下一次定时触发生效） |
| GET / POST | `/api/notifications` | 通知规则列表 / 新建（存 DB，即时生效） |
| PUT / DELETE | `/api/notifications/{id}` | 修改 / 删除（不存在返回 404） |
| GET | `/api/system/storage` | 存储占用（日志/数据/合计）、运行记录统计、当前保留策略 |
| POST | `/api/system/cleanup` | 删除 N 天前数据；body `{days}`（>=1 按天数 / 0 全量清空 / 缺省按保留期），返回删除统计 |
| GET / PUT | `/api/system/settings` | 读取 / 修改运行期设置（`retention_days` / `display_tz` / `expected_utc_offset` / `allowed_origins` / `auth` / `smtp`，均存 DB 立即生效；CORS 例外需重启）。smtp 字段：`{enabled, host, port, security, username, password, from_addr}`，密码不回显（空传 = 沿用已存） |
| POST | `/api/system/smtp/test` | 发送 SMTP 测试邮件，body `{"recipient": "..."}`；未启用/配置不完整 422，发送失败 502（detail 含中文错误） |
| WS | `/api/ws/logs/{run_id}` | 实时日志流（免认证） |

curl 示例（Windows PowerShell 下请用 `curl.exe`，`curl` 是别名）：

```bash
# 列出全部流水线
curl.exe http://127.0.0.1:8655/api/pipelines

# 手动运行（无参数）
curl.exe -X POST http://127.0.0.1:8655/api/pipelines/demo_etl/run ^
  -H "Content-Type: application/json" -d "{\"params\": null}"

# 手动运行（带参数，非法参数返回 422 且不产生 run）
curl.exe -X POST http://127.0.0.1:8655/api/pipelines/demo_report/run ^
  -H "Content-Type: application/json" -d "{\"params\": {\"days\": 3}}"

# 暂停 / 恢复
curl.exe -X POST http://127.0.0.1:8655/api/pipelines/demo_heartbeat/pause
curl.exe -X POST http://127.0.0.1:8655/api/pipelines/demo_heartbeat/resume

# 查看某次运行的日志（JSONL 文本）
curl.exe http://127.0.0.1:8655/api/runs/1/logs
```

WebSocket 日志流：连接 `ws://127.0.0.1:8655/api/ws/logs/{run_id}`，服务端逐行推送 JSON 日志行；客户端发任意文本作心跳保活。浏览器控制台可快速验证：

```javascript
const ws = new WebSocket("ws://127.0.0.1:8655/api/ws/logs/1");
ws.onmessage = (e) => console.log(JSON.parse(e.data));
setInterval(() => ws.send("ping"), 25000);
```

## 8. 通知配置实战

通知规则**只有一种来源**：Web UI 或 API 创建（存数据库，增删改即时生效、重启保持）。

规则字段：

| 字段 | 说明 |
|---|---|
| `name` | 规则名称 |
| `events` | 事件列表：`failed`（失败）/ `succeeded`（成功）/ `timeout`（超时）/ `missed`（漏跑） |
| `pipeline_pattern` | pipeline id 的正则（fullmatch），空字符串 = 匹配全部 |
| `webhook_url` | 接收端地址（POST JSON） |
| `template` | `json`（通用）/ `wecom_text`（企微文本）/ `wecom_markdown`（企微 Markdown），仅 webhook 渠道使用 |
| `channel` | 投递渠道：`webhook`（默认）/ `email`；**email 需先在设置页启用 SMTP**，否则规则无法创建/修改 |
| `recipients` | email 渠道收件人列表（如 `["ops@x.com", "dev@x.com"]`），webhook 渠道忽略 |
| `mentioned_list` | 可选，@ 成员名单（仅企微模板生效）：`["@all", "userid"]`，`@all` 全员；`wecom_text` 走 mentioned_list 参数、`wecom_markdown` 内联 `<@userid>` |
| `enabled` | 启用开关 |

四种事件的触发时机：

- `failed`：run 以失败结束（含任务异常）
- `timeout`：超过 `timeout_seconds` 被中断（与 failed 独立的事件，run 状态仍是 failed）
- `succeeded`：run 成功结束
- `missed`：每小时巡检（第 10 分钟）发现过去 65 分钟窗口内「预期触发数 > 实际运行数」

企业微信群机器人：在通知规则页新建规则，渠道选「Webhook」，模板选企微文本或 Markdown，地址填群机器人 webhook 地址。规则创建后即时生效、无需重启。

说明：

- 发送为 fire-and-forget：投递失败只记服务端 warning 日志，绝不影响任务执行
- 企微消息体有长度限制，模板已将错误摘要截断为最后一行异常信息（约 200 字符），无需自行截断

### 邮件渠道（SMTP）

1. **先启用 SMTP**：设置页「SMTP 邮件」分区填写服务器地址 / 端口 / 加密方式 / 密码（或授权码）/ 发件人地址，保存后用「发送测试邮件」实测
2. **再建邮件规则**：通知规则页新建规则，渠道选「邮件」，填收件人列表（逗号分隔多个）；未启用 SMTP 时该渠道不可选、API 创建返回 422


邮件格式：主题为 `[FlowDeck] <事件中文>：<pipeline 名> #<run 号>`，正文纯文本逐行列出事件 / Pipeline / Run / 状态 / 开始时间 / 耗时 / 错误摘要（与 webhook 相同的事件上下文）。发送失败只记 warning，不影响任务与其它规则投递。

## 9. 暂停与禁用的正确理解

三级开关 + 一条铁律：

| 操作 | 范围 | 生效方式 |
|---|---|---|
| 流水线**暂停**（列表页/详情页按钮，或 pause API） | 该流水线全部触发器 | 定时触发的 run 记为 **SKIPPED**（错误信息注明 "pipeline paused by UI"）；若设置了自动恢复时间，到点后**下一次定时触发不再拦截、照常执行**（无需手动恢复） |
| 触发器**禁用**（详情页触发器行按钮） | 单个触发器 | 定时触发的 run 记为 **SKIPPED**（"trigger disabled by UI"） |
| **停机日历**（停机日历页，或 schedule-exceptions API） | 日期区间内的全部任务或指定任务 | 区间内定时触发的 run 记为 **SKIPPED**（"downtime calendar: <原因>"）；手动运行与补数不受影响 |
| 代码级 `Trigger(paused=True)` | 单个触发器 | 完全不进调度器，连 SKIPPED 记录也没有 |

三级拦截的执行顺序（只针对 `reason="scheduled"`，任一级命中即跳过）：**触发器禁用 → 流水线暂停 → 停机日历**。

必须理解的三点：

1. **SKIPPED 是留痕设计**：job 照常触发、照常写运行记录，只是不执行任务——每次被拦截的调度都有迹可查，统计不缺数
2. **手动触发不受任何暂停影响**：UI「立即运行」/ POST run API / 补数走独立通道（reason=api），暂停或停机日也能跑——这是给「暂停定时、手动验证/补数」场景用的
3. **重启保持**：暂停/禁用状态（含自动恢复时间 resume_at）持久化在 SQLite 的 `job_overrides` 表，停机日历持久化在 `schedule_exceptions` 表，服务重启后都自动恢复

与业务层 `pause_until` 的配合（TotalScheduled 试点即此模式）：框架层负责「暂停期间不漏执行、留痕可审计」；业务任务内部可再检查自己的暂停窗口（如数据库里的 pause_until 字段）决定是否真正干活，双层互不冲突。

## 10. 数据与存储

默认目录布局（相对服务启动目录）：

```text
data/
└── flowdeck.db          # SQLite：pipeline_runs / task_runs / job_overrides / notification_rules / ui_pipelines / schedule_exceptions / app_settings
.flowdeck/
├── logs/
│   └── run_42.jsonl     # 每次运行一个 JSON 行日志文件（UTF-8）
└── data/
    └── run_42/
        └── my_task.json # 每个任务的输出数据（JSON 落盘）
```

- 数据库位置由 `database_url` 控制，产物目录由 `storage_dir` 控制，二者均可通过环境变量重定向（验证脚本即用此机制隔离测试数据）
- 日志行结构：`{"level", "message", "loggerName", "timestamp", "pipeline", "task", "run_id"}`，时间戳为本地时区带偏移后缀（如 `2026-10-15T08:00:00.123+08:00`）
- **自动清理**：每日 01:00 系统任务删除超过 `retention_days` 的 runs（连日志与输出文件一起删）；`retention_days: 0` 关闭清理；**设置页可在线修改该值**（存 DB `app_settings` 表，立即生效、重启保持，优先级高于 yaml/env 默认值）
- **立即清理**：设置页或 `POST /api/system/cleanup` 随时可执行一次清理；除按保留期删除外，还会**清扫孤儿文件**——数据库已无对应 run 记录但磁盘上残留的日志/数据文件（如手工删库后的残留），保证磁盘不会只进不出

## 11. 生产部署运维

```bash
# 生产启动示例（FlowDeck venv 激活后）
uvicorn flowdeck:get_app --factory --host 127.0.0.1 --port 8655
# 等价简化：flowdeck --host 127.0.0.1 --port 8655（纯控制台，无业务流水线时用）
# 有业务流水线时：python 你的入口.py（入口内含 uvicorn.run，参考第 4 节）
```

- 对外暴露建议：绑 127.0.0.1 + Nginx/Caddy 反向代理 + HTTPS；或直接绑内网地址并开启 Basic Auth
- **Windows 服务化**：用 NSSM 把上面的 uvicorn 命令注册为服务（开机自启、崩溃拉起）；轻量替代是任务计划程序「登录时启动」一个启动脚本
- **升级流程**：`git pull` → `uv pip install -e .`（依赖有变时）→ 重启服务。数据库无迁移框架，模型变更以 `create_all` 幂等建表，只加列不改列
- **数据备份点**：`data/`（SQLite 库）、`.flowdeck/`（日志与输出）、`flowdeck.config.yaml`（数据源/凭证等启动配置，若存在）。冷备直接拷文件即可（SQLite 单文件；建议停服或低峰期拷贝）
- 健康监控：`GET /api/health` 返回 `{"status": "ok", "version": "..."}`，可接入外部拨测

## 12. TotalScheduled 试点接入

试点入口：`d:\py\TotalScheduled\app_flowdeck_pilot.py`（生产 plombery 服务不动，业务代码零改动）。

```bash
# 在 d:\py\TotalScheduled 目录下
.venv\Scripts\python.exe app_flowdeck_pilot.py
# 然后访问 http://127.0.0.1:8656
```

原理与安全设计：

- **sys.modules 别名 shim**：把 `plombery` 等 5 个模块名指向 flowdeck 对应模块，`import app` 的注册逻辑原样复用（12 个 dict pipeline + 3 个 sql_jobs）
- **数据完全隔离**：试点库 `data/flowdeck_pilot.db` + 产物目录 `.flowdeck_pilot/`，不触碰 plombery 既有数据
- **安全闸**：启动前把所有带定时触发器的 pipeline 写入试点库 `job_overrides` 暂停——试点窗口内不会真实执行任何业务任务（尤其 SQL 任务连生产库）；手动触发（reason=api）不受暂停影响，可安全点按验证

试点清理：停服后删除 `data/flowdeck_pilot.db` 与 `.flowdeck_pilot/` 目录即可，不留任何残留。

生产切换建议步骤：

1. 试点期用 8656 端口充分验证：流水线注册完整性、手动运行、日志、参数表单、通知送达
2. 选低峰窗口，停 plombery 服务
3. 决定数据策略：直接启用新库（历史 runs 不迁移），或先跑一段双写观察
4. 将启动命令切到 `uvicorn flowdeck:get_app --factory ...`（或把 shim 思路转为正式依赖：业务代码 `import plombery` 处逐步改为 `import flowdeck`）
5. 观察一至两个完整调度周期（含 missed 巡检与通知），确认后下线旧服务

## 13. 故障排查 FAQ

**端口占用起不来**
`[Errno 10048] address already in use` 类报错：8655 已被占用。`netstat -ano | findstr 8655` 找到 PID，确认可杀则 `taskkill /PID <pid> /F`；或换端口启动。

**UI 刷新 404**
FlowDeck 自带 SPA fallback，正常不会出现。若你把 `static/` 拿到自建静态服务器托管，需配置「未命中文件回退 index.html」；`/api/...` 路径 404 属预期（API 前缀不参与 SPA 回退）。

**通知没收到排查链路**
按序检查：① 规则 `enabled` 是否开启、`events` 是否包含目标事件；② `pipeline_pattern` 是否 fullmatch 到 pipeline id（正则写错会整条跳过并记服务端日志）；③ 直接 curl 该 webhook_url POST 模板 payload，确认接收端可达；④ 看服务端日志有无 `Failed to send notification` / `Notification webhook ... returned HTTP ...` warning；⑤ 规则保存后即时生效，无需重启。

**日志时区**
FlowDeck 全链路本地时区：日志时间戳带 `+08:00` 偏移后缀，数据库存 naive 本地时间。导出数据做跨时区处理时请自行换算，不要按 UTC 解读。前端「设置 → 时间显示」可把界面展示切换为 UTC 或跟随浏览器（纯显示层，不改存储）。

**WebSocket 日志握手 404**
运行详情实时日志连不上、uvicorn 日志出现 `No supported WebSocket library detected`：venv 缺 WebSocket 协议库，uvicorn 把握手当普通 HTTP 处理（落到 SPA 回退返回 404）。执行 `uv pip install "websockets>=12.0"`；0.2.0 起 pyproject 已显式声明该依赖，干净环境安装 whl 不会遇到。

**停机日历好像没生效**
按序检查：① 该 run 的**触发来源**是否为「定时」——手动「立即运行」与补数（reason=api）按设计**不**被停机拦截；② 停机记录的状态列是否为**生效中**（未开始的区间不会拦截）；③ `scope=selected` 时是否勾上了这条流水线；④ 命中时的 run 状态应为**已跳过**且错误信息带 `downtime calendar: <原因>`（到运行详情页确认）；⑤ 是否是被更靠前的拦截级（触发器禁用 / 流水线暂停）先行跳过，此时错误信息不是停机原因。

**run 卡在 running**
0.2.x 起启动时崩溃恢复已自动处理：进程被强杀/断电遗留的 RUNNING/PENDING 记录，在**下次启动时**统一标记为 FAILED（错误注明「进程中断…可重跑/断点续跑」），随后可走常规重跑入口。若仍看到长期 running 的记录，确认服务重启过一次；确认无遗留价值也可等 retention 清理。

**同一流水线上一次还没跑完，下一次触发没了**
这是并发策略（默认 `跳过本次`）在生效：上次运行中时，本次触发被放弃并记为 SKIPPED（错误信息注明 `concurrency=skip: run #N ...`），防止重叠执行重复写库/重复调用。想改成「终止旧的再跑新的」选 `取消旧运行`，想恢复完全并行选 `允许并行`（任务编辑表单或代码 `Pipeline(concurrency=...)`）。

**运行中的任务想中途停**
运行详情页「停止」按钮或 `POST /api/runs/{id}/kill`：run 落 FAILED（错误注明 kill），之后可重跑/断点续跑。取消在任务最近的 await 点生效，纯同步阻塞型任务（如无 await 的普通函数）会执行完才终止。

**邮件通知没收到排查链路**
按序检查：① 设置页「SMTP 邮件」是否**已启用**且字段齐全（未启用时邮件规则根本无法创建，已建的也会被拒改）；② 设置页「发送测试邮件」能否送达（不能则按返回的中文错误修配置——QQ/163 用授权码不是登录密码、端口与加密方式要匹配：SSL 配 465、STARTTLS 配 587）；③ 规则 `channel` 是否为 email 且收件人拼写正确（规则列表投递目标列显示 ✉ 收件人）；④ 服务端日志有无 `Failed to send notification email` warning（发送为 fire-and-forget，失败不影响任务）。

**依赖安装网络问题**
项目 pyproject 已配置清华 PyPI 镜像（uv 默认走该源）。pip 用户手动加 `-i https://pypi.tuna.tsinghua.edu.cn/simple`（镜像地址以 pyproject.toml 的 `[[tool.uv.index]]` 为准）。
