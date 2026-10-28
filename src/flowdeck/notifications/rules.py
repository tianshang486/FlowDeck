from typing import List, Literal

from pydantic import BaseModel


class NotificationRuleSchema(BaseModel):
    """通知规则（yaml 配置与 UI 共用的 schema）。"""

    name: str
    events: List[Literal["failed", "succeeded", "timeout", "missed", "skipped", "alert"]]
    pipeline_pattern: str = ""
    """pipeline id 的正则匹配，空字符串匹配全部"""
    webhook_url: str = ""
    template: Literal["json", "wecom_text", "wecom_markdown"] = "json"
    mentioned_list: List[str] = []
    """@ 提醒的成员 userid 列表（仅 wecom 模板生效；text 用 mentioned_list，
    markdown 用 <@userid> 语法）"""
    channel: Literal["webhook", "email"] = "webhook"
    """投递渠道：webhook（企微等通用 webhook）/ email（需在设置页启用 SMTP）"""
    recipients: List[str] = []
    """email 渠道的收件人地址列表（webhook 渠道忽略）"""
    enabled: bool = True
