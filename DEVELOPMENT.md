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

三条典型链路：

- **定时触发**：APScheduler job（id=`{pipeline_id}__{trigger_id}`）→ `run(reason="scheduled")` → 暂停拦截检查 → 状态机
- **手动触发**：`POST /api/pipelines/{id}/run` → `run_pipeline_now()`（先建 PENDING run，再 `submit_job` + DateTrigger 投递）→ 同一个 `run(reason="api")`，跳过拦截检查
- **界面任务热注册**：DB `ui_pipelines` 行 → `ui_registry.build_ui_pipeline`（按 `task_type` 分派到 sql / http / python 执行器）→ `orchestrator.register_pipeline`，保存即生效免重启；启动时 `load_ui_pipelines()` 全量加载。注册后与代码注册的流水线走同一条 `executor.run()`，补数 / 重跑 / 通知 / 暂停能力天然一致（ADR-12）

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

**ADR-6 通知：四类事件、三类模板、规则仅 DB（0.3 移除 yaml 双轨）**

- 决策：事件 `failed/succeeded/timeout/missed`；模板 `json/wecom_text/wecom_markdown`；规则来源仅 DB（UI/API 创建，即时生效、重启保持）——0.3 起移除 yaml 声明双轨（`settings.notifications` 字段与 source 只读保护一并删除），规则单点维护在界面。
- 理由：双轨需要维护「yaml 只读保护、来源徽标、合并匹配」三套特例逻辑，而实际部署（本项目与 TotalScheduled 试点）从未用过 yaml 声明——单轨 DB 让「规则在哪改」只有一个答案，UI 改完即时生效。

**ADR-7 前端产物嵌入包根 static**

- 决策：vite `build.outDir` 直指 `../src/flowdeck/static`（即 `api/__init__.py` 的 `_STATIC_DIR`），产物随 Python 包分发。
- 理由：无 Node 环境也能开箱即用（plombery 同款策略）。SPA fallback 先于静态 mount 注册，history 路由刷新不 404。
- 仓库策略：`src/flowdeck/static` **不入 git**（`.gitignore` 已排除），每次构建产物只存在于工作区，随 `uv build` 打进 whl。减少每次构建产生的哈希文件变更量；代价是克隆仓库后必须 `npm run build` 一次才有前端页面，且发版验证以 whl 内的产物为准（第 9 节）。
- **打包必读**：`.gitignore` 排除该目录后，hatchling 默认尊重 VCS ignore，会把 static 整体跳过（whl 内 0 个文件、安装后 `GET /` 404）。故 `pyproject.toml` 必须有 `[tool.hatch.build] artifacts = ["src/flowdeck/static/**"]`；改动 ignore 规则或构建配置后，务必用第 9 节第 6 步的 zipfile 计数确认产物已入包。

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

**ADR-11 停机日历：executor 级拦截 + 当日命中**

- 决策：独立建表 `schedule_exceptions`（`start_date`/`end_date` 闭区间、`reason`、`scope` = all\|selected + `pipeline_ids` JSON 数组、`enabled`）。命中判定与暂停拦截在同一处（`executor.run()` 内 `repository.find_downtime_exception(pipeline_id, date.today())`），仅 `reason=="scheduled"` 生效，命中即写 SKIPPED，error 记 `downtime calendar: <原因>`。
- 理由：与 ADR-1 同思路——不用 APScheduler 停 job，每次定时触发都留 SKIPPED 记录，「停机期间拦了几次、为什么拦」可审计；手动运行与补数（reason=api/backfill）天然不受影响（停机日正是要补跑的日子）。命中产生 SKIPPED 这一点同时让漏跑巡检不会把停机误报成漏跑（巡检判定用「窗口内零记录」而非次数对比，见 5.5）。
- 取舍：日期粒度（按当日判定，不按小时窗口）；需要小时级窗口时改用 UI 暂停的 `resume_at`。命中范围是「全部任务」或「指定任务列表」二选一，不做更细的表达式规则。

**ADR-12 界面任务四类型：同表 + 类型分派，不新增表**

- 决策：`ui_pipelines` 一表四类型（`sql`/`procedure`/`http`/`python`），加三列 `credential` / `request_json` / `param_defs_json`（`_migrate_schema` ADD COLUMN 幂等迁移）；`sql_text` 语义扩为「任务主体文本」（SQL 正文 / Python 源码；HTTP 留空，请求规格在 `request_json`）。`build_ui_pipeline` 按 `task_type` 分派到 `sql_executor` / `http_executor` / `python_executor`；非本类型字段在 API 层强制清空（`ui_pipelines._row_to_fields`），保证「一个任务只有一套自洽配置」。
- 理由：Airflow 的 Operator、DolphinScheduler 的 task type 都是「一表多类型 + 各自 spec」。新建表会把「列表 / 定时 / 补数 / 重跑 / 通知 / 暂停」这些与类型无关的能力重复实现一遍，且注册/注销/热更新路径要分叉。`sql_text` 复用而非新增 `script_text`：零迁移、读主体文本的地方只有一处；代价是列名对 Python 略违和（文档写明即可）。
- 取舍：字段合法性集中在 `ui_pipelines._validate_input` 的类型矩阵（「禁止字段非空即 422 + 中文原因」），新增类型只在此加一段；前端编辑形态随类型分派（SQL/存储过程用弹窗，HTTP/Python 用全屏页，见 6.7）。补数对四类任务一律开放（页面给「HTTP 把结果打到外部系统」的副作用警示），与 Airflow/Dolphin 的 backfill 不按 operator 类型设限一致。

**ADR-13 HTTP / Python：测试端点与任务执行同一条链路，凭证永不落库**

