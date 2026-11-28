"""鲜叶称重数据格式（v1 旧格式 → v2 单位显式格式）。

迁移目标：
- 新格式登记必须显式区分「公斤(kg)」与「斤」，300 斤按 2:1 折算为 150 公斤，
  折算发生在后端（校验、萎凋领用、血缘重量都拿到公斤数），不是页面换单位。
- 旧环境（采摘工作台旧版页面/旧设备）仍可提交不带单位的旧格式请求，后端按
  旧语义（裸数字视为公斤）接收，但会标记为「单位待核」，不能直接用于萎凋领用。
- 历史已确认记录的折算结果被快照固化，迁移不重算已确认的萎凋产出。

对外的核心数据结构是 :class:`WeightReading`，由 :func:`parse_picking_weight`
根据「值 + 单位 + 旧格式原文」解析得到。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# 单位标识：v2 格式的 重量单位 字段取值
UNIT_KG = "公斤"
UNIT_JIN = "斤"
# 单位待核：旧格式只有裸数字、连原单位也没记
UNIT_PENDING = "待核"

# 数据格式版本
FORMAT_V1 = "v1"   # 旧格式：鲜叶重量 一个自由文本字段
FORMAT_V2 = "v2"   # 新格式：鲜叶重量(数值) + 重量单位(公斤/斤)

# 斤 → 公斤 折算比例
JIN_PER_KG = 2.0

# 可识别的公斤类单位写法
_KG_TOKENS = ("kg", "KG", "公斤", "千克", "kG", "Kg")
# 可识别的斤类单位写法
_JIN_TOKENS = ("斤",)
# 数字部分（允许前后空白）
_NUMERIC_RE = re.compile(r"^[+-]?(\d+(\.\d+)?|\.\d+)$")


@dataclass
class WeightReading:
    """一次鲜叶称重的解析结果。

    ``value``            原始数值（按申报单位计）
    ``unit``             申报单位：公斤 / 斤 / 待核
    ``kg``               折算后的公斤数（待核时仍按旧语义给数值，但 usable 为 False）
    ``format_version``   v1 旧格式 或 v2 新格式
    ``unit_confirmed``   单位是否明确（False 即「单位待核」，需补交原秤单）
    ``usable``           是否可直接参与校验与萎凋领用
    ``display``          面向页面的统一展示文本
    """

    value: float
    unit: str
    kg: float
    format_version: str
    unit_confirmed: bool
    usable: bool
    display: str

    def as_legacy_text(self) -> str:
        """回填到旧字段 ``鲜叶重量`` 的文本（保留旧设备可见的原文风格）。"""
        if self.unit == UNIT_JIN:
            return f"{_format_num(self.value)}斤"
        if self.unit == UNIT_KG:
            return f"{_format_num(self.kg)}kg"
        # 待核：裸数字
        return f"{_format_num(self.value)}"


def _format_num(num: float) -> str:
    """去掉浮点尾巴：150.0 -> '150'，150.5 -> '150.5'。"""
    if float(num).is_integer():
        return str(int(num))
    return str(round(num, 6)).rstrip("0").rstrip(".")


def normalize_unit(text: Any) -> str | None:
    """把页面/设备提交的单位写法归一到 公斤 / 斤；无法识别返回 None。"""
    unit = str(text or "").strip()
    if unit in _JIN_TOKENS or unit == UNIT_JIN:
        return UNIT_JIN
    if unit in _KG_TOKENS or unit == UNIT_KG:
        return UNIT_KG
    return None


def _to_float(raw: Any) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _strip_unit(text: str) -> tuple[float | None, str | None]:
    """从带单位的旧文本里拆出 (数值, 单位类别)。

    单位类别返回 ``UNIT_KG`` / ``UNIT_JIN`` / ``None``（未识别到单位）。
    """
    stripped = text.strip()
    for token in _JIN_TOKENS:
        if token in stripped:
            num_part = stripped.replace(token, "").strip()
            value = _to_float(num_part)
            return value, UNIT_JIN
    for token in _KG_TOKENS:
        if token in stripped:
            num_part = stripped.replace(token, "").strip()
            value = _to_float(num_part)
            return value, UNIT_KG
    value = _to_float(stripped)
    return value, None


def parse_picking_weight(
    values: dict[str, Any] | None = None,
    *,
    raw_weight: Any = None,
    weight_unit: Any = None,
) -> WeightReading:
    """把一次采摘登记提交的称重字段解析为 :class:`WeightReading`。

    支持三种入口：
    1. v2 新格式：``鲜叶重量``（数值）+ ``重量单位``（公斤/斤）。
    2. v1 旧格式但原文带单位：如 ``"300斤"`` / ``"150kg"``，按原文单位折算，
       视为单位已确认（补交原秤单把单位补到了字段里）。
    3. v1 旧格式裸数字：如 ``"300"``，单位待核，数值按旧语义暂存但不可领用。
    """
    values = values or {}
    if raw_weight is None:
        raw_weight = values.get("鲜叶重量")
    if weight_unit is None:
        weight_unit = values.get("重量单位")

    unit_decl = str(weight_unit or "").strip()

    # ── 路线一：v2 新格式，单位字段明确 ──
    if unit_decl:
        value = _to_float(raw_weight)
        if value is None:
            # 单位给了但数值写在带单位文本里（例如 鲜叶重量="300", 单位="斤" 是常态；
            # 兼容 鲜叶重量="300斤", 单位="斤"）
            value, text_unit = _strip_unit(str(raw_weight or ""))
            if value is None:
                return _invalid_reading(raw_weight)
        normalized = normalize_unit(unit_decl)
        if normalized == UNIT_JIN:
            unit = UNIT_JIN
            kg = round(value / JIN_PER_KG, 6)
        elif normalized == UNIT_KG:
            unit = UNIT_KG
            kg = value
        else:
            # 无法识别的单位：按待核处理，不臆测
            return WeightReading(
                value=value, unit=UNIT_PENDING, kg=value,
                format_version=FORMAT_V2, unit_confirmed=False, usable=False,
                display=f"{_format_num(value)}（单位{unit_decl}无法识别，待核）",
            )
        return WeightReading(
            value=value, unit=unit, kg=kg,
            format_version=FORMAT_V2, unit_confirmed=True, usable=True,
            display=(f"{_format_num(value)}斤（折{_format_num(kg)}公斤）"
                     if unit == UNIT_JIN else f"{_format_num(kg)}公斤"),
        )

    # ── 路线二/三：只有旧字段 鲜叶重量 ──
    text = str(raw_weight or "").strip()
    value, text_unit = _strip_unit(text)
    if value is None:
        return _invalid_reading(raw_weight)

    if text_unit == UNIT_JIN:
        # 旧登记但原文写了「斤」：单位有据可依，折算成公斤，可正常使用
        kg = round(value / JIN_PER_KG, 6)
        return WeightReading(
            value=value, unit=UNIT_JIN, kg=kg,
            format_version=FORMAT_V1, unit_confirmed=True, usable=True,
            display=f"{_format_num(value)}斤（折{_format_num(kg)}公斤）",
        )
    if text_unit == UNIT_KG:
        return WeightReading(
            value=value, unit=UNIT_KG, kg=value,
            format_version=FORMAT_V1, unit_confirmed=True, usable=True,
            display=f"{_format_num(value)}公斤",
        )

    # 裸数字：旧格式且原单位缺失 → 单位待核，不能领用
    return WeightReading(
        value=value, unit=UNIT_PENDING, kg=value,
        format_version=FORMAT_V1, unit_confirmed=False, usable=False,
        display=f"{_format_num(value)}（单位待核）",
    )


def _invalid_reading(raw: Any) -> WeightReading:
    return WeightReading(
        value=0.0, unit=UNIT_PENDING, kg=0.0,
        format_version=FORMAT_V1, unit_confirmed=False, usable=False,
        display=f"无法解析的称重值：{raw!r}",
    )


def canonical_kg(entry: dict[str, Any]) -> float:
    """取一条采摘记录对下游生效的公斤数。

    优先级：
    1. 登记时固化的 ``重量快照公斤``（已确认记录的历史值，迁移不重算）；
    2. 现场按 v1/v2 字段重新解析。
    """
    snapshot = entry.get("重量快照公斤")
    snapshot_num = _to_float(snapshot)
    if snapshot_num is not None:
        return snapshot_num
    return parse_picking_weight(entry).kg


def same_weighing_key(entry: dict[str, Any]) -> str:
    """同一笔物理称重的归并键。

    两台设备可能为同一批鲜叶各报一张秤单：显式 ``称重回执号`` 相同则必然同笔；
    没有回执号时退回 批次号 + 采摘日期 + 采摘人员 的业务组合键。
    """
    receipt = str(entry.get("称重回执号") or "").strip()
    if receipt:
        return f"receipt:{receipt}"
    parts = [
        str(entry.get("批次号") or "").strip(),
        str(entry.get("采摘日期") or "").strip(),
        str(entry.get("采摘人员") or "").strip(),
    ]
    return "biz:" + "|".join(parts)
