"""webhooks 路由：企业微信群机器人注册表 CRUD + webhooks.yaml 导入。

注册表只是「逻辑名 → 地址」的可选字典：通知规则、任务结果直发等
用 webhook 的地方可以按名选择，也保留手动粘贴地址的原有方式。
"""

import re
from typing import Any, Dict, Optional

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from flowdeck.database import repository

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])

_WEBHOOK_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)


class WebhookRobotInput(BaseModel):
    name: str
    url: str
    note: str = ""


def _serialize_robot(robot) -> Dict[str, Any]:
    return {
        "id": robot.id,
        "name": robot.name,
        "url": robot.url,
        "note": robot.note or "",
    }


def _validate(name: str, url: str) -> None:
    if not name.strip():
        raise HTTPException(status_code=422, detail="机器人名称不能为空")
    if not _WEBHOOK_URL_RE.fullmatch(url.strip()):
        raise HTTPException(status_code=422, detail="webhook 地址必须以 http:// 或 https:// 开头")


@router.get("")
def list_robots():
    return {"robots": [_serialize_robot(r) for r in repository.list_robots()]}


@router.post("")
def create_robot(robot: WebhookRobotInput):
    _validate(robot.name, robot.url)
    if repository.get_robot_by_name(robot.name.strip()) is not None:
        raise HTTPException(status_code=422, detail=f"机器人「{robot.name.strip()}」已存在")
    created, _ = repository.upsert_robot(robot.name.strip(), robot.url.strip(), robot.note.strip())
    return _serialize_robot(created)


@router.put("/{robot_id}")
def update_robot(robot_id: int, robot: WebhookRobotInput):
    _validate(robot.name, robot.url)
    name = robot.name.strip()
    existing = next((r for r in repository.list_robots() if r.id == robot_id), None)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"机器人 {robot_id} 不存在")
    same_name = repository.get_robot_by_name(name)
    if same_name is not None and same_name.id != robot_id:
        raise HTTPException(status_code=422, detail=f"机器人「{name}」已存在")
    updated = repository.update_robot(robot_id, name, robot.url.strip(), robot.note.strip())
    return _serialize_robot(updated)


@router.delete("/{robot_id}")
def delete_robot(robot_id: int):
    if not repository.delete_robot(robot_id):
        raise HTTPException(status_code=404, detail=f"机器人 {robot_id} 不存在")
    return {"ok": True}


@router.post("/import")
def import_robots(body: Dict[str, str]):
    """导入 webhooks.yaml 文本（群名 + token/完整 URL），按名 upsert。

    兼容两种值：完整 URL 原样保存；纯 token（uuid 形态）拼成企微标准地址。
    """
    text = (body.get("yaml") or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="导入内容不能为空")

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=422, detail=f"YAML 解析失败：{exc}") from exc

    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="YAML 顶层必须是「群名: token/URL」映射")

    imported: Dict[str, Any] = {"created": [], "updated": [], "skipped": []}
    for name, value in data.items():
        if isinstance(value, dict):
            value = value.get("token") or value.get("url") or ""
        value = str(value or "").strip()
        name = str(name).strip().rstrip(":")
        if not name or not value:
            imported["skipped"].append(name or "(空名)")
            continue
        if not value.startswith("http"):
            value = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={value}"
        if not _WEBHOOK_URL_RE.fullmatch(value):
            imported["skipped"].append(name)
            continue
        _, created = repository.upsert_robot(name, value)
        (imported["created"] if created else imported["updated"]).append(name)

    imported["created_count"] = len(imported["created"])
    imported["updated_count"] = len(imported["updated"])
    return imported