- 决策：`POST /api/ui-pipelines/http/test` 与 `execute_http_task` 共用 `render_http_request` → `_new_client` → `_request_kwargs` → 成功判定 → `_build_output`；`POST /api/ui-pipelines/python/test` 与 `execute_python_task` 共用 `_build_namespace` / `_execute`。凭证只放配置文件 `api_credentials` 段（basic / bearer / api_key / oauth2_client_credentials），DB 只存名称；输出 / 日志 / 错误统一脱敏（Authorization、`secret=true` 的 header、落在 query 里的 api_key → `***`）。
- 理由：沿用 ADR-9 的「测得过 = 跑起来是同一行为」；两端分叉的必然结果是「测试绿、运行红」，且原因藏在两套构造代码的差异里，极难排查。凭证不落库与 datasources 同源（ADR-10）：任务表是**引用表**不是**密钥表**——配置进版本库、密钥进配置文件/宿主配置，权责分离。
- 取舍：测试端点失败返回 200 + `ok:false`（前端就地展示），只有配置本身非法才 422；这个区分必须保持，否则前端无法区分「配置错」与「远端错」。

**ADR-14 任务类型产品层合并：菜单三类 + 执行方式，声明自动化而非双轨制**

- 决策：①新建菜单从四项并为三项（数据库任务 / HTTP / Python），SQL 与存储过程在弹窗内以「执行方式」单选表达——两者底层执行路径（SQL 正文 / 过程名+键值参数）真实不同，DB 与执行层保持 `task_type: sql|procedure` 不变，旧数据零迁移；②参数声明增加「按用声明」：`POST /params/extract` 静态解析任务主体反推参数建议（Python 用 `ast.parse` 识别 `params['x']` / `params.get('x', 字面量)`，`${var}` 世界用正则、内置时间变量除外），前端 diff 勾选后由用户确认合并。
- 理由：类型合并参考 DolphinScheduler 把过程/查询做进同一 SQL 表单的产品形态（语义闭环：SQL 和存储过程本质都是数据库）；按用声明参考 Prefect 从函数签名推导参数——先声明再使用的手填成本是主要摩擦，声明自动化比「运行时隐式注入」安全（保留拼错保护与必填校验，见 ADR 之 5.10）。
- 取舍：参数表（param_defs）仍是唯一事实源，提取结果只是建议、不入库不生效；识别不了的写法（动态键、非字面量默认值、对 `params` 重新赋值）如实标注 unresolved/reassigned，**绝不猜**；语法错返回 `syntax_ok:false` 而非 422（提取是编辑期辅助，语法把关仍归保存链路）。

**ADR-15 运行管控四件套：并发策略（默认 skip）+ kill + 崩溃恢复 + 任务级超时**

- 决策：①`Pipeline.concurrency: parallel|skip|cancel_previous`，**默认 skip**——`run()` 进入 RUNNING 前查 `repository.list_running_run_ids()`，发现同 pipeline 仍有运行中 run 时：skip 放弃本次（SKIPPED 留痕，error 注明 `concurrency=skip: run #N ...`）、cancel_previous 先 `cancel_run()` 旧 run 再执行、parallel 完全并行（原行为）；对全部触发方式生效（含手动）。②kill：executor 模块级 `_active_runs`（run_id → asyncio.Task，进入 RUNNING 注册、finally 注销），`POST /api/runs/{id}/kill` 投递 CancelledError；run 落 FAILED（error=`run cancelled by user (kill)`）后可走常规重跑/断点续跑。③崩溃恢复：`orchestrator.start()` 在 `init_db` 后执行 `recover_interrupted_runs()`——进程中断遗留的 RUNNING/PENDING run 统一标记 FAILED（error 注明「进程中断…可重跑/断点续跑」），连带 RUNNING 的 task_runs；幂等可重复执行。④`Task.timeout_seconds`（默认 None 不限制）：`_run_all_tasks` 用 `asyncio.wait_for` 包裹单任务执行，超时按普通失败处理（**可重试**），与 pipeline 级总超时相互独立。
- 理由：单机 SQLite 定位下，重叠触发的重复写库是最大现实风险，skip 是最安全的默认（被跳过有 SKIPPED 留痕，不丢信息）；kill 与崩溃恢复互补——「任务失败但知情」走重试，「死活不知情」先承认现实再给续跑入口。取消语义区分来源（`_killed_run_ids` 集合）：用户 kill 落终态，进程退出类取消不落终态（留给下次启动的崩溃恢复），避免「kill 半途服务又挂」出现状态机歧义。
- 取舍：并发检测只看 RUNNING 状态（PENDING 窗口极小，不纳入）；cancel_previous 的取消在旧任务最近 await 点生效，纯同步阻塞任务会先跑完才让位（与 kill 一致）；`max_instances=10_000` 保留（并发闸门在 run() 层而非调度器层，与 ADR-1 的 executor 级拦截同思路）。

**ADR-16 邮件通知渠道：设置页 SMTP 总开关，未配置即功能不存在**

