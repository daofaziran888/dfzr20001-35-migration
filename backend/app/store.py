"""内存数据仓库：支持批次血缘、事件日志、状态冻结与幂等校验。

真实项目里这里会换成数据库访问层；当前实现只依赖标准库，保证克隆下来就能起。
"""
from __future__ import annotations

import copy
import time
from typing import Any

from app.seed import SEED_ROWS


class Store:
    def __init__(self) -> None:
        self._tables: dict[str, list[dict[str, Any]]] = {
            name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()
        }
        # 批次号 -> 跨模块记录引用列表，每项 {"module": str, "entry_id": int}
        self._lineage: dict[str, list[dict[str, Any]]] = {}
        # 事件日志：每项 {"ts": float, "module": str, "entry_id": int, "action": str, "detail": dict}
        self._events: list[dict[str, Any]] = []
        # 幂等请求缓存：request_id -> 上次执行结果
        self._idempotency: dict[str, dict[str, Any]] = {}
        # 冻结标记：被不合格处置关联的记录 id -> True
        self._frozen: dict[tuple[str, int], str] = {}
        # 鲜叶称重台账：同一笔物理称重（归并键）只允许一份对下游生效的称重
        # key 见 app.services.weights.same_weighing_key
        self._weight_intakes: dict[str, dict[str, Any]] = {}
        # 初始化建种子血缘索引
        self._build_lineage_from_seed()

    # ── 表操作 ──

    def module_names(self) -> list[str]:
        return sorted(self._tables)

    def rows(self, module: str) -> list[dict[str, Any]]:
        return self._tables.setdefault(module, [])

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        for row in self.rows(module):
            if int(row.get("id", 0)) == entry_id:
                return row
        return None

    def reset(self) -> None:
        """恢复到种子初始状态（测试隔离用）。"""
        from app.seed import SEED_ROWS
        self._tables = {
            name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()
        }
        self._lineage = {}
        self._events = []
        self._idempotency = {}
        self._frozen = {}
        self._weight_intakes = {}
        self._build_lineage_from_seed()

    # ── 概览 ──

    def overview(self) -> dict[str, object]:
        modules: list[dict[str, object]] = []
        for name in self.module_names():
            rows = self.rows(name)
            modules.append({
                "name": name,
                "created": len(rows),
                "pending": sum(1 for row in rows if row.get("pending")),
                "abnormal": sum(1 for row in rows if row.get("abnormal")),
                "frozen": sum(1 for row in rows if row.get("frozen")),
            })
        cards = [
            {"label": "业务模块", "value": len(modules)},
            {"label": "今日新增", "value": sum(int(item["created"]) for item in modules)},
            {"label": "待处理", "value": sum(int(item["pending"]) for item in modules)},
            {"label": "异常量", "value": sum(int(item["abnormal"]) for item in modules)},
            {"label": "冻结数", "value": sum(int(item["frozen"]) for item in modules)},
        ]
        return {"cards": cards, "modules": modules}

    # ── 事件日志 ──

    def log_event(self, module: str, entry_id: int, action: str, detail: dict[str, Any] | None = None) -> None:
        self._events.append({
            "ts": time.time(),
            "module": module,
            "entry_id": entry_id,
            "action": action,
            "detail": detail or {},
        })

    def get_events(self, module: str | None = None, entry_id: int | None = None) -> list[dict[str, Any]]:
        result = self._events
        if module:
            result = [e for e in result if e["module"] == module]
        if entry_id is not None:
            result = [e for e in result if e["entry_id"] == entry_id]
        return result

    # ── 批次血缘 ──

    def register_lineage(self, batch_no: str, module: str, entry_id: int) -> None:
        if batch_no not in self._lineage:
            self._lineage[batch_no] = []
        # 避免重复注册
        if not any(e["module"] == module and e["entry_id"] == entry_id for e in self._lineage[batch_no]):
            self._lineage[batch_no].append({"module": module, "entry_id": entry_id})

    def get_lineage(self, batch_no: str) -> list[dict[str, Any]]:
        """返回批次的完整血缘链，包含每条记录的当前数据。"""
        entries = self._lineage.get(batch_no, [])
        result = []
        for entry in entries:
            row = self.find(entry["module"], entry["entry_id"])
            if row:
                result.append({
                    "module": entry["module"],
                    "entry_id": entry["entry_id"],
                    "data": dict(row),
                })
        return result

    def get_batch_lineage_nodes(self, batch_no: str) -> list[dict[str, Any]]:
        """返回批次血缘链中所有原始记录引用（不含当前数据副本）。"""
        return [dict(e) for e in self._lineage.get(batch_no, [])]

    # ── 幂等 ──

    def check_idempotent(self, request_id: str) -> dict[str, Any] | None:
        return self._idempotency.get(request_id)

    def record_idempotent(self, request_id: str, result: dict[str, Any]) -> None:
        self._idempotency[request_id] = dict(result)

    # ── 冻结 ──

    def freeze_entry(self, module: str, entry_id: int, reason: str) -> bool:
        row = self.find(module, entry_id)
        if row is None:
            return False
        row["frozen"] = True
        row["freeze_reason"] = reason
        self._frozen[(module, entry_id)] = reason
        return True

    def is_frozen(self, module: str, entry_id: int) -> bool:
        return self._frozen.get((module, entry_id)) is not None

    def get_frozen_reason(self, module: str, entry_id: int) -> str | None:
        return self._frozen.get((module, entry_id))

    # ── 鲜叶称重台账 ──

    def register_weight_intake(self, key: str, intake: dict[str, Any]) -> None:
        """登记一笔称重台账（草稿登记时即占住归并键）。"""
        self._weight_intakes[key] = intake

    def get_weight_intake(self, key: str) -> dict[str, Any] | None:
        return self._weight_intakes.get(key)

    def list_weight_intakes(self) -> list[dict[str, Any]]:
        return list(self._weight_intakes.values())

    def find_intake_by_picking(self, picking_id: int) -> dict[str, Any] | None:
        """按采摘记录 id 反查称重台账。"""
        for intake in self._weight_intakes.values():
            if int(intake.get("picking_id", 0)) == picking_id:
                return intake
        return None

    def mark_intake_effective(self, key: str, picking_id: int,
                              snapshot: dict[str, Any]) -> dict[str, Any] | None:
        """把一笔称重标记为该次物理称重唯一生效的称重（登记批次时调用）。"""
        intake = self._weight_intakes.get(key)
        if intake is None:
            return None
        intake["effective"] = True
        intake["effective_picking_id"] = picking_id
        intake["snapshot"] = dict(snapshot)
        intake["unit_confirmed"] = True
        return intake

    def mark_intake_supplemented(self, key: str, reading: dict[str, Any]) -> None:
        """班组补交带单位的原秤单后，解除单位待核。"""
        intake = self._weight_intakes.get(key)
        if intake is None:
            return
        intake["unit_confirmed"] = True
        intake["kg"] = reading["kg"]
        intake["unit"] = reading["unit"]
        intake["display"] = reading["display"]
        intake["format_version"] = reading["format_version"]

    def claim_intake(self, key: str, withering_id: int) -> tuple[dict[str, Any] | None, str]:
        """萎凋工位领用鲜叶。同一笔称重只能被领用一次。

        返回 (台账副本, 错误原因)；成功时错误原因为空字符串。
        """
        intake = self._weight_intakes.get(key)
        if intake is None:
            return None, "该采摘登记没有对应的称重台账"
        if not intake.get("effective"):
            return None, "该称重尚未登记批次，不在萎凋待办领用范围"
        if not intake.get("unit_confirmed"):
            return None, "该称重单位待核，需班组补交带单位的原秤单后才能领用"
        if intake.get("claimed"):
            return (
                dict(intake),
                f"该笔鲜叶已被萎凋记录 {intake.get('claimed_by')} 领用，不能重复领用",
            )
        intake["claimed"] = True
        intake["claimed_by"] = withering_id
        return dict(intake), ""

    # ── 重量/损耗计算辅助 ──

    def parse_weight(self, val: Any) -> float:
        """把通用数值字段（温度、含水率、比例等）转为浮点数。

        注意：鲜叶称重的单位折算不在此处理，统一走
        ``app.services.weights.parse_picking_weight``；这里保留旧的数值
        强转语义，供其它非称重字段使用，也保证历史裸数字行为不变。
        """
        try:
            return float(str(val).replace("kg", "").replace("斤", "").strip())
        except (ValueError, TypeError):
            return 0.0

    def record_weight_after_loss(self, row: dict[str, Any], input_weight_field: str,
                                  loss_field: str) -> float:
        """根据投入重量和损耗率计算产出重量并写入记录。"""
        input_weight = self.parse_weight(row.get(input_weight_field, 0))
        loss_rate = self.parse_weight(row.get(loss_field, 0)) / 100.0
        output_weight = round(input_weight * (1.0 - loss_rate), 3)
        row["产出重量"] = output_weight
        return output_weight

    # ── 种子血缘初始化 ──

    def _build_lineage_from_seed(self) -> None:
        """从种子数据中提取批次号并建立初始血缘索引。"""
        batch_modules = ["picking", "withering", "fixing", "rolling",
                         "fermentation", "drying", "grading", "blending",
                         "packing", "trace_code", "shipment"]
        for mod in batch_modules:
            for row in self.rows(mod):
                batch_no = row.get("批次号") or row.get("登记编号", "")
                if batch_no and "BATCH-" in str(batch_no):
                    self.register_lineage(batch_no, mod, int(row["id"]))


store = Store()