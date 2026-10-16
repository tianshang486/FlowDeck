"""notifications 路由：通知规则 CRUD（yaml 规则只读保护）。"""

import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException

from flowdeck.database import repository
from flowdeck.notifications import notification_manager
from flowdeck.notifications.rules import NotificationRuleSchema

router = APIRouter(prefix="/notifications", tags=["Notifications"])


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
        "webhook_url": rule.webhook_url,
        "template": rule.template or "json",
        "mentioned_list": json.loads(rule.mentioned_list) if rule.mentioned_list else [],
        "enabled": bool(rule.enabled),
        "source": rule.source or "ui",
    }


@router.get("")
def list_rules():
    return {"rules": notification_manager.list_rules()}


@router.post("")
def create_rule(rule: NotificationRuleSchema):
    return _serialize_rule(repository.create_rule(rule))


@router.put("/{rule_id}")
def update_rule(rule_id: int, rule: NotificationRuleSchema):
    existing = _find_rule(rule_id)
    if existing is None:
        raise HTTPException(
            status_code=404, detail=f"通知规则 {rule_id} 不存在"
        )
    if (existing.source or "ui") != "ui":
        raise HTTPException(
            status_code=400,
            detail="YAML 规则不允许通过 API 修改，请在配置文件中调整",
        )
    return _serialize_rule(repository.update_rule(rule_id, rule))


@router.delete("/{rule_id}")
def delete_rule(rule_id: int):
    existing = _find_rule(rule_id)
    if existing is None:
        raise HTTPException(
            status_code=404, detail=f"通知规则 {rule_id} 不存在"
        )
    if (existing.source or "ui") != "ui":
        raise HTTPException(
            status_code=400,
            detail="YAML 规则不允许通过 API 删除，请在配置文件中调整",
        )
    repository.delete_rule(rule_id)
    return {"ok": True}