- 决策：`NotificationRuleSchema` 加 `channel: webhook|email`（默认 webhook，存量规则零迁移）与 `recipients`；SMTP 配置存 `app_settings`（`smtp_config` 键），**设置页未启用/字段不齐时 `repository.get_smtp_config()` 返回 None**——email 规则创建/修改被 422 拒（detail 指引设置页）、engine 分派到 email 规则时仅记 warning 跳过，功能处于完全不可达状态。发送器 `notifications/email_sender.py` 只用标准库 smtplib（`asyncio.to_thread` 执行不阻塞事件循环，security: ssl/starttls/none；服务器未宣告 AUTH 扩展时跳过登录），`PUT /api/system/smtp/test` 发测试邮件。密码不回显（空传 = 沿用已存），关闭时保留已存密码便于再次启用。
- 理由：钉钉/飞书已有通用 webhook 覆盖，只为邮件单开渠道；「配置即开关」让新能力以沉睡状态上线，对现有 webhook 路径零改动（`_emit` 只加一个按 channel 分派的分支）。
- 取舍：简版纯文本正文（`templates.render_email`，不复用企微模板）；发送仍 fire-and-forget，失败只记 warning。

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
│   ├── task.py        # @task 装饰器：sync 函数经 asyncio.to_thread 执行（contextvars 传播），支持 retries/retry_delay/timeout_seconds
│   ├── pipeline.py    # Pipeline 模型（含 timeout_seconds / concurrency 扩展字段，ADR-15）
│   ├── trigger.py     # Trigger 模型（schedule 为任意 APScheduler trigger）
│   ├── context.py     # pipeline/task/run 三个 ContextVar
│   ├── schedule.py    # UI 任务的调度配置（cron 列表 / interval / date）→ APScheduler trigger
│   └── _utils.py      # prettify_name / get_job_id（"{pipeline_id}__{trigger_id}"）
├── tasks/             # UI 任务（界面定义、存 DB、热注册）执行层
│   ├── timevars.py    # ${变量} 渲染引擎：内置时间变量 + 声明式参数默认值，未知变量拒绝执行（5.10 节）
│   ├── paramdefs.py   # 声明式参数定义（ParamDef）：解析/校验/默认值/必填/按任务生成 pydantic 模型（5.10 节）
│   ├── paramextract.py # 按用声明：AST / ${var} 正则静态提取参数建议（只解析不执行，ADR-14 / 5.10 节）
│   ├── sql_executor.py # 三条执行路径 + 驱动探测 + test_connection（ADR-9 / 5.7 节）
│   ├── http_executor.py # HTTP 请求规格 + 渲染 + 认证 + 发送 + 成功判定 + 脱敏（ADR-13 / 5.8 节）
│   ├── python_executor.py # 脚本语法预检 + exec 注入 + result 契约 + traceback 裁剪（5.9 节）
│   └── ui_registry.py # DB 行 → 按类型分派 → build_ui_pipeline → 热注册/注销 + 补数 worker（ADR-12）
├── orchestrator/
│   ├── __init__.py    # _Orchestrator：注册、run_pipeline_now、暂停/禁用 override、系统 job、生命周期
│   └── executor.py    # run()：唯一执行入口，状态机 + 超时 + 通知
├── api/
│   ├── __init__.py    # FastAPI app：路由挂载（统一 auth 依赖）、WS 端点、SPA fallback
│   └── routers/       # pipelines / runs / dashboard / notifications / health / ui_pipelines / ui_task_tools / schedule_exceptions / system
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
│   ├── engine.py      # RuleManager（DB 规则匹配/异步投递，含 email 分派）+ run_missed_patrol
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
  │ reason=="scheduled" → 查 job_overrides（先 trigger 禁用后 pipeline 暂停）→ 查停机日历（ADR-11）
  ├── 命中 → SKIPPED（error 注明原因，写 warning 日志，结束）
  ▼
并发互斥门（全部触发方式，ADR-15）：查 list_running_run_ids（排除自身）
  ├── concurrency=skip 且有运行中 run → SKIPPED（error 注明 concurrency=skip: run #N ...）
  ├── concurrency=cancel_previous 且有 → 逐个 cancel_run() 旧 run，继续执行
  ▼
RUNNING（注册 _active_runs[run_id] = asyncio.Task，供 kill API 定位）
  ├── params 解析失败        → FAILED（事件 failed）
  ├── 任务级超时             → 单任务按失败处理（可重试，error 注明 timed out after Ns，ADR-15）
  ├── asyncio.wait_for 超时  → FAILED（事件 timeout，独立于 failed）
  ├── 任务链抛错(_TaskFailure)→ FAILED（事件 failed，完整 traceback 落 error）
  ├── CancelledError（kill） → FAILED（error="run cancelled by user (kill)"，可断点续跑）
  ├── CancelledError（非 kill，如进程退出）→ 不落终态（留给启动时崩溃恢复）
  └── 全部成功               → SUCCEEDED（事件 succeeded）
