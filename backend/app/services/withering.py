"""萎凋工序领域服务：记录萎凋过程，计算失水率与重量变化，校验上游采摘。

升级要点：
- 萎凋工位从「与采摘称重回执关联的待办」领用鲜叶（见
  ``PickingService.list_claimable_leaves``），同一笔称重只能被领用一次；
- 投入鲜叶重量取采摘登记时固化的公斤快照，迁移不会静默重算历史产出；
- 单位待核的采摘登记不会出现在待办里，领用接口也会拒绝。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import weights
from app.store import store


class WitheringService(BaseModuleService):
    MODULE = "withering"
    ENTITY = "萎凋记录"
    OPERATION_TERM = "记录萎凋"
    LIST_FIELDS = ["摊晾厚度", "翻动次数", "失水率", "萎凋时长", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["摊晾厚度", "萎凋时长", "失水率"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"记录萎凋": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors = []
        thickness = store.parse_weight(values.get("摊晾厚度", "0"))
        if thickness <= 0:
            errors.append("摊晾厚度必须大于0")
        water_loss = store.parse_weight(values.get("失水率", "0"))
        if water_loss <= 0 or water_loss > 80:
            errors.append("失水率应在1-80%之间")
        duration = store.parse_weight(values.get("萎凋时长", "0"))
        if duration <= 0:
            errors.append("萎凋时长必须大于0")
        # 上游工序校验
        upstream_module = values.get("上游工序")
        upstream_id = values.get("上游记录ID")
        if upstream_module and upstream_id is not None:
            upstream = store.find(upstream_module, int(upstream_id))
            if upstream is None:
                errors.append(f"上游记录 {upstream_module}/{upstream_id} 不存在")
            elif upstream.get("status") != "已确认":
                errors.append(f"上游记录 {upstream_module}/{upstream_id} 未确认，不能进行萎凋")
            elif upstream_module == "picking":
                # 单位待核的鲜叶不能进入萎凋
                if upstream.get("单位状态") == "单位待核" or \
                        upstream.get("重量单位") == weights.UNIT_PENDING:
                    errors.append(
                        f"采摘记录 {upstream_id} 的鲜叶称重单位待核，"
                        f"需补交带单位的原秤单后才能领用"
                    )
        return errors

    def claim_fresh_leaves(self, picking_id: int,
                           values: dict[str, Any] | None = None
                           ) -> tuple[dict[str, Any] | None, str]:
        """从萎凋待办领用一笔鲜叶，生成萎凋草稿并占住该笔称重。

        成功后该笔称重 ``claimed=True``，其它萎凋记录不能再次领用。
        """
        picking = store.find("picking", int(picking_id))
        if picking is None:
            return None, f"采摘记录 {picking_id} 不存在"
        if picking.get("status") != "已确认":
            return None, f"采摘记录 {picking_id} 尚未登记批次，不在萎凋待办领用范围"
        if picking.get("单位状态") == "单位待核":
            return None, "该笔鲜叶单位待核，需班组补交带单位的原秤单后才能领用"

        key = picking.get("称重归并键") or weights.same_weighing_key(picking)
        intake = store.get_weight_intake(key)
        if intake is None:
            return None, "该采摘登记没有关联的称重回执，无法领用"
        if not intake.get("effective"):
            return None, "该笔称重尚未登记批次，不在萎凋待办领用范围"
        if not intake.get("unit_confirmed"):
            return None, "该笔鲜叶单位待核，需班组补交带单位的原秤单后才能领用"
        if intake.get("claimed"):
            # 同笔称重的另一份草稿/补报也会被这里挡住，不会再增领一次
            return None, (
                f"该笔鲜叶已被萎凋记录 {intake.get('claimed_by')} 领用，"
                f"不能为该次称重重复增领"
            )
        # 以台账登记的生效采摘记录为准（补报记录可能先于旧草稿登记）
        effective_picking_id = int(intake.get("effective_picking_id")
                                   or intake.get("picking_id", picking_id))
        effective_picking = store.find("picking", effective_picking_id)
        if effective_picking is None:
            return None, "称重回执指向的生效采摘记录不存在"

        # 先建萎凋草稿，再用其 id 占住称重台账
        create_values = dict(values or {})
        create_values.setdefault("上游工序", "picking")
        create_values["上游记录ID"] = effective_picking_id
        create_values.setdefault("批次号", effective_picking.get("批次号"))
        canonical = weights.canonical_kg(effective_picking)
        create_values["鲜叶重量"] = str(canonical)
        create_values["领用称重公斤"] = canonical
        create_values["称重回执号"] = intake.get("receipt_no")
        entry, errors = self.create_entry(create_values)
        if entry is None:
            return None, "；".join(errors)

        claimed, claim_msg = store.claim_intake(key, int(entry["id"]))
        if claimed is None:
            # 台账拒绝领用：回滚刚建的草稿
            store.rows(self.MODULE).remove(entry)
            return None, claim_msg

        entry["领用状态"] = "已领用"
        entry["领用采摘ID"] = effective_picking_id
        entry["称重回执号"] = intake.get("receipt_no")
        effective_picking["领用状态"] = "已领用"
        effective_picking["领用萎凋ID"] = entry["id"]
        batch_no = entry.get("批次号")
        if batch_no:
            # 确保采摘节点先在血缘上，再挂萎凋节点，追溯链与产出计算才能闭环
            store.register_lineage(str(batch_no), "picking", effective_picking_id)
            store.register_lineage(str(batch_no), self.MODULE, int(entry["id"]))
        store.log_event(self.MODULE, entry["id"], "claim_leaves", {
            "picking_id": effective_picking_id, "key": key, "kg": claimed.get("kg"),
        })
        return entry, (
            f"已领用采摘记录 {effective_picking_id} 的鲜叶 {claimed.get('display')}，"
            f"萎凋草稿 {entry['id']} 已生成"
        )

    def on_confirm(self, entry: dict[str, Any], action: str) -> tuple[bool, str | None]:
        """萎凋确认后计算重量变化，并确保对应鲜叶称重已被本记录领用。"""
        if action == "记录萎凋":
            # 若草稿是直接带 上游记录ID 创建、没走 claim 流程，这里补做一次性领用
            upstream_id = entry.get("上游记录ID")
            if entry.get("上游工序") == "picking" and upstream_id is not None \
                    and entry.get("领用状态") != "已领用":
                picking = store.find("picking", int(upstream_id))
                if picking is not None:
                    key = picking.get("称重归并键") or weights.same_weighing_key(picking)
                    intake = store.get_weight_intake(key)
                    if intake and intake.get("claimed") and \
                            intake.get("claimed_by") != entry["id"]:
                        return False, (
                            f"该笔鲜叶已被萎凋记录 {intake.get('claimed_by')} 领用，"
                            f"本记录不能再次计量"
                        )
                    claimed, claim_msg = store.claim_intake(key, int(entry["id"]))
                    if claimed is None:
                        return False, claim_msg
                    entry["领用状态"] = "已领用"
                    entry["领用采摘ID"] = upstream_id
                    entry["鲜叶重量"] = str(claimed["kg"])
                    entry["领用称重公斤"] = claimed["kg"]
                    picking["领用状态"] = "已领用"
                    picking["领用萎凋ID"] = entry["id"]
                    if entry.get("批次号"):
                        store.register_lineage(str(entry["批次号"]), self.MODULE,
                                                int(entry["id"]))

            batch_no = entry.get("批次号", "")
            # 投入重量优先取血缘中采摘节点的公斤快照；找不到节点时直接回上游记录取
            raw_weight = None
            if batch_no:
                lineage = store.get_lineage(batch_no)
                for node in lineage:
                    if node["module"] == "picking":
                        # 用登记时固化的公斤快照，不重新解析旧文本，避免静默重算
                        raw_weight = weights.canonical_kg(node.get("data", {}))
                        break
            if raw_weight is None and entry.get("上游工序") == "picking" \
                    and entry.get("上游记录ID") is not None:
                upstream = store.find("picking", int(entry["上游记录ID"]))
                if upstream is not None:
                    raw_weight = weights.canonical_kg(upstream)
            if raw_weight is not None:
                loss_rate = store.parse_weight(entry.get("失水率", "0")) / 100.0
                entry["产出重量"] = round(raw_weight * (1.0 - loss_rate), 3)
                entry["投入鲜叶公斤"] = raw_weight
        return True, None

    def calc_weight_after_loss(self, input_weight: float, loss_rate: float) -> float:
        """根据投入重量和失水率计算萎凋后重量。"""
        return round(input_weight * (1.0 - loss_rate / 100.0), 3)

    def get_downstream_steps(self, entry_id: int) -> list[dict[str, Any]]:
        """获取当前萎凋记录后的下游工序（杀青、揉捻、发酵、干燥等）。"""
        batch_no = None
        for row in store.rows(self.MODULE):
            if row["id"] == entry_id:
                batch_no = row.get("批次号")
                break
        if not batch_no:
            return []
        result = []
        lineage = store.get_lineage(batch_no)
        downstream_modules = ["fixing", "rolling", "fermentation", "drying", "grading",
                              "blending", "packing", "trace_code", "shipment"]
        for node in lineage:
            if node["module"] in downstream_modules:
                row = store.find(node["module"], node["entry_id"])
                if row:
                    result.append({"module": node["module"], "entry_id": node["entry_id"],
                                   "status": row.get("status", ""), "data": dict(row)})
        return result
