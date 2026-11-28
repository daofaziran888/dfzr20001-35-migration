"""鲜叶采摘领域服务：登记采摘批次、关联茶园地块、计算采摘效率。

称重数据格式升级（v1 旧格式 → v2 单位显式格式）：
- v2 请求带 ``重量单位``（公斤/斤），300 斤在后端折算为 150 公斤参与校验；
- v1 旧请求仍可从旧采摘工作台提交：原文带单位（如 "300斤"）按单位折算，
  裸数字（连原单位也没记）进入「单位待核/采摘待核」，须补交原秤单；
- 同一笔物理称重（称重回执号或业务组合键相同）全系统只保留一份对下游生效的
  称重，旧格式重交不会重复计量或再次折半；
- 登记批次时把折算公斤数快照固化到记录上，已确认的历史产出迁移后不被重算。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import weights
from app.store import store

# 单批鲜叶重量上限（公斤）
MAX_WEIGHT_KG = 5000.0


class PickingService(BaseModuleService):
    MODULE = "picking"
    ENTITY = "采摘批次"
    OPERATION_TERM = "登记批次"
    LIST_FIELDS = ["采摘日期", "采摘人员", "芽叶标准", "鲜叶重量", "重量单位",
                   "单位状态", "领用状态", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["采摘日期", "采摘人员", "芽叶标准", "鲜叶重量"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记批次": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []

    # ── 登记 ──

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """采摘登记草稿。称重先解析、归并，再走通用建单流程。"""
        reading = weights.parse_picking_weight(values)
        if reading.value <= 0:
            return None, ["鲜叶重量必须大于0"]

        # 同一笔物理称重的归并键
        intake_key = weights.same_weighing_key(values)
        existing = store.get_weight_intake(intake_key)
        duplicate_warning = ""
        if existing is not None:
            # 另一台设备已为同一笔称重报过单
            if existing.get("effective"):
                eff_id = existing.get("effective_picking_id")
                return None, [
                    f"该笔称重已有生效登记（采摘记录 {eff_id}），"
                    f"重复报单不会再次计量；如需修改请改录原登记"
                ]
            if abs(float(existing.get("kg", 0)) - reading.kg) > 1e-6:
                return None, [
                    f"同一笔称重的两份报单折算重量不一致："
                    f"已报 {existing.get('display')}，本次 {reading.display}"
                ]
            duplicate_warning = (
                f"该笔称重已存在草稿（采摘记录 {existing.get('picking_id')}），"
                f"本次报单作为同笔称重的补报，不会重复计量"
            )

        # 重量上限按折算后的公斤数校验，保证 300 斤按 150 公斤参与校验
        if reading.kg > MAX_WEIGHT_KG:
            return None, [f"单批鲜叶重量不得超过{int(MAX_WEIGHT_KG)}kg（当前折算 {reading.kg}kg）"]

        # 旧格式裸数字：单位待核，仍允许建草稿，进入采摘待核
        normalized = dict(values)
        normalized["鲜叶重量"] = reading.as_legacy_text()
        normalized["重量单位"] = reading.unit if reading.unit_confirmed else weights.UNIT_PENDING
        normalized["重量格式版本"] = reading.format_version
        normalized["单位状态"] = "单位已确认" if reading.unit_confirmed else "单位待核"
        normalized["重量快照公斤"] = reading.kg
        normalized["重量快照展示"] = reading.display
        normalized["称重归并键"] = intake_key
        normalized["领用状态"] = "未领用"
        if not reading.unit_confirmed:
            normalized["待核原因"] = "旧登记只填写了数值、未记原单位，待班组补交带单位的原秤单"

        entry, errors = super().create_entry(normalized)
        if entry is None:
            return None, errors

        # 建称重台账（草稿即占键，防止两设备并发各登记一次）
        if existing is None:
            store.register_weight_intake(intake_key, {
                "key": intake_key,
                "picking_id": entry["id"],
                "receipt_no": values.get("称重回执号", ""),
                "batch_no": values.get("批次号", ""),
                "value": reading.value,
                "unit": reading.unit,
                "kg": reading.kg,
                "display": reading.display,
                "format_version": reading.format_version,
                "unit_confirmed": reading.unit_confirmed,
                "effective": False,
                "effective_picking_id": None,
                "claimed": False,
                "claimed_by": None,
                "duplicate_of": None,
            })
        else:
            # 补报记录挂到同一台账上，仅留痕，不形成第二份可计量称重
            entry["称重归并键"] = intake_key
            entry["单位状态"] = "同笔称重补报"
            existing.setdefault("duplicate_picking_ids", []).append(entry["id"])
            if duplicate_warning:
                entry["备注说明"] = (str(entry.get("备注说明") or "") + "；" + duplicate_warning).strip("；")

        store.log_event(self.MODULE, entry["id"], "weighing_registered", {
            "key": intake_key,
            "format": reading.format_version,
            "unit": reading.unit,
            "kg": reading.kg,
            "unit_confirmed": reading.unit_confirmed,
            "duplicate": bool(existing),
        })
        return entry, []

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors = []
        reading = weights.parse_picking_weight(values)
        if reading.value <= 0:
            errors.append("鲜叶重量必须大于0")
        elif reading.kg > MAX_WEIGHT_KG:
            errors.append(f"单批鲜叶重量不得超过{int(MAX_WEIGHT_KG)}kg")
        bud_spec = values.get("芽叶标准", "")
        valid_specs = ["单芽", "一芽一叶", "一芽二叶", "一芽三叶", "对夹叶"]
        if bud_spec and bud_spec not in valid_specs:
            pass  # 允许自定义标准
        # 校验关联地块
        garden_id = values.get("garden_id")
        if garden_id is not None:
            garden = store.find("tea_garden", int(garden_id))
            if garden is None:
                errors.append(f"茶园地块 {garden_id} 不存在")
            elif garden.get("status") != "已确认":
                errors.append(f"茶园地块 {garden_id} 未认证，请先认证地块")
        return errors

    def on_confirm(self, entry: dict[str, Any], action: str) -> tuple[bool, str | None]:
        """采摘批次确认（登记批次）：地块门禁 + 称重唯一生效 + 单位待核拦截。"""
        if action == "登记批次":
            gardens = store.rows("tea_garden")
            confirmed_gardens = [g for g in gardens if g.get("status") == "已确认"]
            if not confirmed_gardens:
                return False, "没有已认证的茶园地块，请先认证地块后再登记采摘批次"
            # 如果 entry 指定了 garden_id，校验地块存在且已认证
            garden_id = entry.get("garden_id")
            if garden_id is not None:
                garden = store.find("tea_garden", int(garden_id))
                if garden is None:
                    return False, f"茶园地块 {garden_id} 不存在"
                if garden.get("status") != "已确认":
                    return False, f"茶园地块 {garden_id} 未认证，不能用于采摘批次"
                entry["garden_name"] = garden.get("登记编号", str(garden_id))

            # 单位待核的旧登记不能登记批次，须先补交原秤单
            if entry.get("单位状态") == "单位待核" or entry.get("重量单位") == weights.UNIT_PENDING:
                return False, ("该登记鲜叶重量缺少原单位，已在采摘待核中挂起；"
                               "请班组补交带单位的原秤单后再登记批次")

            key = entry.get("称重归并键") or weights.same_weighing_key(entry)
            intake = store.get_weight_intake(key)
            if intake is None:
                # 兼容历史种子数据：确认时补建台账
                reading = weights.parse_picking_weight(entry)
                store.register_weight_intake(key, {
                    "key": key, "picking_id": entry["id"],
                    "receipt_no": entry.get("称重回执号", ""),
                    "batch_no": entry.get("批次号", ""),
                    "value": reading.value, "unit": reading.unit, "kg": reading.kg,
                    "display": reading.display, "format_version": reading.format_version,
                    "unit_confirmed": reading.unit_confirmed,
                    "effective": False, "effective_picking_id": None,
                    "claimed": False, "claimed_by": None,
                })
                intake = store.get_weight_intake(key)

            # 同一笔称重只允许一份生效：旧格式重交/补报不能重复计量
            if intake.get("effective") and intake.get("effective_picking_id") != entry["id"]:
                return False, (
                    f"该笔称重已由采摘记录 {intake.get('effective_picking_id')} 登记生效，"
                    f"本次登记不能重复计量；请在原登记上改录或撤回后重试"
                )

            # 登记时固化公斤快照——后续迁移不再重算这份称重
            reading = weights.parse_picking_weight(entry)
            entry["重量快照公斤"] = reading.kg
            entry["重量快照展示"] = reading.display
            entry["重量单位"] = reading.unit
            entry["重量格式版本"] = reading.format_version
            store.mark_intake_effective(key, entry["id"], {
                "kg": reading.kg,
                "unit": reading.unit,
                "display": reading.display,
                "鲜叶重量": entry.get("鲜叶重量"),
            })
            entry["领用状态"] = entry.get("领用状态") or "未领用"
            # 登记批次即把采摘节点挂到批次血缘上，供萎凋领用与追溯链使用
            batch_no = entry.get("批次号")
            if batch_no:
                store.register_lineage(str(batch_no), self.MODULE, entry["id"])
        return True, None

    # ── 单位待核补交原秤单 ──

    def supplement_unit(self, entry_id: int, weight_unit: str,
                        weight_value: Any | None = None) -> tuple[dict[str, Any] | None, str]:
        """班组补交带单位的原秤单：把单位待核的旧登记转为可领用。

        只允许作用于尚未登记批次（非已确认）的待核记录；已领用/已确认的回执
        仍然可以查询，但不会再产生新的计量。
        """
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"采摘记录 {entry_id} 不存在"
        if entry.get("status") == "已确认":
            return None, "该登记已确认，回执仍可查询，但单位补交不能改动已生效称重"
        if entry.get("单位状态") != "单位待核":
            return None, f"该登记单位状态为「{entry.get('单位状态')}」，无需补交"

        unit = weights.normalize_unit(weight_unit)
        if not unit:
            return None, f"不支持的单位「{weight_unit}」，请填写 公斤 或 斤"

        values = dict(entry)
        values["重量单位"] = unit
        if weight_value is not None and str(weight_value).strip():
            values["鲜叶重量"] = weight_value
        reading = weights.parse_picking_weight(values)
        if reading.value <= 0:
            return None, "补交的称重数值无法解析"
        if reading.kg > MAX_WEIGHT_KG:
            return None, f"折算后 {reading.kg}kg 超过单批上限 {int(MAX_WEIGHT_KG)}kg"

        key = entry.get("称重归并键") or weights.same_weighing_key(entry)
        entry["鲜叶重量"] = reading.as_legacy_text()
        entry["重量单位"] = reading.unit
        entry["重量格式版本"] = reading.format_version
        entry["单位状态"] = "单位已确认"
        entry["重量快照公斤"] = reading.kg
        entry["重量快照展示"] = reading.display
        entry.pop("待核原因", None)
        store.mark_intake_supplemented(key, {
            "kg": reading.kg, "unit": reading.unit,
            "display": reading.display, "format_version": reading.format_version,
        })
        store.log_event(self.MODULE, entry_id, "unit_supplemented", {
            "key": key, "unit": reading.unit, "kg": reading.kg,
        })
        return entry, f"原秤单单位已补交：{reading.display}，该登记现在可供萎凋领用"

    def re_record_weight(self, entry_id: int, values: dict[str, Any]
                         ) -> tuple[dict[str, Any] | None, str]:
        """旧草稿改录为新格式重量（公斤/斤显式）。

        规则：
        - 已被萎凋领用的称重拒绝任何改录，回执仍可继续查询；
        - 已登记批次（已确认）的称重拒绝改录，避免改动唯一生效称重；
        - 仅未确认、未领用的草稿可改录，改录后重新解析、折算并同步台账。
        """
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"采摘记录 {entry_id} 不存在"
        key = entry.get("称重归并键") or weights.same_weighing_key(entry)
        intake = store.get_weight_intake(key)

        if intake and intake.get("claimed"):
            return None, (
                f"该笔称重已被萎凋记录 {intake.get('claimed_by')} 领用，"
                f"回执可继续查询，但不能改录；任何新登记都不会再为该次称重增领鲜叶"
            )
        if entry.get("status") == "已确认" or (intake and intake.get("effective")):
            return None, "该笔称重已登记生效，不能直接改录；请先撤回原登记再重新办理"

        merged = dict(entry)
        if "鲜叶重量" in values:
            merged["鲜叶重量"] = values.get("鲜叶重量")
        if "重量单位" in values:
            merged["重量单位"] = values.get("重量单位")
        reading = weights.parse_picking_weight(merged)
        if reading.value <= 0:
            return None, "改录的鲜叶重量必须大于0"
        if reading.kg > MAX_WEIGHT_KG:
            return None, f"折算后 {reading.kg}kg 超过单批上限 {int(MAX_WEIGHT_KG)}kg"

        entry["鲜叶重量"] = reading.as_legacy_text()
        entry["重量单位"] = reading.unit
        entry["重量格式版本"] = reading.format_version
        entry["单位状态"] = "单位已确认" if reading.unit_confirmed else "单位待核"
        entry["重量快照公斤"] = reading.kg
        entry["重量快照展示"] = reading.display
        if reading.unit_confirmed:
            entry.pop("待核原因", None)
            store.mark_intake_supplemented(key, {
                "kg": reading.kg, "unit": reading.unit,
                "display": reading.display, "format_version": reading.format_version,
            })
        store.log_event(self.MODULE, entry_id, "re_record_weight", {
            "key": key, "unit": reading.unit, "kg": reading.kg,
        })
        return entry, f"已按新格式改录：{reading.display}"

    def weighing_status(self, entry_id: int) -> dict[str, Any] | None:
        """旧草稿改录新重量前，查询这笔称重是否已被萎凋领用。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        key = entry.get("称重归并键") or weights.same_weighing_key(entry)
        intake = store.get_weight_intake(key)
        effective_id = (intake or {}).get("effective_picking_id")
        is_effective_record = effective_id in (None, entry_id)
        return {
            "picking_id": entry_id,
            "key": key,
            "status": entry.get("status"),
            "unit_status": entry.get("单位状态"),
            "effective": bool(intake and intake.get("effective")),
            "effective_picking_id": effective_id,
            "is_effective_record": is_effective_record,
            "is_supplement": entry.get("单位状态") == "同笔称重补报",
            "claimed": bool(intake and intake.get("claimed")),
            "claimed_by": (intake or {}).get("claimed_by"),
            "kg_snapshot": entry.get("重量快照公斤"),
            "display": entry.get("重量快照展示"),
            "receipt_queryable": True,
            "message": self._weighing_message(entry, intake, is_effective_record),
        }

    @staticmethod
    def _weighing_message(entry: dict[str, Any], intake: dict[str, Any] | None,
                          is_effective_record: bool) -> str:
        if intake and intake.get("claimed"):
            return (f"该笔称重已被萎凋记录 {intake.get('claimed_by')} 领用，"
                    f"回执可继续查询；任何新登记都不会再为该次称重增领鲜叶")
        if not is_effective_record and intake and intake.get("effective"):
            eff = intake.get("effective_picking_id")
            return (f"本记录是同笔称重的补报，未对下游生效；生效称重为采摘记录 {eff}，"
                    f"萎凋待办与领用都以该记录为准，本记录仅留痕可查")
        if intake and intake.get("effective"):
            return "该笔称重已登记生效，萎凋工位可在待办中领用，尚未领用"
        if entry.get("单位状态") == "单位待核":
            return "单位待核：补交带单位的原秤单后才可供萎凋领用"
        return "该笔称重尚未登记批次，暂不在萎凋待办领用范围"

    # ── 萎凋待办：可领用鲜叶清单 ──

    def list_claimable_leaves(self) -> list[dict[str, Any]]:
        """萎凋工位的待办领用鲜叶：已登记生效、单位已确认、尚未领用的称重。"""
        result = []
        for intake in store.list_weight_intakes():
            if not intake.get("effective"):
                continue
            if not intake.get("unit_confirmed"):
                continue
            if intake.get("claimed"):
                continue
            # 生效的可能是补报记录而非首条草稿，以 effective_picking_id 为准
            picking_id = int(intake.get("effective_picking_id")
                             or intake.get("picking_id", 0))
            picking = store.find(self.MODULE, picking_id)
            if picking is None or picking.get("status") != "已确认":
                continue
            result.append({
                "picking_id": picking["id"],
                "登记编号": picking.get("登记编号"),
                "批次号": picking.get("批次号"),
                "采摘日期": picking.get("采摘日期"),
                "采摘人员": picking.get("采摘人员"),
                "kg": intake.get("kg"),
                "display": intake.get("display"),
                "称重回执号": intake.get("receipt_no"),
                "重量格式版本": intake.get("format_version"),
            })
        return result

    def list_pending_unit_checks(self) -> list[dict[str, Any]]:
        """采摘待核：旧登记只填了数值、单位缺失的草稿。"""
        rows = store.rows(self.MODULE)
        return [dict(r) for r in rows if r.get("单位状态") == "单位待核"]

    def get_picking_by_date(self, date_str: str) -> list[dict[str, Any]]:
        """按日期获取采摘批次。"""
        rows = store.rows(self.MODULE)
        return [r for r in rows if str(r.get("采摘日期", "")) == date_str and r.get("status") == "已确认"]

    def get_picking_by_garden(self, garden_id: int) -> list[dict[str, Any]]:
        """获取关联到指定地块的采摘批次。"""
        rows = store.rows(self.MODULE)
        return [r for r in rows if r.get("garden_id") == garden_id and r.get("status") == "已确认"]
