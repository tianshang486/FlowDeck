"""SMTP 邮件发送器（简版邮件通知渠道）。

配置门控：以 ``repository.get_smtp_config()`` 为总开关——设置页未配置或未
启用 SMTP 时，本模块对 engine 而言不可达（email 规则被跳过仅记 warning），
对运行中的 pipeline 没有任何影响。

实现约束：
- 只用标准库 ``smtplib``，不引入新依赖；
- 同步发送放到线程池（``asyncio.to_thread``），不阻塞事件循环；
- 沿用通知引擎的 fire-and-forget 约定：任何失败只记 warning。

安全说明：连接方式由 ``security`` 决定——``ssl``（465 常用，SMTP_SSL）、
``starttls``（587 常用，明文连接后升级 TLS）、``none``（不加密，仅内网
调试用）。
"""

import asyncio
import logging
import smtplib
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr

_logger = logging.getLogger(__name__)


def _send_sync(cfg: dict, recipients: list, subject: str, body: str) -> None:
    """同步 SMTP 发送；任何异常向上抛出，由调用方决定处理方式。

    正文按 HTML 发送：通知内容里的运行详情链接需要可点击（未配置站点
    基地址时模板给出相对路径并显式提示，不会渲染成错误链接）。
    """
    msg = MIMEText(body, "html", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    from_addr = cfg["from_addr"]
    msg["From"] = formataddr((str(Header("FlowDeck", "utf-8")), from_addr))
    msg["To"] = ", ".join(recipients)

    security = (cfg.get("security") or "ssl").lower()
    port = int(cfg.get("port") or (465 if security == "ssl" else 25))

    if security == "ssl":
        server = smtplib.SMTP_SSL(cfg["host"], port, timeout=15)
    else:
        server = smtplib.SMTP(cfg["host"], port, timeout=15)
    try:
        if security == "starttls":
            server.starttls()
        username = cfg.get("username") or from_addr
        password = cfg.get("password") or ""
        if password and server.has_extn("auth"):
            server.login(username, password)
        # 服务器未宣告 AUTH 扩展时跳过登录（内网中转/免认证服务器）
        server.sendmail(from_addr, recipients, msg.as_string())
    finally:
        try:
            server.quit()
        except Exception:
            pass


async def send_email(
    cfg: dict, recipients: list, subject: str, body: str
) -> None:
    """异步发送邮件（线程池执行同步 SMTP）；失败只记 warning 不外抛。"""
    try:
        await asyncio.to_thread(_send_sync, cfg, recipients, subject, body)
    except Exception:
        _logger.warning(
            "Failed to send notification email to %s", recipients, exc_info=True
        )


def send_email_sync(cfg: dict, recipients: list, subject: str, body: str) -> None:
    """同步发送（设置页「发送测试邮件」等线程池上下文直接调用）。

    异常向上抛出，由调用方转成用户可见的错误提示。
    """
    _send_sync(cfg, recipients, subject, body)