finally：close_run_loggers(run_id) + 注销 _active_runs + 重置 ContextVar
启动时（orchestrator.start）：recover_interrupted_runs() 把遗留 RUNNING/PENDING 统一标 FAILED（ADR-15）
```

新增状态相关逻辑时注意：`_finish_run` 里 DB 写失败不会中断通知发送（run or pipeline\_run 兜底）；超时取消时当前 task 标 FAILED（error 区分来源——`_killed_run_ids` 命中为 "task cancelled by user (kill)"，否则 "task cancelled: pipeline timed out"）再向上抛。kill 对纯同步阻塞任务（无 await）只能在其跑完后终止，取消在最近 await 点生效。

job 注册参数（`orchestrator.register_pipeline`，勿随意改动）：`coalesce=True`（错过的多次触发合并为一次）、`misfire_grace_time=60`（迟到 1 分钟内仍执行）、`max_instances=10_000`（同 job 并发不设限——重叠防护已上移到 run() 层的并发互斥门，ADR-15）。`register_pipeline` 新增 `concurrency` 透传（默认 skip）。

### 5.3 job\_overrides 机制

暂停/禁用**只写 repository，不碰调度器**：`pause_pipeline` = `set_override(pipeline_id, "")`；`disable_trigger` = `set_override(pipeline_id, trigger_id)`。行存在即生效，无行即活跃。读取方：executor 拦截、pipelines 序列化（next\_run\_time 置 null）、dashboard upcoming、missed 巡检。改语义必须四处同步。

0.2.0 起 `job_overrides` 增加 `resume_at` 列（可空，naive 本地时间，仅 pipeline 级暂停使用）：`set_override(pipeline_id, "", resume_at=...)` 写入自动恢复时间，重复暂停幂等刷新。executor 定时拦截时判定：未到期 → SKIPPED（error 注明 "until ..."）；已到期 → `clear_override` 并**照常执行本次**（自动恢复不依赖额外定时器，挂在拦截点）。旧行缺列由 `init_db` 的 `_migrate_schema`（inspector 检查 + ALTER TABLE ADD COLUMN）自动补齐。

### 5.4 新增 API 端点

位置与惯例：在 `api/routers/` 对应文件加路由（`APIRouter(prefix=..., tags=[...])`），新文件需在 `api/__init__.py` `include_router` 并注入 `dependencies=[Depends(auth_dep)]`——除 health 与 WS 外所有业务端点必须挂认证。序列化函数以 `_` 前缀私有；404 统一 `HTTPException(status_code=404, detail=...)`。参数校验失败用 422。

### 5.5 通知引擎扩展点

- **新增事件类型**：改 `notifications/rules.py` 的 `Literal` + `engine.py` 相应 emit 调用（枚举同时被前端 types 依赖，需同步 `frontend/src/api/types.ts`）
- **新增模板**：`templates.py` 的 `render_payload` 加分支 + rules.py 的 template `Literal`
- **新增投递渠道**：rules.py 的 `channel` `Literal` + `engine._emit` 按 channel 分派（现两路：webhook → `_send`，email → `_dispatch_email`）；邮件正文渲染在 `templates.render_email`（纯文本，不复用企微模板），SMTP 发送在 `email_sender.py`（仅标准库，`to_thread` 执行）。渠道可用性以 `repository.get_smtp_config()` 为总开关（ADR-16）：新增渠道必须实现同样的「未配置 = 不可达」门控——API 层拒建规则、engine 层跳过仅告警
- 投递全部 fire-and-forget（`_spawn` 保持强引用防 GC），任何失败只记 warning；新增发送逻辑不得阻塞或抛出
- **注意防环**：engine 被 executor/orchestrator 引用，反向 import config/database/orchestrator 必须延迟到函数内（见 engine.py 模块头注释；email_sender.py 同样遵守）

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

### 5.8 HTTP 请求执行器（tasks/http_executor.py）

请求规格存 `request_json`（`HttpRequestSpec`，version 1）：`method` / `url` / `query` / `headers` / `auth` / `body`（mode = none\|json\|form\|multipart\|text）/ `options` / `verify`（`status_codes` + `json_checks`）/ `response`（`truncate_kb` / `capture_headers` / `store_body`）。字段语义面向使用者的说明在 USAGE.md 6.6，本节的都是维护约束：

- **一条链路，三处复用**：界面预览（`POST /api/ui-pipelines/render`）/ 测试请求（`POST /api/ui-pipelines/http/test`）/ 定时执行（`execute_http_task`）都走 `render_http_request`（渲染 `${变量}`）→ `_new_client`（按 options 建 client）→ `_request_kwargs`（组装 body 与认证）→ 成功判定（`_body_and_checks`）→ `_build_output`。**改任一步骤都得保证三处同时受益**，不许为某一处另开分支（ADR-13）。
- **凭证展开必须早于 `RenderedRequest` 构造**：凭证里的键值也要参与 `_redact_*` 与 `capture_headers` 的大小写处理，顺序颠倒会出现「脱敏漏掉凭证里的值」。
- **client 每次 run 新建**（`with httpx.Client(...)`）：TLS 校验、重定向、超时都是按任务独立的，连接池复用会把 A 任务的信任设置泄漏给 B 任务。唯一全局缓存是 oauth2 token（`_token_lock` + 提前 `TOKEN_CACHE_SAFETY_SECONDS=60` 秒过期；测试前调用 `clear_token_cache()` 可强制换新）。
- **判定不通过 → `HttpVerifyError`**（异常体里带 output 明细），由 `ui_registry._build_http_run` 落 warning 日志后转成 `ValueError` 上抛 → run FAILED 走既有通知链。别把判定失败降级为「只记日志」——静默失败比报错危险得多。
- **脱敏三处**：① header —— `_redact_headers` 把 Authorization 与 `secret=true` 的 header 换成 `***`（按**配置里的原始大小写**回填，大小写不敏感匹配会漏）；② query —— `_build_output` 按 `secret_query`（`secret=true` 的 query 项 + `in: query` 的 api_key）掩码；③ body —— `_redact_body` 用正则替掉 `password`/`token`/`api_key` 之类键的值（尽力而为，非保证）。新增任何回显字段（响应头、body 摘要、错误文案）先自问「这里会不会带出密钥」。
- **错误转译**（`_translate_http_error`）：连接被拒 / DNS 失败 / 超时 / TLS 失败等 → 中文可操作文案，与 sql_executor 的错误转译同一思路（面向不写代码的使用者）。
- **能力边界明确不做**：文件上传（multipart 只支持字段，不做文件流）、分页轮询、cookie 会话、OAuth2 授权码/refresh、代理。要加先写 ADR。

### 5.9 Python 脚本执行器（tasks/python_executor.py）

脚本存 `sql_text`（「任务主体文本」）。执行时 `compile()` + `exec` 到注入命名空间，脚本把结果赋给 `result` 即落盘为任务输出（未赋值不算失败，输出里给 `note` 提示）。

- **保存期与运行期是两件事**：`check_script` 只做**保存期语法预检**（编译失败 → 422 + 「第 N 行: ...」，行号来自 traceback 首个脚本帧）；运行期必须**渲染 `${变量}` 后重新 `compile`**——渲染会改变脚本文本，预检结论不能当运行期结论（有意的偏离，见第 8 节）。
- **traceback 裁剪**（`format_script_error`）：只保留脚本帧（虚拟文件名 `<ui-task:{id}>`）→「第 N 行: 异常类型: 消息」+ 原文行（`_line_preview`）。脚本抛错时任务输出里给的是裁剪后摘要，便于贴到工单里。
- **运行期异常落 run.error 走框架既有格式**（executor 的 `traceback.format_exc()`），因此通知摘要（`_error_summary` 取最后一行）可能是脚本原文行。这是有意取舍：改 executor 的落错逻辑去「净化」它，会连带改掉所有类型的错误摘要行为。
- **注入对象**（`_build_namespace`）：`params`（最终变量表）/ `logger`（写本次 run 的日志）/ `json` / `datetime` / `re`。新增注入要权衡——注入越多，脚本越依赖平台、越难在本地复现。
- **异步/超时**：脚本在 `asyncio.to_thread` 里跑；`execute_python_task` 的线程**杀不掉**（死循环只能等 run 超时记 FAILED），只有测试端点能早退（`concurrent.futures` + `TEST_TIMEOUT_SECONDS=10`，注意 `finally` 里是 `pool.shutdown(wait=False)`，写 `wait=True` 会让早退失效）。
- **无沙箱（如实声明）**：能贴脚本 = 能读写本机文件/网络/环境变量，任务配置页是高权限入口（见 USAGE 6.6 安全声明），生产靠平台认证 + 内网部署兜底。

### 5.10 声明式动态参数（tasks/paramdefs.py + timevars.py + paramextract.py）

`param_defs_json` 存 `[{name, default, required, description}]`，四类任务共用；`${name}` 可用于 SQL 正文 / HTTP 的 url·query·header·body / Python 脚本 / 存储过程参数值。

- **取值优先级：运行传入 > 参数默认值 > 内置时间变量默认**（`data_date` / `today` / `now`）。落地在 `build_time_vars(overrides, declared=param_defaults(defs), declared_names=param_names(defs))`：白名单 = defs 名 ∪ 内置变量名，**未声明的 override 一律拒绝**（防拼错静默变空），必填缺位由 `ensure_required` 在渲染前拦下。
- **嵌套引用展开**：默认值与传入值里的 ``${引用}`` 在 `build_time_vars` 内**递归展开为终值**（默认值 `${data_date}` → 实际日期，补数覆盖 `data_date` 后自动跟随；支持链式 A→B）。实现是**递归展开 + 记忆化 + 引用链查环**：每个名字至多解析一次（有界 O(名字数)，无迭代轮次、与声明顺序无关），环在递归入口 `ref in chain` 当场报完整链路（`x -> y -> x`），未知名报错带来源链——绝不静默把占位符送进任务主体。这是 `ParamDef.default`「支持嵌套内置变量」承诺的实现点。
- **`parse_param_defs` 严格拒绝**非法 JSON / 非数组 / 重复名 / 非法标识符（如 `1bad`）/ 未知字段（如把 `default` 拼成 `defualt`）——错误配置宁可保存时就报错，也不要留到运行期。
- **注册期生成参数模型**：`build_param_model(task_id, defs)` 动态 `create_model`，作为 pipeline 的 `params`。副作用是 `GET /api/pipelines/{id}` 的 `params_schema` 自带自定义参数，前端「立即运行」弹窗**零改动**即可渲染自定义参数字段。
- **存量兼容**：procedure 的旧平铺参数（`params_json`）经 `legacy_params_to_defs` 回落成 defs（只认合法标识符键），旧任务行为不变；无 defs 时 pipeline 仍用 `UIPipelineParams`。
- **改动警戒**：`build_time_vars` 是 sql / procedure / http / python 四条公共路径的交汇点，改它等于改四类任务。改完必跑 `verify_backend.py`（其中的 8b 段专测优先级、白名单、必填、嵌套展开（渲染/补数跟随/链式顺序无关/查环）、defs 解析与降级）。
- **按用声明（ADR-14）**：`paramextract.extract_task_params` 按类型分派——python 走 `ast.parse`（只解析不执行；`params['x']` → 必填、`params.get('x', 字面量)` → 选填+默认值；动态键/非字面量默认值/重新赋值 → unresolved/reassigned 如实标注）；sql/procedure/http 走 `${var}` 正则（内置 `data_date/today/now` 不算参数）。挂载在 `POST /api/ui-pipelines/params/extract`，返回结构是**建议**（`params` 列表 + `unresolved` + `reassigned` + `syntax_ok`），前端 diff 勾选后由用户合并进参数表——提取结果永不直接入库。改提取逻辑必跑 `verify_api.py`（`test_ui_param_extract` 段覆盖 AST 各分支与 422）。

### 5.11 日志双轨约定（get\_logger vs getLogger(\_\_name\_\_)）

两套 logging 并存是刻意设计，按「**日志的读者是谁**」划分，不按「要不要日志」划分：

| | `flowdeck.logger.get_logger()` | `logging.getLogger(__name__)` |
|---|---|---|
| 读者 | **用户**：运行详情页日志终端 / JSONL 文件 | **运维**：服务控制台 / uvicorn 输出 |
| 作用域 | 一次 run（依赖 contextvars 的 pipeline/run/task 上下文） | 模块全局生命周期 |
| 落点 | `logs/run_{id}.jsonl` + WS 实时广播 | 仅控制台 |
| 用在哪 | `executor._run_all_tasks`、任务函数内、补数 worker——一切 run 执行路径 | orchestrator 启动/注册、API 路由、repository、通知 engine，以及 executor 的框架级事件（kill 请求、崩溃恢复标记、注册幂等提示） |

规则：

- 在 run 执行路径内**且用户应该看到** → `get_logger()`；其余一律 `getLogger(__name__)`。executor 里两者并存是刻意的：对用户可见的 run 事件（进入 RUNNING、被跳过原因、被 kill）走 run logger 写进文件；管理动作（收到 kill 请求、崩溃恢复清理了几条）走模块 logger 只进框架日志——同一次 kill 两个轨道各记一条，读者不同
- `get_logger()` 只能在函数体内调用（读 contextvars），**禁止模块级/import 时调用**；无上下文时退化为 `flowdeck.manual` 控制台 logger——不崩溃但**用户在详情页看不到**，属隐性错误用法，写代码时遇到「日志没出现在运行详情」先查调用位置是否在 run 上下文内
- run 作用域 logger 的 handler 由 `close_run_loggers(run_id)` 在 finally 统一回收（句柄泄漏教训见第 8 节）；新增产生 run logger 的路径必须保证能走到该回收点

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
| `uitasks/TaskTypeMenu` / `ApiTaskForm` / `PythonTaskForm` / `TaskMetaForm`                  | 任务编辑页四件套：类型下拉（三类型入口：数据库/HTTP/Python）/ HTTP 请求规格表单 / Python 脚本表单 / 元信息（名称·数据源·调度·超时重试·动态参数+主体提取建议） |
| `uitasks/KeyValueEditor` / `JsonChecksEditor` / `CodeArea` / `TaskTestPanel` / `uitasks/types.ts` | 键值对表格（启用开关 + secret 掩码）/ JSON 断言编辑器 / 带行号等宽代码框 / 右侧面板（渲染预览 + 测试请求 + 保存）/ 编辑器共用表单类型 |
| `SchedulingFields` / `NumInput` / `TagRadioGroup`                                     | 调度配置区（无/cron/间隔/一次性，SQL 弹窗与全屏编辑页共用）/ 安全数字输入（String 包裹防 `.trim()` 崩溃）/ 标签单选组（任务类型·执行方式·调度方式等 segmented 交互） |

### 6.3 views 结构

路由见 `router/index.ts`，App.vue 提供侧边栏导航（总览/流水线/任务配置/停机日历/通知规则/设置）+ 顶栏（面包屑 + 主题切换）：

| View                     | 路由                              | 职责                                                                      |
| ------------------------ | ------------------------------- | ----------------------------------------------------------------------- |
| DashboardView            | `/`                             | 4 张统计卡、失败榜、未来 24h 时间线；30s 自刷新（页面不可见暂停）                                   |
| PipelinesView            | `/pipelines`                    | 列表：搜索 + 状态 chips、批量勾选（批量暂停带恢复时间/批量恢复）、暂停对话框（一直/定时恢复）、立即运行（有参数跳详情）       |
| PipelineDetailView       | `/pipelines/:id`                | 头部操作组（运行/暂停/统计）、任务列表、触发器区、运行历史表                                        |
| StatsView                | `/pipelines/:id/stats`          | 30/90/365 天周期切换、趋势折线、状态环形、日历热力图                                          |
| RunDetailView            | `/runs/:runId`                  | 状态/耗时/参数、错误块、任务输出展开、日志终端（全量+WS）、重新运行                                    |
| UiPipelinesView          | `/ui-tasks`                     | 任务配置列表：类型下拉新建、目标列随类型显示（数据源名 / 凭证名 / —）、启停、编辑（按类型分派形态）、补数、删除、测试连接 |
| UiTaskEditorView         | `/ui-tasks/new`、`/ui-tasks/edit/:id` | 全屏编辑页：HTTP / Python 任务的左表单 + 右面板（渲染预览 / 测试请求 / 保存）；SQL·存储过程仍用弹窗（见 6.7） |
| ScheduleExceptionsView   | `/schedule-exceptions`          | 停机日历：日期区间 + 范围（全部/指定任务）+ 原因，列表含实时状态（生效中/已过期/未开始）                        |
| NotificationsView        | `/notifications`                | 规则表格（事件/投递目标/启用开关）、新建/编辑/删除弹窗（渠道卡片：Webhook/邮件）                                          |
| SettingsView             | `/settings`                     | 外观/语言/时间显示/数据管理（保留天数在线改+存储统计+立即清理）/运行时信息/配置说明/关于                       |

### 6.4 api client 只读约定

`src/api/client.ts` 是后端契约的镜像：全部端点封装 + WS 日志流 + 401 触发浏览器原生 Basic 认证弹窗的逻辑。**改后端端点/字段时同步此文件与** **`types.ts`，不要在 view 里绕过 client 直接 fetch。**

### 6.5 构建产物去哪了

`npm run build`（= `vue-tsc -b && vite build`）输出到 `../src/flowdeck/static`，`emptyOutDir: true` 每次清空重建。产物随 Python 包分发（ADR-7），但**不入 git**（该目录已在 `.gitignore` 中），构建后无需提交；打包时 `uv build` 会把工作区里的产物打进 whl（见第 9 节）。

### 6.6 i18n 与时间显示

- 词表在 `src/i18n/zh-CN.ts`（默认中文）与 `en.ts`，**两份必须同构**（键名、顺序完全一致，发 PR 前肉眼对齐）
- 组件内 `const { t } = useI18n()`；非组件上下文（如 format.ts）直接 `import i18n` 用 `i18n.global.t`
- 切语言：`setLocale()`（i18n/index.ts），localStorage `flowdeck-locale` 持久化，默认 zh-CN；带 HTML 片段的插值文案用 `<i18n-t>` 组件（scope="global"）
- **用户可见文案禁止硬编码**：模板文本、toast、placeholder/title/aria-label 一律走 `t()`；代码注释里的中文保留
- 展示时区是**纯显示层**：`composables/format.ts` 按 localStorage `flowdeck-tz`（server/utc/browser）取显示分量，服务器 UTC 偏移由 App.vue 从 `/api/health.server_timezone` 注入（`setServerUtcOffset`）；DB 保持 naive 本地时间语义不变
- ECharts 图表只 watch 数据/主题，语言切换后图表文案需刷新页面才更新（已知取舍）

### 6.7 任务编辑界面：形态随类型分派

**为什么不是一个弹窗走天下**：HTTP 请求（方法 + URL + 认证 + 查询参数 + 请求头 + 五种请求体 + 判定规则 + 响应处理）与 Python 脚本（整段代码正文）在同一个弹窗里必然要求纵向滚动，字段之间看不出主次；而 SQL / 存储过程只要「数据源 + 脚本 + 调度 + 超时重试」，弹窗宽度刚好。故：**SQL / 存储过程 = 列表页弹窗；HTTP / Python = 全屏编辑页**（两种形态共用 `TaskMetaForm` 与 `uitasks/types.ts`，编辑逻辑只有一套）。

- 入口：`UiPipelinesView` 的「新建任务」是类型下拉（`TaskTypeMenu`，三类：数据库任务 / HTTP / Python）——数据库任务直接开弹窗（弹窗内「执行方式」单选 SQL 脚本 / 存储过程，ADR-14）；HTTP / Python 跳 `/ui-tasks/new?type=...` 全屏页。
- 全屏页（`UiTaskEditorView`）布局：左侧主表单按类型分派（`ApiTaskForm` / `PythonTaskForm`）+ `TaskMetaForm`（名称·描述·调度·并发策略·超时·重试·动态参数）；右侧固定 `TaskTestPanel`——渲染预览（`POST /api/ui-pipelines/render`，可传变量覆盖模拟补数）、测试（`/http/test`、`/python/test`，返回 `ok:false` 就地展示红字）、保存、返回。
- 组件里不许直接 `fetch`：一律走 `api/client.ts` 的封装（6.4）；禁止硬编码颜色（6.1），只用 `var(--*)` 令牌与既有 `fd-input` / `fd-tag` / `form__field` 类。
- **i18n 转义坑（实机踩过，会导致整块表单消失）**：`${...}` 与 `{...}` 出现在文案里会被 vue-i18n 当插值，必须写成 `{'$'}{'{'}name{'}'}` 形式，否则运行期报「not a function」或缺参。**示例代码类文案同样适用**：`pyPlaceholder` 里的 Python 字典字面量 `{'id': i}` 曾漏转义，vue-i18n 编译抛 `SyntaxError: 7`，表现为 Python 表单整块不渲染（`CodeArea` 一个都不出现），而页面其余部分正常——查这类「局部区块凭空消失」时先看控制台有没有 i18n 语法错，别去查组件本身。新增/修改任何含花括号的文案后，务必进页面确认该区块实际渲染。
- 类型切换要重置非本类型字段（与后端 `_row_to_fields` 的归一化对齐）：从 SQL 切到 HTTP 时清空数据源，切回 SQL 时清空请求规格——两端同一套语义，避免出现「前端留着、后端已清、再保存又变回来」的错觉。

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
| `verify_backend.py` | 调度核心 + 通知引擎 + 顶层导出 + 参数引擎（94 项断言）：注册幂等、定时触发、SKIPPED 语义、参数校验、超时、任务重试、断点续跑、UI 任务注册/补数、webhook 捕获、reason 区分、missed 巡检冒烟、resume_at 到期自动恢复，以及**声明式动态参数**（三级取值优先级、未声明 override 仍拒、必填缺位、嵌套默认值展开（渲染 / 补数跟随 / 链式顺序无关 / 查环）、defs 严格解析 / 非法名拒绝、旧平铺参数降级、`build_param_model` 字段清单）与 **Python 执行器**（`check_script` 行号、`format_script_error` 裁剪、`result` 落盘 / 未设置 result、`test_python_script` 超时早退）                                             | `d:\py\FlowDeck\.venv\Scripts\python.exe scripts\verify_backend.py`                                                            |
| `verify_api.py`     | API 契约（337 项断言）：TestClient 全端点、WS 实时日志、pause→SKIPPED、pause resume_at 定时恢复、批量暂停/恢复、system storage/cleanup/settings、通知 CRUD、UI 任务 CRUD/预览/热注册/补数、数据源模板与三层路由、连通性测试端点、**参数提取**（`/params/extract`：AST 必填/默认值/动态键/重新赋值/同名合并/语法错、`${var}` 内置变量排除、procedure extra_texts、http 三处提取、未知类型 422）、停机日历、运行重跑/断点续跑、SPA fallback、uvicorn 子进程冒烟，以及 **HTTP 任务**（凭证列表不含密文、渲染预览、四类认证试跑、判定不通过、连接失败中文转译、变量渲染进 query/header/body）与 **Python 任务**（语法错 422 带行号与原文、运行期报错裁剪、`result` / 未设置 result 落盘、嵌套默认值任务真跑落盘 `nd == dd`）。注意：SPA 测试会把临时页面写进真实产物目录 `src/flowdeck/static`，写前逐文件字节级备份、结束后恢复，跑完勿中途杀进程 | `d:\py\FlowDeck\.venv\Scripts\python.exe scripts\verify_api.py`                                                                |
| `verify_demo.py`    | demo 全链路（54 项断言）：子进程起真实服务（8655），httpx 验证注册/定时/日志时区/输出/参数/ETL/失败超时/通知/dashboard/stats/暂停恢复，以及**界面任务真跑**（HTTP 任务打自身 `/api/health` + 状态码段 + `json_checks` + 响应头采集；Python 任务 `result` 落盘 + `${data_date}` 渲染）                                                                                | `d:\py\FlowDeck\.venv\Scripts\python.exe scripts\verify_demo.py`                                                               |
| `verify_runtime.py` | 运行管控 + 邮件渠道（9 场景 41 项断言）：kill API（终态留痕/重复 kill 422/404）、任务级超时、并发三策略（skip/cancel_previous/parallel）、崩溃恢复（RUNNING/PENDING 僵尸重启后标 FAILED + 幂等 + 恢复后调度正常）、邮件渠道门控（未启用 SMTP 建 email 规则 422、webhook 不受影响）、邮件真实送达（内置迷你 SMTP 服务器捕获 DATA，断言解码后主题/正文/收件人）、SMTP 关闭回归（engine 跳过不报错、email 规则改/建被拒） | `d:\py\FlowDeck\.venv\Scripts\python.exe scripts\verify_runtime.py` |

**⚠️ e2e 的版本语义**：`verify_e2e.py` 在 TotalScheduled venv 里运行，其子应用（APP_SOURCE）导入的是该 venv **已安装的 whl 版 flowdeck（0.2.0）**，不是工作区源码——工作区新特性（kill/并发/邮件等）必须走第 9 节发版流程（uv build + 重装 whl）后才会被 e2e 覆盖；APP_SOURCE 里也只能用安装版已支持的 API。当前 e2e 为 24 场景 127 项断言。

**改动后的最低验证组合**：改 executor/orchestrator → verify\_backend + verify\_runtime（kill/并发/崩溃恢复契约在这）；改 API → verify\_api + verify\_runtime（邮件门控/SMTP 设置契约在这）；改 demo 相关 → verify\_demo；改 UI 任务执行层（sql/http/python 执行器、paramdefs、timevars、ui\_registry）→ verify\_backend + verify\_api（HTTP/Python 契约在这）+ verify\_demo（真跑）；动核心语义（暂停/通知/存储）→ 全跑 verify\_e2e。**改了前端源码必须** **`npm run build`**，否则包内 static 还是旧产物。

## 8. 已知经验与坑

- **任务级 logger 句柄泄漏（已修）**：任务函数内 `get_logger()` 按 `flowdeck.{run_id}-{task_id}` 建独立 logger，各持一个 FileHandler，无人回收——每次 run 每任务漏一个文件句柄，Windows 下还会导致日志文件删不掉。教训：executor 的 `finally` 里 `close_run_loggers(run_id)` 按命名前缀统一回收；共享的 `broadcast_handler` 只移除不关闭。新增产生 logger 的路径必须考虑回收。
- **logger 命名不能是父子关系**：pipeline 级与 task 级 logger 若构成 `a` / `a.b` 父子，propagate 会产生双份日志——现有实现刻意用 `flowdeck.{run_id}` 与 `flowdeck.{run_id}-{task_id}` 平级命名。改 logger 命名规则时保持平级。
- **企微通知错误摘要（已修）**：错误摘要曾取 traceback 头部，只剩文件路径无信息量；现取**最后一行**（异常类型 + 消息，`templates.py _error_summary`）。写新模板时沿用该策略，并保持 200 字符截断（企微消息体有长度上限）。
- **WS 广播是全局的，不按 run 过滤**：`broadcaster` 把每行日志推给所有连接，UI 日志终端也未按 run\_id 过滤——并发运行多个 run 时，终端可能混入其他 run 的行。准确日志以 `GET /api/runs/{id}/logs` 全量 JSONL 为准。改造成按 run 过滤是潜在改进项（连接建立时传 run\_id，Broadcaster 分桶）。
- **SQLite + naive 时间**：库内全是 naive 本地时间，跨机器迁移或换时区部署时历史数据不会自动换算；查询窗口比较（`count_runs_in_window` 等）必须同样用 naive `datetime.now()`，混入 aware 会直接抛 TypeError。
- **导入环**：config ↔ notifications、engine ↔ orchestrator 之间存在天然环风险，相关反向 import 一律函数内延迟（engine.py 模块头有完整说明）。新增模块时先想清楚依赖方向。
- **uvicorn 裸依赖不含 WebSocket 协议库（0.2.0 已修）**：pyproject 不声明 `websockets` 时 uvicorn 照常启动但仅打一条 WARNING（`No supported WebSocket library detected`），WS 握手请求被当普通 HTTP 处理、落入 SPA catch-all `/{full_path:path}`（`full_path.startswith("api")` → 404）。TestClient 不走 uvicorn，所以 verify_api 一直绿、真实服务全挂——测 WS 必须「起真实 uvicorn 进程 + 探握手」，不能只信 TestClient。0.2.0 起 pyproject 显式声明 `websockets>=12.0`（api/__init__.py 的 WS 路由处有注释指向本条）。
- **httpx 0.28 的两个不兼容点（已修，勿回退）**：① `data=` 不再接受 `[(k, v)]` 列表，必须传 Mapping —— 表单/多部分请求经 `_pairs_to_mapping` 收敛；② `BearerAuth` 已被移除，token 认证由自实现的 `_BearerAuth(httpx.Auth)` 承担。升级 httpx 前先确认这两处的实际行为。
- **凭证展开的顺序与大小写（已修，勿回退）**：① 认证必须**早于** `RenderedRequest` 构造展开（pydantic 校验会拷贝 dict，构造后再改本地 dict 不生效 → 认证静默丢失）；② `capture_headers` 回填要按**配置里的原始大小写**匹配响应头（HTTP 头本身大小写不敏感，但输出里丢了原始拼写会让使用者对不上配置文件）。两条都属于「看起来只是顺序/大小写，实际是功能坏了」的类型。
- **「保存期语法预检 ≠ 运行期结果」（有意偏离计划）**：Python 脚本在保存时 `check_script` 只做语法把关；因为运行期会先渲染 `${变量}`（脚本正文被改写，如把 `${data_date}` 换成一个日期字面量），所以执行前必须**重新 compile**。若哪天为了「省一次编译」改成复用保存期结果，会出现「保存时报错的行号与实际执行的行号错位」或直接跑错内容。
- **不要为「净化错误信息」去改 executor 的落错逻辑**：Python 脚本运行期异常的 run.error 由 executor `traceback.format_exc()` 落库，因此通知摘要（取最后一行）可能是脚本原文行。执行器内部已提供裁剪摘要（`format_script_error`，在任务输出的错误字段里）。改 executor 落错会连带改掉所有任务类型的错误摘要与 `_error_summary` 的取行假设（已实测：改完反而更差），正确做法是在执行器侧产出可读摘要，而不是动框架。
- **测试端点失败是 200 + `ok:false`，不是 422**：HTTP 判定不通过 / 远端返回 500 / 连接超时都属于「配置合法但现实如此」，用 422 会让前端把「远端问题」显示成「表单填错」，误导使用者改配置。只有配置本身非法（如 JSON body 不是合法 JSON、凭证名未定义、脚本语法错）才 422。
- **i18n 文案里的花括号必须转义，否则整块组件不渲染（已修）**：`{'id': i}` 这类示例代码直接写进 locale，vue-i18n 编译抛 `SyntaxError: 7`，组件 setup 阶段即中断——症状是页面某块内容凭空消失、其余部分完全正常，且构建期毫无告警（`npm run build` 照过，`vue-tsc` 也看不出）。写 `{'$'}{'{'}var{'}'}` 转义；仅靠类型检查与构建看不出这类问题，改完文案必须实机打开对应页面。
- **i18n 文案里的裸 `@` 同样是语法错误（已修）**：`@` 是 vue-i18n linked-message 前缀，`me@example.com` 直接写进文案会让该消息编译抛 `SyntaxError: 10`（console 报 `{code: 10, domain: "tokenizer"}`）——症状比花括号更隐蔽：点击切换后**表单状态不更新、弹窗在约 1 秒后凭空关闭**，无 JS 异常、无构建告警。写 `me{'@'}example.com` 转义（同 `{'@all'}` 的既有写法）；排查这类「点击无效 + 弹窗自动关闭」问题先看 console 的 tokenizer 报错。
- **`.gitignore` 排除 static 会让 hatchling 静默漏打前端产物（已修）**：把 `src/flowdeck/static` 加入 `.gitignore` 后，`uv build` 照常「Successfully built」，但 whl 里 static 条目为 0，安装后 `GET /` 返回 404（SPA fallback 找不到 `index.html`）。hatchling 默认尊重 VCS ignore，生成物必须用 `[tool.hatch.build] artifacts` 显式声明才进包。排查看 `/` 404 时先数 whl 里的 static 文件，别先怀疑路由或静态 mount。

## 9. 版本与发布

当前版本 **0.2.0**（`pyproject.toml` 与 `src/flowdeck/_version.py` 保持一致）。

发版流程：

1. 后端改动验证通过（第 7 节脚本）
2. `cd frontend && npm run lint && npm run build`——产物输出 `src/flowdeck/static/`
3. **产物打入 whl**：static 目录不提交 git（`.gitignore` 排除），产物只在工作区存在；`uv build` 会将其打进 whl（ADR-7）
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

