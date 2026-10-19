# FlowDeck 开发文档

> 面向框架维护者（单人开发）。使用与运维见 [USAGE.md](USAGE.md)。本文所有路径相对 `d:\py\FlowDeck`。

## 1. 架构总览

模块分层与一次定时调度的数据流：

```text
用户代码（@task / register_pipeline）
        │ 顶层 import 时注册
        ▼
pipeline/          用户 API 层：Task/Pipeline/Trigger 模型 + 三个 ContextVar
        │ orchestrator.register_pipeline() → scheduler.add_job()
        ▼
orchestrator/      AsyncIOScheduler 封装 + executor.run()（唯一执行入口）
        │  job 触发 → run()：查 job_overrides → 状态机流转 → 逐任务执行
        ├──▶ database/   repository（纯函数仓储）写 pipeline_runs / task_runs / job_overrides
        ├──▶ logger/     get_logger() 写 JSONL 文件 + broadcast_handler 推 WebSocket
        ├──▶ storage/    任务输出 JSON 落盘（.flowdeck/data/run_{id}/{task_id}.json）
        └──▶ notifications/  run 终态/漏跑 → 规则匹配 → 模板渲染 → httpx 异步投递
                │
                ▼
api/               FastAPI：/api 路由（routers/）+ WS 日志流 + SPA fallback
                   前端构建产物 static/ 由 api/__init__.py 的 _STATIC_DIR 直接服务
```

关键单例：`orchestrator`（调度）、`notification_manager`（通知）、`settings`（配置）、`broadcaster`（WS 广播）。

两条典型链路：

- **定时触发**：APScheduler job（id=`{pipeline_id}__{trigger_id}`）→ `run(reason="scheduled")` → 暂停拦截检查 → 状态机
- **手动触发**：`POST /api/pipelines/{id}/run` → `run_pipeline_now()`（先建 PENDING run，再 `submit_job` + DateTrigger 投递）→ 同一个 `run(reason="api")`，跳过拦截检查

前端（Vue3）只通过 `/api` 与 WS 与后端交互，全部状态以 DB 与文件产物为准，无内存态——重启即恢复。

## 2. 设计决策记录（ADR）

**ADR-1 暂停语义：executor 级拦截，而非 APScheduler pause\_job**

- 决策：不用 `scheduler.pause_job()`。job 照常触发进入 `executor.run()`，仅当 `reason == "scheduled"` 时查询 `job_overrides`，命中则将 run 置为 SKIPPED 并写日志后返回。
- 理由：pause\_job 会让 run 记录凭空消失，统计缺数、无法审计「暂停期间拦了多少次」。拦截方案每次触发都有留痕。
- 取舍：多付出一次 DB 查询；换来手动触发（reason=api）天然不受暂停影响的语义——下游业务（TotalScheduled 的 pause\_until 守卫）依赖这一点。
- 状态持久化在 SQLite `job_overrides` 表（行存在 = 暂停/禁用；pipeline 级用空 `trigger_id`），重启自动恢复。

**ADR-2 时间统一 naive 本地时间**

- 决策：DB、日志、比较逻辑统一 `datetime.now()`（naive 本地时间）；日志时间戳本地时区 + 偏移后缀（如 `+08:00`）。
- 理由：根修 plombery 的 UTC 缺陷（其日志时间戳存 UTC `Z` 后缀，与本地展示相差 8 小时）。单机自托管工具，本地时间让 DB、日志、UI 三处一致，无换算噪音。
- 例外：迭代 APScheduler trigger 的 `get_next_fire_time` 时必须用 aware datetime（`datetime.now().astimezone()`），见 `orchestrator.get_next_run_times` 与 `engine._count_expected_fires`。

**ADR-3 手动触发走 run\_pipeline\_now（submit\_job + DateTrigger）**

- 决策：手动运行不改 job，而是 `executor.submit_job` 投递一个 DateTrigger 立即执行的 job，`reason="api"`。
- 理由：沿用 plombery 的投递方式——在 async 上下文与 sync 线程（FastAPI 线程池端点）里都能投递，且统一 job 执行/异常日志路径。与 `reason="scheduled"` 区分，是暂停语义（ADR-1）与业务层守卫的前提。

**ADR-4 幂等注册**

