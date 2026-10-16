"""FlowDeck demo 应用 —— 框架自测载体 / 用户接入模板参考。

============================================================
接入说明（把本文件当模板用）：
1. 复制本文件到你的项目（如 app.py），改任务函数与
   register_pipeline(...) 配置即可，无需其他样板代码；
2. 启动：python app.py（本文件为 python example/demo_app.py）；
3. 启动后访问 http://127.0.0.1:8655 （API 文档见 /docs）。

本 demo 覆盖的接入模式（与真实项目 plombery 用法一致）：
- 模块顶层定义 @task 任务（async / sync 均可）；
- 顶层 register_pipeline(...) 注册（含 CronTrigger / IntervalTrigger / 无触发器纯手动）；
- 带 pydantic params 的 pipeline（手动运行可传参）；
- 多任务链式编排（上游输出自动流向下游第一个位置参数）；
- FlowDeck 扩展参数 register_pipeline(..., timeout_seconds=N)（超时判定见 demo_timeout）。

共 5 个示例 pipeline：
  demo_heartbeat  每 30 秒心跳巡检（多级别日志 + 随机指标）
  demo_report     每天 08:00 模拟报表（pydantic 参数，可手动带参运行）
  demo_etl        抽取→转换→加载 三任务链（纯手动，输出数据可查）
  demo_flaky      约 50% 概率失败（失败告警 / 重试演示）
  demo_timeout    内部 sleep 60 秒 + 超时 1 秒（超时中断演示）
"""

from datetime import datetime
from random import random, randint
from time import sleep

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from pydantic import BaseModel, Field

from flowdeck import Trigger, get_logger, register_pipeline, task


# ---------------------------------------------------------------------------
# 1. demo_heartbeat：IntervalTrigger 定时心跳，演示多级别日志与输出数据
# ---------------------------------------------------------------------------


@task
async def demo_heartbeat():
    """心跳巡检：采集一项随机指标并写多级别日志"""
    logger = get_logger()
    logger.info("心跳巡检开始：采集系统指标")
    value = randint(1, 100)
    if value > 80:
        logger.warning("指标偏高（value=%d），超过阈值 80，请关注", value)
    else:
        logger.info("指标正常（value=%d）", value)
    logger.info("心跳巡检完成")
    return {"time": datetime.now().isoformat(), "value": value}


register_pipeline(
    id="demo_heartbeat",
    description="心跳巡检：每 30 秒采集一次随机指标（演示 IntervalTrigger、多级别日志与任务输出）",
    tasks=[demo_heartbeat],
    triggers=[
        Trigger(
            id="every_30s",
            name="每30秒",
            schedule=IntervalTrigger(seconds=30),
        )
    ],
)


# ---------------------------------------------------------------------------
# 2. demo_report：CronTrigger 每天 08:00，演示 pydantic params 手动带参运行
# ---------------------------------------------------------------------------


class ReportParams(BaseModel):
    """报表参数：定时运行用默认值，手动运行可在 UI/API 覆盖"""

    days: int = Field(7, ge=1, le=90, description="统计最近多少天")
    include_charts: bool = Field(True, description="是否包含图表数据")


@task
def demo_report(params: ReportParams):
    """模拟报表生成：按参数天数汇总随机销售数据"""
    logger = get_logger()
    logger.info("开始生成报表：统计最近 %d 天（含图表：%s）", params.days, params.include_charts)
    rows = [
        {"date": f"D-{params.days - i}", "amount": randint(100, 1000)}
        for i in range(params.days)
    ]
    total = sum(row["amount"] for row in rows)
    logger.info("报表生成完成：%d 天，总金额 %d", params.days, total)
    return {
        "days": params.days,
        "include_charts": params.include_charts,
        "rows": rows,
        "total": total,
    }


register_pipeline(
    id="demo_report",
    description="模拟报表任务：每天 08:00 定时生成销售日报（演示 CronTrigger 与 pydantic 参数校验，支持手动带参运行）",
    tasks=[demo_report],
    params=ReportParams,
    triggers=[
        Trigger(
            id="daily_8am",
            name="每天8点",
            schedule=CronTrigger(minute=0, hour=8),
        )
    ],
)


