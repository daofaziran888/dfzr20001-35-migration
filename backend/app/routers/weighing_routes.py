"""鲜叶称重升级相关路由：萎凋待办领用、单位待核补交、称重状态查询。

业务判断全部在领域服务内完成，路由层只做参数解包与 HTTP 状态映射。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import service_for
from app.services.picking import PickingService
from app.services.withering import WitheringService

router = APIRouter(prefix="/api/weighing", tags=["鲜叶称重"])


class SupplementUnitPayload(BaseModel):
    weight_unit: str
    weight_value: str | None = None


class ReRecordWeightPayload(BaseModel):
    鲜叶重量: str
    重量单位: str | None = None


class ClaimPayload(BaseModel):
    values: dict[str, Any] = {}


@router.get("/claimable")
def list_claimable() -> dict[str, Any]:
    """萎凋工位待办：可领用的已生效鲜叶称重（单位已确认、尚未领用）。"""
    svc = service_for("picking")
    assert isinstance(svc, PickingService)
    return {"ok": True, "items": svc.list_claimable_leaves()}


@router.get("/pending-unit-checks")
def list_pending_unit_checks() -> dict[str, Any]:
    """采摘待核：缺单位的旧登记草稿，等班组补交原秤单。"""
    svc = service_for("picking")
    assert isinstance(svc, PickingService)
    return {"ok": True, "items": svc.list_pending_unit_checks()}


@router.post("/withering/claim/{picking_id}")
def claim_leaves(picking_id: int, payload: ClaimPayload | None = None) -> dict[str, Any]:
    """萎凋工位从待办领用一笔鲜叶，生成萎凋草稿并占住称重。"""
    svc = service_for("withering")
    assert isinstance(svc, WitheringService)
    values = payload.values if payload else {}
    entry, message = svc.claim_fresh_leaves(picking_id, values)
    if entry is None:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message, "entry": entry}


@router.post("/picking/{entry_id}/supplement-unit")
def supplement_unit(entry_id: int, payload: SupplementUnitPayload) -> dict[str, Any]:
    """班组补交带单位的原秤单，解除单位待核。"""
    svc = service_for("picking")
    assert isinstance(svc, PickingService)
    entry, message = svc.supplement_unit(
        entry_id, payload.weight_unit, payload.weight_value)
    if entry is None:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message, "entry": entry}


@router.post("/picking/{entry_id}/re-record-weight")
def re_record_weight(entry_id: int, payload: ReRecordWeightPayload) -> dict[str, Any]:
    """旧草稿改录为新格式重量；已领用/已生效的称重拒绝改录。"""
    svc = service_for("picking")
    assert isinstance(svc, PickingService)
    entry, message = svc.re_record_weight(entry_id, payload.model_dump())
    if entry is None:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message, "entry": entry}


@router.get("/picking/{entry_id}/status")
def weighing_status(entry_id: int) -> dict[str, Any]:
    """查询某笔采摘称重的生效/领用状态（改录重量前的核对依据）。"""
    svc = service_for("picking")
    assert isinstance(svc, PickingService)
    status = svc.weighing_status(entry_id)
    if status is None:
        raise HTTPException(status_code=404, detail=f"采摘记录 {entry_id} 不存在")
    return {"ok": True, "detail": status}