- 决策：同 id 再 `register_pipeline` 静默跳过（print 提示后返回）。
- 理由：模块被重复 import / uvicorn 多 worker 预加载时不会产生重复 job。

**ADR-5 系统级 job**

- 决策：`orchestrator.start()` 注册两个内部 job：`__flowdeck_retention`（每日 01:00 清理超期 runs 与文件产物）与 `__flowdeck_missed_patrol`（每小时第 10 分钟，回看 65 分钟窗口对比预期触发数 vs 实际 run 数，缺口即发 missed 通知）。
- 理由：窗口 65 分钟 > 1 小时，容忍巡检 job 自身几分钟延迟。dashboard 统计与巡检均排除 `__flowdeck_` 前缀。

**ADR-6 通知：四类事件、三类模板、yaml 只读**

- 决策：事件 `failed/succeeded/timeout/missed`；模板 `json/wecom_text/wecom_markdown`；yaml 规则（source="yaml"）经 API 改删一律 400，UI 规则存 DB 可 CRUD，两来源合并匹配。
- 理由：yaml 是代码侧声明（进版本库），DB 是运行时操作，权责分开避免「配置文件与库不一致」的漂移。

**ADR-7 前端产物嵌入包根 static**

- 决策：vite `build.outDir` 直指 `../src/flowdeck/static`（即 `api/__init__.py` 的 `_STATIC_DIR`），产物随 Python 包分发。
- 理由：无 Node 环境也能开箱即用（plombery 同款策略）。SPA fallback 先于静态 mount 注册，history 路由刷新不 404。

**ADR-8 TotalScheduled 试点：sys.modules 别名 shim**

- 决策：试点入口把 `plombery` → `flowdeck` 等 5 个模块名做 `sys.modules` 别名，业务代码零改动。
- 理由：切换调度框架的最大成本是业务代码迁移；shim 让试点零侵入，验证通过后再决定是否正式改 import。

**ADR-9 万能数据连接：三层执行路径 + 预置模板 + 字符串逃生口**

- 决策：数据源按连接串形态自动路由三条执行路径——pyodbc（ODBC 串与 mssql 系 URL）、PEP 249 直连（mysql / postgresql 的 5 个精确 drivername：pymysql、psycopg 3、psycopg2）、SQLAlchemy 通用方言（其余一切 URL，支持面 = 用户 pip 安装的方言包，Airflow/Superset 同思路）。配置层预置 mssql / mysql / postgres 三个模板（`DatasourceSpec`，未知字段直接报错防拼错），特殊库走字符串逃生口（ODBC 串 / SQLAlchemy URL，启动期仅校验结构，scheme 不做白名单）。包本体不预装任何数据库驱动（pyproject extras 按需），缺失时运行时中文转译提示；datasources 端点对每个源做驱动可用性探测供 UI 标注。
- 理由：DolphinScheduler 的「万能」= JDBC + SPI 插件 + 每库 Processor；Python 生态的等价物 = SQLAlchemy 方言机制（entry points 即 SPI）+ PEP 249，再包一层插件框架是过度设计。drivername 精确路由绝不静默偷换用户声明的驱动（如 psycopg2 URL 报 psycopg2-binary 提示而非误导到 extras）。
- 连通性测试：`test_connection` 与任务执行共用同一套连接函数与错误转译链（`_mssql_connect` / `_pep249_connect` / `_get_engine`），建立真实连接并执行 SELECT 1——测得过 = 任务执行时连得上（DolphinScheduler 保存前测试同思路）。SQLAlchemy 路径用 `select(1)` 由方言编译（Oracle 自动加 FROM DUAL），无裸 SQL 方言兼容问题。

**ADR-10 数据源单点维护：嵌入部署免建 flowdeck.config.yaml**

- 决策：嵌入已有项目的部署（TotalScheduled）不建 `flowdeck.config.yaml`，数据源统一维护在宿主配置（`config/sql_jobs.yaml` 的 `databases` 段，值支持模板 dict 与字符串连接串两种形态），启动期经 `inject_datasources()` 合并进 `settings.datasources`（重名以宿主为准）；`flowdeck.config.yaml` 作为框架能力保留给独立部署，文件不存在时静默默认值。
- 理由：同份数据源凭证在两个 yaml 各维护一份必然漂移；宿主既有配置（sql_jobs.yaml）本就是旧调度任务的执行依据，是天然的单点。框架的 yaml settings source 本就「文件不存在即静默」，删文件零成本；系统设置类（保留天数/认证等）走设置页存数据库，与数据源无关。

