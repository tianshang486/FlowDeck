"""notifications 路由：通知规则 CRUD（存 DB，即时生效；email 渠道设置页门控）。"""

import json
import re
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException

from flowdeck.database import repository
from flowdeck.notifications import notification_manager
from flowdeck.notifications.rules import NotificationRuleSchema

router = APIRouter(prefix="/notifications", tags=["Notifications"])

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _find_rule(rule_id: int):
    for rule in repository.list_rules_db():
        if rule.id == rule_id:
            return rule
    return None


def _serialize_rule(rule) -> Dict[str, Any]:
    return {
        "id": rule.id,
        "name": rule.name,
        "events": json.loads(rule.events) if rule.events else [],
        "pipeline_pattern": rule.pipeline_pattern or "",
        "webhook_url": rule.webhook_url or "",
        "template": rule.template or "json",
        "mentioned_list": json.loads(rule.mentioned_list) if rule.mentioned_list else [],
        "channel": getattr(rule, "channel", None) or "webhook",
        "recipients": (
            json.loads(rule.recipients) if getattr(rule, "recipients", None) else []
        ),
        "enabled": bool(rule.enabled),
        "source": rule.source or "ui",
    }


def _validate_channel(rule: NotificationRuleSchema) -> None:
    """渠道校验：email 必须先在设置页启用 SMTP（总开关门控）且带收件人。"""
    if rule.channel == "email":
        if repository.get_smtp_config() is None:
            raise HTTPException(
                status_code=422,
                detail="邮件渠道未启用：请先在设置页配置并启用 SMTP，再创建邮件通知规则",
            )
        bad = [r for r in (rule.recipients or []) if not _EMAIL_RE.fullmatch(r.strip())]
        if bad:
            raise HTTPException(
                status_code=422, detail=f"收件人地址格式不正确：{', '.join(bad)}"
            )
        if not [r for r in (rule.recipients or []) if r.strip()]:
            raise HTTPException(status_code=422, detail="邮件规则至少填写一个收件人")
    elif not (rule.webhook_url or "").strip():
        raise HTTPException(status_code=422, detail="webhook 渠道必须填写 webhook 地址")


@router.get("")
def list_rules():
    return {"rules": notification_manager.list_rules()}


@router.post("")
def create_rule(rule: NotificationRuleSchema):
    _validate_channel(rule)
    return _serialize_rule(repository.create_rule(rule))


@router.put("/{rule_id}")
def update_rule(rule_id: int, rule: NotificationRuleSchema):
    existing = _find_rule(rule_id)
    if existing is None:
        raise HTTPException(
            status_code=404, detail=f"通知规则 {rule_id} 不存在"
        )
    _validate_channel(rule)
    return _serialize_rule(repository.update_rule(rule_id, rule))


@router.delete("/{rule_id}")
def delete_rule(rule_id: int):
    existing = _find_rule(rule_id)
    if existing is None:
        raise HTTPException(
            status_code=404, detail=f"通知规则 {rule_id} 不存在"
        )
    repository.delete_rule(rule_id)
    return {"ok": True}