# ---------------------------------------------------------------------------
# 3. demo_etl：三任务链式编排（fetch → transform → load），纯手动触发
#    上游任务的返回值自动作为下游任务第一个位置参数传入
# ---------------------------------------------------------------------------


@task
async def demo_etl_fetch():
    """抽取：模拟从数据源拉取原始订单"""
    logger = get_logger()
    logger.info("开始抽取原始订单数据")
    rows = [
        {"order_id": f"SO{i:04d}", "amount": randint(10, 500)}
        for i in range(randint(5, 10))
    ]
    logger.info("抽取完成，共 %d 条订单", len(rows))
    return rows


@task
def demo_etl_transform(rows):
    """转换：清洗上游抽取的订单并汇总金额"""
    logger = get_logger()
    logger.info("开始转换：上游输入 %d 条订单", len(rows))
    result = {
        "rows": rows,
        "count": len(rows),
        "total": sum(row["amount"] for row in rows),
    }
    logger.info("转换完成：共 %d 条，总金额 %d", result["count"], result["total"])
    return result


@task
def demo_etl_load(transformed):
    """加载：将转换结果落库（模拟写入数据仓库）"""
    logger = get_logger()
    logger.info("开始加载 %d 条订单到数据仓库", transformed["count"])
    loaded = {
        "loaded": transformed["count"],
        "total_amount": transformed["total"],
        "order_ids": [row["order_id"] for row in transformed["rows"]],
    }
    logger.info("加载完成：%d 条，总金额 %d", loaded["loaded"], loaded["total_amount"])
    return loaded


_demo_etl = register_pipeline(
    id="demo_etl",
    description="模拟 ETL 链路：抽取→转换→加载（演示多任务编排与上游输出流向下游，纯手动触发）",
    tasks=[demo_etl_fetch, demo_etl_transform, demo_etl_load],
    timeout_seconds=30,  # FlowDeck 扩展参数（plombery 无此概念）
)


# ---------------------------------------------------------------------------
# 4. demo_flaky：约 50% 概率抛异常，用于失败告警 / 重试演示
# ---------------------------------------------------------------------------


@task
async def demo_flaky():
    """不稳定任务：约 50% 概率失败（演示失败告警与重试）"""
    logger = get_logger()
    dice = random()
    logger.info("掷骰子：%0.2f（小于 0.5 视为失败）", dice)
    if dice < 0.5:
        raise RuntimeError(f"演示失败：随机数 {dice:.2f} 命中 50% 失败概率")
    logger.info("本次运行成功")
    return {"dice": round(dice, 2), "ok": True}


register_pipeline(
    id="demo_flaky",
    description="不稳定任务：约 50% 概率抛异常（演示失败告警通知与手动重试，纯手动触发）",
    tasks=[demo_flaky],
)


# ---------------------------------------------------------------------------
# 5. demo_timeout：内部 sleep 60 秒，pipeline 级超时 1 秒，演示超时中断
# ---------------------------------------------------------------------------


@task
def demo_timeout():
    """模拟慢任务：内部 sleep 60 秒，将被 pipeline 超时中断"""
    logger = get_logger()
    logger.info("慢任务开始：内部 sleep 60 秒（pipeline 超时 1 秒，预期被中断）")
    sleep(60)
    logger.info("慢任务结束")  # 正常情况下执行不到这里
    return {"done": True}


_demo_timeout = register_pipeline(
    id="demo_timeout",
    description="超时演示：任务内部 sleep 60 秒，pipeline 设 timeout_seconds=1（超时被中断并标记失败，纯手动触发）",
    tasks=[demo_timeout],
    timeout_seconds=1,  # 单次运行超过 1 秒即超时失败
)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "flowdeck:get_app",
        host="127.0.0.1",
        port=8655,
        factory=True,
    )