## 3. 目录结构

```text
src/flowdeck/
├── __init__.py        # 顶层导出：task/register_pipeline/Trigger/get_logger/get_app（plombery 兼容面）
├── _version.py        # 版本号（当前 0.2.0，与 pyproject.toml 一致）
├── config.py          # pydantic-settings：yaml + FLOWDECK_* env，优先级 init > env > yaml > 默认
├── schemas.py         # PipelineRunStatus 枚举（pending/running/succeeded/failed/skipped）
├── storage.py         # 运行产物文件存储：logs/run_{id}.jsonl、data/run_{id}/{task_id}.json，含路径穿越防护
├── auth/basic.py      # 可选 Basic Auth（settings.auth 为 None 时返回 no-op 依赖）
├── pipeline/          # 用户 API 层
│   ├── task.py        # @task 装饰器：sync 函数经 asyncio.to_thread 执行（contextvars 传播），支持 retries/retry_delay
│   ├── pipeline.py    # Pipeline 模型（含 timeout_seconds 扩展字段）
│   ├── trigger.py     # Trigger 模型（schedule 为任意 APScheduler trigger）
│   ├── context.py     # pipeline/task/run 三个 ContextVar
│   ├── schedule.py    # UI 任务的调度配置（cron 列表 / interval / date）→ APScheduler trigger
│   └── _utils.py      # prettify_name / get_job_id（"{pipeline_id}__{trigger_id}"）
├── tasks/             # UI 任务（界面定义、存 DB、热注册）执行层
│   ├── timevars.py    # ${data_date}/${today}/${now} 时间变量（未知变量拒绝执行）
│   ├── sql_executor.py # 三条执行路径 + 驱动探测 + test_connection（ADR-9 / 5.7 节）
│   └── ui_registry.py # DB 任务定义 → build_ui_pipeline → 热注册/注销进调度器
├── orchestrator/
│   ├── __init__.py    # _Orchestrator：注册、run_pipeline_now、暂停/禁用 override、系统 job、生命周期
│   └── executor.py    # run()：唯一执行入口，状态机 + 超时 + 通知
├── api/
│   ├── __init__.py    # FastAPI app：路由挂载（统一 auth 依赖）、WS 端点、SPA fallback
│   └── routers/       # pipelines / runs / dashboard / notifications / health / ui_pipelines / schedule_exceptions / system
├── database/
│   ├── models.py      # ORM：pipeline_runs / task_runs / job_overrides / notification_rules / ui_pipelines / app_settings / schedule_exceptions
│   ├── repository.py  # 纯函数仓储（每函数自开自关 Session）
│   └── base.py        # engine / SessionLocal / Base
├── logger/
│   ├── formatter.py   # JsonFormatter：本地时区 + 偏移后缀
│   ├── web_socket_handler.py  # Broadcaster + broadcast_handler（线程安全全局广播）
│   └── __init__.py    # get_logger()（按 run+task 唯一命名）+ close_run_loggers()
├── notifications/
│   ├── rules.py       # NotificationRuleSchema（事件/模板的 Literal 校验在这）
│   ├── engine.py      # RuleManager（规则合并/匹配/异步投递）+ run_missed_patrol
│   └── templates.py   # render_payload：三种模板渲染
└── static/            # 前端构建产物（npm run build 输出，随包分发）
```

## 4. 开发环境搭建

后端：

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1
uv pip install -e .        # editable 安装，改 src/ 立即生效，无需重装
```

验证安装：`.venv\Scripts\python.exe -c "import flowdeck; print(flowdeck.__version__)"` 应输出 `0.2.0` 且 `__file__` 指向 `src\flowdeck\__init__.py`（editable 生效标志）。

前端（Node 环境，仅开发时需要）：

```bash
cd frontend
npm install
npm run dev                # http://localhost:5173，/api 代理到 127.0.0.1:8655（含 WebSocket）
```

dev 模式下另起后端（`python example/demo_app.py` 或你自己的入口），前端页面走 vite 代理直连后端。改后端代码不需 rebuild 前端；改前端代码必须 `npm run build` 才会更新包内 static 产物（见第 7 节）。

## 5. 后端开发指南

### 5.1 新增 pipeline

参考 `example/demo_app.py`——它是活文档，覆盖 async/sync 任务、三种触发器、params、任务链、超时。要点：

- 任务函数内 `get_logger()` 取 logger（依赖 ContextVar，须在任务函数内调用）
- 下游任务声明位置参数即接收上游返回值；`params: Model` 参数名固定（`check_task_signature` 判定）
- `timeout_seconds` 约束整个任务循环（`asyncio.wait_for`），不是单任务

带参数流水线的最小写法（手动运行可在 UI/API 传参，定时运行用默认值）：

```python
from pydantic import BaseModel, Field

class ReportParams(BaseModel):
    days: int = Field(7, ge=1, le=90, description="统计最近多少天")

@task
def make_report(params: ReportParams):
    logger = get_logger()
    logger.info("days=%s", params.days)
    return {"days": params.days}

register_pipeline(id="report", tasks=[make_report], params=ReportParams)
```

### 5.2 executor.run() 生命周期与状态机

`orchestrator/executor.py` 的 `run()` 是调度触发与手动触发共用的唯一入口：

```text
PENDING（创建 run：scheduled 在 run() 内创建；api 由 run_pipeline_now 先建再投递）
  │ reason=="scheduled" → 查 job_overrides（先 trigger 禁用后 pipeline 暂停）
  ├── 命中 → SKIPPED（error 注明原因，写 warning 日志，结束）
  ▼
RUNNING
  ├── params 解析失败        → FAILED（事件 failed）
  ├── asyncio.wait_for 超时  → FAILED（事件 timeout，独立于 failed）
  ├── 任务链抛错(_TaskFailure)→ FAILED（事件 failed，完整 traceback 落 error）
  └── 全部成功               → SUCCEEDED（事件 succeeded）
finally：close_run_loggers(run_id) + 重置 ContextVar
```

新增状态相关逻辑时注意：`_finish_run` 里 DB 写失败不会中断通知发送（run or pipeline\_run 兜底）；超时取消时当前 task 标 FAILED（error="task cancelled: pipeline timed out"）再向上抛。

job 注册参数（`orchestrator.register_pipeline`，勿随意改动）：`coalesce=True`（错过的多次触发合并为一次）、`misfire_grace_time=60`（迟到 1 分钟内仍执行）、`max_instances=10_000`（同 job 并发不设限，靠 SQLite 行级隔离各 run）。

### 5.3 job\_overrides 机制

暂停/禁用**只写 repository，不碰调度器**：`pause_pipeline` = `set_override(pipeline_id, "")`；`disable_trigger` = `set_override(pipeline_id, trigger_id)`。行存在即生效，无行即活跃。读取方：executor 拦截、pipelines 序列化（next\_run\_time 置 null）、dashboard upcoming、missed 巡检。改语义必须四处同步。

0.2.0 起 `job_overrides` 增加 `resume_at` 列（可空，naive 本地时间，仅 pipeline 级暂停使用）：`set_override(pipeline_id, "", resume_at=...)` 写入自动恢复时间，重复暂停幂等刷新。executor 定时拦截时判定：未到期 → SKIPPED（error 注明 "until ..."）；已到期 → `clear_override` 并**照常执行本次**（自动恢复不依赖额外定时器，挂在拦截点）。旧行缺列由 `init_db` 的 `_migrate_schema`（inspector 检查 + ALTER TABLE ADD COLUMN）自动补齐。

### 5.4 新增 API 端点

位置与惯例：在 `api/routers/` 对应文件加路由（`APIRouter(prefix=..., tags=[...])`），新文件需在 `api/__init__.py` `include_router` 并注入 `dependencies=[Depends(auth_dep)]`——除 health 与 WS 外所有业务端点必须挂认证。序列化函数以 `_` 前缀私有；404 统一 `HTTPException(status_code=404, detail=...)`。参数校验失败用 422。

### 5.5 通知引擎扩展点

- **新增事件类型**：改 `notifications/rules.py` 的 `Literal` + `engine.py` 相应 emit 调用（枚举同时被前端 types 依赖，需同步 `frontend/src/api/types.ts`）
- **新增模板**：`templates.py` 的 `render_payload` 加分支 + rules.py 的 template `Literal`
- 投递全部 fire-and-forget（`_spawn` 保持强引用防 GC），任何失败只记 warning；新增发送逻辑不得阻塞或抛出
- **注意防环**：engine 被 executor/orchestrator 引用，反向 import config/database/orchestrator 必须延迟到函数内（见 engine.py 模块头注释）

### 5.6 时间语义约定（写新代码必须遵守）

- 业务/存储/比较：统一 naive 本地时间 `datetime.now()`
- APScheduler trigger 迭代：aware（`datetime.now().astimezone()`）
- 日志：JsonFormatter 自动带本地偏移后缀，不要手工拼 UTC

```python
# 对：入库/比较/展示
run.start_time = datetime.now()

# 对：迭代 trigger 的下一次触发时间（APScheduler 返回 aware）
search_from = datetime.now().astimezone()
fire_time = job.trigger.get_next_fire_time(None, search_from)

# 错：aware 与 naive 直接比较会抛 TypeError；UTC 时间入库会造成时区漂移
```

### 5.7 数据源与 SQL 执行器（tasks/sql_executor.py）

三层执行路径由 `datasource_kind`（连接串形态）自动分派，设计依据见 ADR-9。维护约定：

- **连接建立必须走三个共用函数**：`_mssql_connect` / `_pep249_connect` / `_get_engine`——执行路径（`execute_sql_task`）与连通性测试（`test_connection`）共用同一转译链（pyodbc 未装 / 系统 ODBC 驱动缺失 / 方言未装 / 方言依赖不完整 → 可操作中文提示）。新增连接逻辑不得绕开它们另开路径，否则测试连接与真实执行的行为会分叉。
- **drivername 精确路由**：`PEP249_DRIVERS` 只认 5 个精确 drivername，其余 mysql+X / postgresql+X 变体 fallthrough 到 SQLAlchemy 通用路径按声明执行——绝不静默偷换驱动；psycopg2 不入 extras（存量生态），提示 psycopg2-binary。
- **engine 缓存**（仅通用路径）：`_engine_cache` 按连接串全局缓存，`pool_pre_ping` 借出前探活（数据库重启后死连接自动重建），atexit 统一 dispose。datasources 为启动期加载（改配置需重启），缓存不存在失效问题。
- **连接超时**：mssql（pyodbc `timeout=30`）与 PEP 249 路径（`connect_timeout=30`，URL query 可覆盖）内置；SQLAlchemy 通用路径方言各异无法统一内置，建议 URL query 写 `connect_timeout`，整体兜底是任务 `timeout_seconds`。
- **连通性测试端点**（`POST /api/ui-pipelines/datasources/{name}/test`）：测试失败返回 200 + `ok:false` + `error`（前端就地展示），区别于数据源未定义的 404；SQLAlchemy 路径用 `select(1)` 由方言编译，无裸 SQL 兼容问题。
- **驱动探测**（datasources 端点标注「驱动未安装」）：mssql 按 pyodbc 包 + 本机 ODBC 驱动对照（`pyodbc.drivers()`），mysql/pg 按 `find_spec`，通用路径按 `create_engine` 探测（`NoSuchModuleError` 即未装）；install_hint 以 `PEP249_DRIVERS` / `MSSQL_INSTALL_HINT` 为单一事实源，同时下发前端。

## 6. 前端开发指南

技术栈：Vue 3.5 + TS + Vite 8 + Pinia + Vue Router + ECharts；ESLint 9 flat config（`eslint.config.mjs`）。无 Prettier、无 pnpm、无 Tailwind（已评估否决：单人项目无格式协作需求，全量格式化 = 无意义 diff，设计系统已落地 tokens.css）。

### 6.1 设计令牌与双主题

`src/styles/tokens.css` 是唯一颜色/圆角/间距来源（「工业调度指挥中心 × 精密仪表」：深墨蓝黑 + 能量琥珀 `--accent` + 电光青 `--info`；状态色 success/danger/warning/skipped/pending）。暗色为默认定义在 `:root`，浅色整体在 `[data-theme="light"]` 覆写同一批变量。主题切换：`stores/theme.ts` 写 `<html data-theme>` + localStorage（key `flowdeck-theme`），`main.ts` 挂载前 `init()` 防闪白。**新页面禁止硬编码颜色，一律用** **`var(--*)`** **令牌。**

### 6.2 基础组件清单

| 组件                                                                                         | 用途                                                                |
| ------------------------------------------------------------------------------------------ | ----------------------------------------------------------------- |
| `Btn` / `Card` / `Modal` / `Toast`                                                         | 按钮（primary/ghost/danger 等变体）/ 卡片容器 / 弹窗 / 轻提示（`useToast()`）       |
| `StatusBadge` / `StatCard` / `Spinner` / `Empty` / `PageHeader`                            | 状态徽标 / 统计卡 / 加载 / 空态 / 页头                                         |
| `pipeline/ParamsForm`                                                                      | 由 params\_schema（JSON Schema）自动渲染的参数表单 + 校验                       |
| `pipeline/RunHistoryTable` / `TaskRunList` / `TriggerList` / `LogsTerminal` / `PrettyJson` | 运行历史（分页+筛选+30s 自刷新）/ 任务进度 / 触发器（未来计划+禁用）/ 日志终端（全量+WS 追加）/ JSON 美化 |
| `stats/DurationTrendChart` / `StatusDonut` / `CalendarHeatmap` / `DayRunsList`             | 统计页四件套（ECharts 折线/环形 + 纯 CSS 热力图）                                 |

### 6.3 views 结构

路由见 `router/index.ts`，App.vue 提供侧边栏导航（总览/流水线/通知规则/设置）+ 顶栏（面包屑 + 主题切换）：

| View               | 路由                     | 职责                                     |
| ------------------ | ---------------------- | -------------------------------------- |
| DashboardView      | `/`                    | 4 张统计卡、失败榜、未来 24h 时间线；30s 自刷新（页面不可见暂停） |
| PipelinesView      | `/pipelines`           | 列表：搜索 + 状态 chips、批量勾选（批量暂停带恢复时间/批量恢复）、暂停对话框（一直/定时恢复）、立即运行（有参数跳详情） |
| PipelineDetailView | `/pipelines/:id`       | 头部操作组（运行/暂停/统计）、任务列表、触发器区、运行历史表        |
| StatsView          | `/pipelines/:id/stats` | 30/90/365 天周期切换、趋势折线、状态环形、日历热力图        |
| RunDetailView      | `/runs/:runId`         | 状态/耗时/参数、错误块、任务输出展开、日志终端（全量+WS）、重新运行   |
| NotificationsView  | `/notifications`       | 规则表格、启用开关、yaml 只读徽标、新建/编辑/删除弹窗         |
| SettingsView       | `/settings`            | 外观/语言/时间显示/数据管理（保留天数在线改+存储统计+立即清理）/运行时信息/配置说明/关于 |

### 6.4 api client 只读约定

`src/api/client.ts` 是后端契约的镜像：全部端点封装 + WS 日志流 + 401 触发浏览器原生 Basic 认证弹窗的逻辑。**改后端端点/字段时同步此文件与** **`types.ts`，不要在 view 里绕过 client 直接 fetch。**

### 6.5 构建产物去哪了

`npm run build`（= `vue-tsc -b && vite build`）输出到 `../src/flowdeck/static`，`emptyOutDir: true` 每次清空重建。产物随 Python 包分发（ADR-7），**构建后必须提交入库**（见第 9 节）。

### 6.6 i18n 与时间显示

- 词表在 `src/i18n/zh-CN.ts`（默认中文）与 `en.ts`，**两份必须同构**（键名、顺序完全一致，发 PR 前肉眼对齐）
- 组件内 `const { t } = useI18n()`；非组件上下文（如 format.ts）直接 `import i18n` 用 `i18n.global.t`
- 切语言：`setLocale()`（i18n/index.ts），localStorage `flowdeck-locale` 持久化，默认 zh-CN；带 HTML 片段的插值文案用 `<i18n-t>` 组件（scope="global"）
- **用户可见文案禁止硬编码**：模板文本、toast、placeholder/title/aria-label 一律走 `t()`；代码注释里的中文保留
- 展示时区是**纯显示层**：`composables/format.ts` 按 localStorage `flowdeck-tz`（server/utc/browser）取显示分量，服务器 UTC 偏移由 App.vue 从 `/api/health.server_timezone` 注入（`setServerUtcOffset`）；DB 保持 naive 本地时间语义不变
- ECharts 图表只 watch 数据/主题，语言切换后图表文案需刷新页面才更新（已知取舍）

## 7. 质量工作流

前端（`frontend/` 目录下）：

```bash
npm run lint     # ESLint 9，0 警告基线：只修真问题，不开风格规则
npm run build    # vue-tsc 类型检查 + 构建，产物输出 ../src/flowdeck/static
```

- lint 原则：**只修真问题（bug/类型/未用变量等），不开风格类规则**；保持 0 error 0 warning 基线
- `npm run build` 同时是类型检查关卡（vue-tsc），改完前端必须跑

后端验证脚本（`scripts/`，均使用临时目录隔离数据库与存储，不污染项目根）：

| 脚本                  | 覆盖面                                                                                                                                                                      | 运行                                                                                                                             |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------ |
| `verify_backend.py` | 调度核心 + 通知引擎 + 顶层导出（66 项断言）：注册幂等、定时触发、SKIPPED 语义、参数校验、超时、任务重试、断点续跑、UI 任务注册/补数、webhook 捕获、reason 区分、missed 巡检冒烟、resume_at 到期自动恢复                                             | `d:\py\FlowDeck\.venv\Scripts\python.exe scripts\verify_backend.py`                                                            |
| `verify_api.py`     | API 契约（232 项断言）：TestClient 全端点、WS 实时日志、pause→SKIPPED、pause resume_at 定时恢复、批量暂停/恢复、system storage/cleanup/settings、通知 CRUD 与 yaml 保护、UI 任务 CRUD/预览/热注册/补数、数据源模板与三层路由、连通性测试端点、停机日历、运行重跑/断点续跑、SPA fallback、uvicorn 子进程冒烟。注意：SPA 测试会把临时页面写进真实产物目录 `src/flowdeck/static`，写前逐文件字节级备份、结束后恢复，跑完勿中途杀进程 | `d:\py\FlowDeck\.venv\Scripts\python.exe scripts\verify_api.py`                                                                |
| `verify_demo.py`    | demo 全链路（49 项断言）：子进程起真实服务（8655），httpx 验证注册/定时/日志时区/输出/参数/ETL/失败超时/通知/dashboard/stats/暂停恢复                                                                                | `d:\py\FlowDeck\.venv\Scripts\python.exe scripts\verify_demo.py`                                                               |
| `verify_e2e.py`     | E2E 深度测试：24 场景 129 项断言——三触发器/参数校验/任务链/超时/暂停重启保持/WS/统计精确性/retention/missed 巡检/通知 CRUD 与企微真实送达/边界/并发                                                                       | `d:\py\TotalScheduled\.venv\Scripts\python.exe scripts\verify_e2e.py`（企微送达场景读取 TotalScheduled 的 webhooks.yaml，故用其 venv；详见脚本头部） |

**改动后的最低验证组合**：改 executor/orchestrator → verify\_backend；改 API → verify\_api；改 demo 相关 → verify\_demo；动核心语义（暂停/通知/存储）→ 全跑 verify\_e2e。**改了前端源码必须** **`npm run build`**，否则包内 static 还是旧产物。

## 8. 已知经验与坑

- **任务级 logger 句柄泄漏（已修）**：任务函数内 `get_logger()` 按 `flowdeck.{run_id}-{task_id}` 建独立 logger，各持一个 FileHandler，无人回收——每次 run 每任务漏一个文件句柄，Windows 下还会导致日志文件删不掉。教训：executor 的 `finally` 里 `close_run_loggers(run_id)` 按命名前缀统一回收；共享的 `broadcast_handler` 只移除不关闭。新增产生 logger 的路径必须考虑回收。
- **logger 命名不能是父子关系**：pipeline 级与 task 级 logger 若构成 `a` / `a.b` 父子，propagate 会产生双份日志——现有实现刻意用 `flowdeck.{run_id}` 与 `flowdeck.{run_id}-{task_id}` 平级命名。改 logger 命名规则时保持平级。
- **企微通知错误摘要（已修）**：错误摘要曾取 traceback 头部，只剩文件路径无信息量；现取**最后一行**（异常类型 + 消息，`templates.py _error_summary`）。写新模板时沿用该策略，并保持 200 字符截断（企微消息体有长度上限）。
- **WS 广播是全局的，不按 run 过滤**：`broadcaster` 把每行日志推给所有连接，UI 日志终端也未按 run\_id 过滤——并发运行多个 run 时，终端可能混入其他 run 的行。准确日志以 `GET /api/runs/{id}/logs` 全量 JSONL 为准。改造成按 run 过滤是潜在改进项（连接建立时传 run\_id，Broadcaster 分桶）。
- **SQLite + naive 时间**：库内全是 naive 本地时间，跨机器迁移或换时区部署时历史数据不会自动换算；查询窗口比较（`count_runs_in_window` 等）必须同样用 naive `datetime.now()`，混入 aware 会直接抛 TypeError。
- **导入环**：config ↔ notifications、engine ↔ orchestrator 之间存在天然环风险，相关反向 import 一律函数内延迟（engine.py 模块头有完整说明）。新增模块时先想清楚依赖方向。
- **uvicorn 裸依赖不含 WebSocket 协议库（0.2.0 已修）**：pyproject 不声明 `websockets` 时 uvicorn 照常启动但仅打一条 WARNING（`No supported WebSocket library detected`），WS 握手请求被当普通 HTTP 处理、落入 SPA catch-all `/{full_path:path}`（`full_path.startswith("api")` → 404）。TestClient 不走 uvicorn，所以 verify_api 一直绿、真实服务全挂——测 WS 必须「起真实 uvicorn 进程 + 探握手」，不能只信 TestClient。0.2.0 起 pyproject 显式声明 `websockets>=12.0`（api/__init__.py 的 WS 路由处有注释指向本条）。

## 9. 版本与发布

当前版本 **0.2.0**（`pyproject.toml` 与 `src/flowdeck/_version.py` 保持一致）。

发版流程：

1. 后端改动验证通过（第 7 节脚本）
2. `cd frontend && npm run lint && npm run build`——产物输出 `src/flowdeck/static/`
3. **产物入库**：static 目录随包分发（ADR-7），`git add src/flowdeck/static` 提交（.gitignore 未排除该目录）
4. 若版本号变更，同时改 pyproject.toml 与 \_version.py
5. **打包 whl**：`uv build`（在项目根目录）→ 产出 `dist\flowdeck-<版本>-py3-none-any.whl` 与 `.tar.gz`。dist 由 uv 自动生成 `.gitignore`，不入库
6. **whl 发布验证**（每次发版必做，证明开箱即用闭环）：
   - `python -c "import zipfile; print(sum('/static/' in n for n in zipfile.ZipFile('dist/flowdeck-<版本>-py3-none-any.whl').namelist()))"`——应 ≥ 80（前端产物已嵌入）
   - 临时目录建干净 venv → `pip install dist\flowdeck-<版本>-py3-none-any.whl` → `flowdeck --port 8657` → `GET /api/health` 返回 ok 且首页 200
7. 提交信息按工作区规范：中文、按类型分类（新增功能 / 修改功能 / bug修复 等），一次提交只装一类变更

CLI 入口（`[project.scripts]` → `flowdeck.cli:main`）：`uv pip install -e .` 重装后生效。改 cli.py 后需重跑 editable 安装一次（entry point 元数据缓存）；业务流水线项目不经过 CLI 启动（CLI 不加载注册代码），见 USAGE.md 第 3/4 节定位说明。

发版前自检清单：

- [ ] `import flowdeck; flowdeck.__version__` 与 pyproject 一致
- [ ] `src/flowdeck/static/` 里是最新构建（比对 `git status` 无漏 add）
- [ ] 干净环境下 `uv pip install -e . && python example/demo_app.py` 可起、`/api/health` 返回 ok
- [ ] `uv build` 产 whl 且内含 static 产物（≥ 80 个文件）
- [ ] 干净 venv 安装 whl 后 `flowdeck` 命令可起服务（health ok + 首页 200）

