"""鲜叶称重格式升级（v1 旧格式 → v2 公斤/斤显式格式）业务测试。

覆盖题目中的全部迁移约束：
1. 300 斤新格式必须在后端折算为 150 公斤参与校验与萎凋领用，不是页面换单位；
2. 同一批鲜叶旧草稿（300 斤）与另一设备的新格式补报（150 公斤）只能有一份生效；
3. 历史已确认的萎凋产出按原回执可查，迁移不静默重算；
4. 一次采摘只有一份有效称重，旧格式重交不重复计量、不再次折半；
5. 旧草稿改录前能查到是否已领用，已领用回执可继续查但不能再增领；
6. 只填 300、无单位的旧登记进入采摘待核，补交带单位原秤单后才能领用。
"""
from __future__ import annotations

import unittest

from app.store import store
from app.services import service_for, weights


class WeighingTestBase(unittest.TestCase):
    def setUp(self):
        store.reset()
        for r in store.rows("testing"):
            r["status"] = "已确认"
        for r in store.rows("certification"):
            r["status"] = "已确认"
            r["有效期至"] = "2027-12-31"
        self.picking = service_for("picking")
        self.withering = service_for("withering")
        self.garden_id = next(
            g["id"] for g in store.rows("tea_garden") if g["status"] == "已确认"
        )

    def _base(self, receipt: str, batch: str, person: str = "测试茶工") -> dict:
        return {
            "采摘日期": "2026-11-28",
            "采摘人员": person,
            "芽叶标准": "一芽二叶",
            "garden_id": self.garden_id,
            "批次号": batch,
            "称重回执号": receipt,
        }

    def _confirm(self, entry):
        entry["status"] = "待确认"
        confirmed, message = self.picking.run_action(int(entry["id"]), "登记批次")
        self.assertIsNotNone(confirmed, message)
        return confirmed


class TestWeightParsing(unittest.TestCase):
    """解析层：单位折算与待核识别。"""

    def test_v2_jin_converts_to_half_kg(self):
        reading = weights.parse_picking_weight({"鲜叶重量": "300", "重量单位": "斤"})
        self.assertEqual(reading.kg, 150.0)
        self.assertEqual(reading.unit, weights.UNIT_JIN)
        self.assertTrue(reading.usable)
        self.assertEqual(reading.format_version, weights.FORMAT_V2)

    def test_v2_kg_keeps_value(self):
        reading = weights.parse_picking_weight({"鲜叶重量": "150", "重量单位": "公斤"})
        self.assertEqual(reading.kg, 150.0)
        self.assertEqual(reading.unit, weights.UNIT_KG)
        self.assertTrue(reading.usable)

    def test_v1_text_with_jin_also_converts(self):
        reading = weights.parse_picking_weight({"鲜叶重量": "300斤"})
        self.assertEqual(reading.kg, 150.0)
        self.assertEqual(reading.format_version, weights.FORMAT_V1)
        self.assertTrue(reading.usable)

    def test_v1_bare_number_is_unit_pending(self):
        reading = weights.parse_picking_weight({"鲜叶重量": "300"})
        self.assertEqual(reading.unit, weights.UNIT_PENDING)
        self.assertFalse(reading.usable)
        # 待核数值仅按旧语义暂存，绝不按斤折半
        self.assertEqual(reading.kg, 300.0)

    def test_canonical_kg_prefers_frozen_snapshot(self):
        entry = {"鲜叶重量": "300", "重量快照公斤": 150.0}
        self.assertEqual(weights.canonical_kg(entry), 150.0)


class TestSingleEffectiveWeighing(WeighingTestBase):
    """同一笔物理称重只能有一份对下游生效的称重。"""

    def test_duplicate_reports_only_one_effective(self):
        base = self._base("RCPT-DUP-1", "BATCH-DUP-1")
        # 旧设备先存 300 斤草稿
        old, errs = self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        self.assertIsNotNone(old, errs)
        # 另一台设备按新格式补报 150 公斤
        new, errs2 = self.picking.create_entry(
            dict(base, 鲜叶重量="150", 重量单位="公斤"))
        self.assertIsNotNone(new, errs2)
        self.assertEqual(new["单位状态"], "同笔称重补报")

        # 旧草稿先登记生效
        self._confirm(old)
        # 补报记录再登记必须被拒绝，不能重复计量
        blocked, msg = self.picking.run_action(int(new["id"]), "登记批次")
        self.assertIsNone(blocked)
        self.assertIn("不能重复计量", msg)

        # 萎凋待办里该笔称重只出现一次，且是 150 公斤
        todo = self.picking.list_claimable_leaves()
        matched = [c for c in todo if c["picking_id"] == old["id"]]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["kg"], 150.0)

    def test_new_format_can_become_effective_first(self):
        base = self._base("RCPT-DUP-2", "BATCH-DUP-2")
        old, _ = self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        new, _ = self.picking.create_entry(
            dict(base, 鲜叶重量="150", 重量单位="公斤"))
        # 新格式先登记
        self._confirm(new)
        blocked, msg = self.picking.run_action(int(old["id"]), "登记批次")
        self.assertIsNone(blocked)
        self.assertIn(str(new["id"]), msg)

        intake = store.get_weight_intake(old["称重归并键"])
        self.assertEqual(intake["effective_picking_id"], new["id"])
        # 待办指向生效的新记录
        todo = {c["picking_id"]: c for c in self.picking.list_claimable_leaves()}
        self.assertIn(new["id"], todo)
        self.assertNotIn(old["id"], todo)

    def test_resubmitting_old_request_does_not_double_count(self):
        base = self._base("RCPT-DUP-3", "BATCH-DUP-3")
        first, _ = self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        self._confirm(first)
        # 旧格式请求重交（同回执号）
        again, errs = self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        self.assertIsNone(again)
        self.assertTrue(any("不会再次计量" in e for e in errs))
        # 全系统该笔称重仍只有一份台账、150 公斤
        intakes = [i for i in store.list_weight_intakes() if i["key"] == first["称重归并键"]]
        self.assertEqual(len(intakes), 1)
        self.assertEqual(intakes[0]["kg"], 150.0)

    def test_conflicting_reports_are_rejected(self):
        base = self._base("RCPT-DUP-4", "BATCH-DUP-4")
        self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        # 同笔称重补报一个折算后不一致的重量（160 公斤 ≠ 150 公斤）
        conflict, errs = self.picking.create_entry(
            dict(base, 鲜叶重量="160", 重量单位="公斤"))
        self.assertIsNone(conflict)
        self.assertTrue(any("不一致" in e for e in errs))


class TestConversionDrivesValidationAndClaim(WeighingTestBase):
    """300 斤必须折成 150 公斤参与后端校验与萎凋领用。"""

    def test_300_jin_validates_as_150_kg_and_flows_to_withering(self):
        base = self._base("RCPT-CONV-1", "BATCH-CONV-1")
        draft, errs = self.picking.create_entry(
            dict(base, 鲜叶重量="300", 重量单位="斤"))
        self.assertIsNotNone(draft, errs)
        # 后端固化的公斤数是 150，而不是把 300 当公斤
        self.assertEqual(draft["重量快照公斤"], 150.0)
        self._confirm(draft)

        w_entry, w_msg = self.withering.claim_fresh_leaves(
            int(draft["id"]),
            {"摊晾厚度": "10", "萎凋时长": "8", "失水率": "20"},
        )
        self.assertIsNotNone(w_entry, w_msg)
        self.assertEqual(w_entry["领用称重公斤"], 150.0)

        w_entry["status"] = "待确认"
        ok, _ = self.withering.on_confirm(w_entry, "记录萎凋")
        self.assertTrue(ok)
        # 150kg 失水 20% -> 120kg
        self.assertEqual(w_entry["投入鲜叶公斤"], 150.0)
        self.assertEqual(w_entry["产出重量"], 120.0)

    def test_kg_limit_uses_converted_value(self):
        base = self._base("RCPT-CONV-2", "BATCH-CONV-2")
        # 9000 斤 = 4500 公斤，未超 5000kg 上限
        ok_draft, errs = self.picking.create_entry(
            dict(base, 鲜叶重量="9000", 重量单位="斤"))
        self.assertIsNotNone(ok_draft, errs)
        # 11000 斤 = 5500 公斤，超限
        bad_draft, errs2 = self.picking.create_entry(
            dict(self._base("RCPT-CONV-3", "BATCH-CONV-3"),
                 鲜叶重量="11000", 重量单位="斤"))
        self.assertIsNone(bad_draft)
        self.assertTrue(any("5000kg" in e for e in errs2))


class TestHistoricalOutputsNotRecalculated(WeighingTestBase):
    """迁移不能静默重算已确认的萎凋产出和原始称重。"""

    def test_confirmed_output_survives_text_tampering(self):
        base = self._base("RCPT-HIST-1", "BATCH-HIST-1")
        draft, _ = self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        self._confirm(draft)
        w, _ = self.withering.claim_fresh_leaves(
            int(draft["id"]),
            {"摊晾厚度": "10", "萎凋时长": "8", "失水率": "30"})
        w["status"] = "待确认"
        self.withering.on_confirm(w, "记录萎凋")
        self.assertEqual(w["产出重量"], 105.0)  # 150 * 0.7
        frozen_output = w["产出重量"]

        # 模拟迁移后页面只把单位换掉/旧文本被改脏：快照仍是唯一事实来源
        draft["鲜叶重量"] = "300"
        self.assertEqual(weights.canonical_kg(draft), 150.0)
        self.withering.on_confirm(w, "记录萎凋")
        self.assertEqual(w["产出重量"], frozen_output)

        # 追溯链仍能按原批次/回执查到原始称重与产出
        chain = service_for("picking")  # 仅确认服务可访问
        trace = store.get_lineage("BATCH-HIST-1")
        modules = {n["module"] for n in trace}
        self.assertIn("picking", modules)
        self.assertIn("withering", modules)
        status = self.picking.weighing_status(int(draft["id"]))
        self.assertTrue(status["receipt_queryable"])
        self.assertTrue(status["claimed"])


class TestClaimOnceAndReceiptQuery(WeighingTestBase):
    """一次采摘只有一份有效称重，领用一次后任何新登记都不能再增领。"""

    def test_second_claim_is_blocked(self):
        base = self._base("RCPT-CLAIM-1", "BATCH-CLAIM-1")
        draft, _ = self.picking.create_entry(
            dict(base, 鲜叶重量="150", 重量单位="公斤"))
        self._confirm(draft)
        w1, m1 = self.withering.claim_fresh_leaves(
            int(draft["id"]),
            {"摊晾厚度": "10", "萎凋时长": "8", "失水率": "10"})
        self.assertIsNotNone(w1, m1)
        # 待办里已移除该笔称重
        self.assertNotIn(draft["id"],
                         [c["picking_id"] for c in self.picking.list_claimable_leaves()])
        # 再次领用被拒
        w2, m2 = self.withering.claim_fresh_leaves(
            int(draft["id"]),
            {"摊晾厚度": "10", "萎凋时长": "8", "失水率": "10"})
        self.assertIsNone(w2)
        self.assertIn("重复增领", m2)
        # 回执仍可查询
        status = self.picking.weighing_status(int(draft["id"]))
        self.assertTrue(status["claimed"])
        self.assertEqual(status["claimed_by"], w1["id"])

    def test_redraft_after_claim_cannot_add_claim(self):
        base = self._base("RCPT-CLAIM-2", "BATCH-CLAIM-2")
        draft, _ = self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        self._confirm(draft)
        w, _ = self.withering.claim_fresh_leaves(
            int(draft["id"]),
            {"摊晾厚度": "10", "萎凋时长": "8", "失水率": "15"})
        self.assertIsNotNone(w)
        # 改录前查询：明确告知已领用
        status = self.picking.weighing_status(int(draft["id"]))
        self.assertTrue(status["claimed"])
        self.assertIn("已被萎凋记录", status["message"])
        # 同回执号的任何新登记都被挡在生效环节之外，谈不上再次领用
        again, errs = self.picking.create_entry(
            dict(base, 鲜叶重量="150", 重量单位="公斤"))
        self.assertIsNone(again)
        self.assertTrue(any("不会再次计量" in e for e in errs))


class TestUnitPendingSupplement(WeighingTestBase):
    """旧称重只填数值、无单位：进采摘待核，补交原秤单后才能领用。"""

    def test_bare_number_pending_until_receipt_supplement(self):
        base = self._base("RCPT-PEND-1", "BATCH-PEND-1")
        draft, errs = self.picking.create_entry(dict(base, 鲜叶重量="300"))
        self.assertIsNotNone(draft, errs)
        self.assertEqual(draft["单位状态"], "单位待核")

        # 能在采摘待核中找到
        pending = self.picking.list_pending_unit_checks()
        self.assertIn(draft["id"], [r["id"] for r in pending])

        # 未补单位前不能登记批次
        blocked, msg = self.picking.run_action(int(draft["id"]), "登记批次")
        self.assertIsNone(blocked)
        self.assertIn("原秤单", msg)
        # 也不在萎凋待办
        self.assertNotIn(draft["id"],
                         [c["picking_id"] for c in self.picking.list_claimable_leaves()])

        # 班组补交带单位的原秤单：300 斤
        upd, umsg = self.picking.supplement_unit(int(draft["id"]), "斤")
        self.assertIsNotNone(upd, umsg)
        self.assertEqual(upd["重量快照公斤"], 150.0)
        self.assertEqual(upd["单位状态"], "单位已确认")

        # 同一笔原登记现在可供萎凋领用
        self._confirm(draft)
        w, wmsg = self.withering.claim_fresh_leaves(
            int(draft["id"]),
            {"摊晾厚度": "10", "萎凋时长": "8", "失水率": "25"})
        self.assertIsNotNone(w, wmsg)
        self.assertEqual(w["领用称重公斤"], 150.0)

    def test_supplement_kg_unit(self):
        base = self._base("RCPT-PEND-2", "BATCH-PEND-2")
        draft, _ = self.picking.create_entry(dict(base, 鲜叶重量="300"))
        upd, _ = self.picking.supplement_unit(int(draft["id"]), "公斤")
        self.assertEqual(upd["重量快照公斤"], 300.0)

    def test_supplement_rejected_after_confirm(self):
        base = self._base("RCPT-PEND-3", "BATCH-PEND-3")
        draft, _ = self.picking.create_entry(dict(base, 鲜叶重量="300"))
        self.picking.supplement_unit(int(draft["id"]), "斤")
        self._confirm(draft)
        # 已确认后补交被拒，但回执仍可查
        upd, msg = self.picking.supplement_unit(int(draft["id"]), "公斤")
        self.assertIsNone(upd)
        self.assertIn("回执仍可查询", msg)
        self.assertIsNotNone(self.picking.weighing_status(int(draft["id"])))

    def test_withering_validate_rejects_unit_pending_upstream(self):
        base = self._base("RCPT-PEND-4", "BATCH-PEND-4")
        draft, _ = self.picking.create_entry(dict(base, 鲜叶重量="300"))
        # 待核记录即使被强行置为已确认，萎凋校验仍应按单位待核拦截
        draft["status"] = "已确认"
        errors = self.withering.validate_entry({
            "摊晾厚度": "10", "萎凋时长": "8", "失水率": "20",
            "上游工序": "picking", "上游记录ID": draft["id"],
        })
        self.assertTrue(any("单位待核" in e for e in errors))


class TestReRecordWeight(WeighingTestBase):
    """旧草稿改录新格式重量：可查到是否已领用，已领用/已生效不能再改。"""

    def test_unconfirmed_draft_can_be_rerecorded(self):
        base = self._base("RCPT-RR-1", "BATCH-RR-1")
        draft, _ = self.picking.create_entry(dict(base, 鲜叶重量="300"))
        self.assertEqual(draft["单位状态"], "单位待核")
        # 改录为新格式 300 斤
        upd, msg = self.picking.re_record_weight(
            int(draft["id"]), {"鲜叶重量": "300", "重量单位": "斤"})
        self.assertIsNotNone(upd, msg)
        self.assertEqual(upd["重量快照公斤"], 150.0)
        self.assertEqual(upd["单位状态"], "单位已确认")

    def test_rerecord_blocked_after_claim(self):
        base = self._base("RCPT-RR-2", "BATCH-RR-2")
        draft, _ = self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        self._confirm(draft)
        w, _ = self.withering.claim_fresh_leaves(
            int(draft["id"]),
            {"摊晾厚度": "10", "萎凋时长": "8", "失水率": "20"})
        self.assertIsNotNone(w)
        # 已领用：改录被拒，但状态仍可查询
        upd, msg = self.picking.re_record_weight(
            int(draft["id"]), {"鲜叶重量": "150", "重量单位": "公斤"})
        self.assertIsNone(upd)
        self.assertIn("已被萎凋记录", msg)
        status = self.picking.weighing_status(int(draft["id"]))
        self.assertTrue(status["claimed"])
        self.assertTrue(status["receipt_queryable"])

    def test_rerecord_blocked_after_effective_confirm(self):
        base = self._base("RCPT-RR-3", "BATCH-RR-3")
        draft, _ = self.picking.create_entry(dict(base, 鲜叶重量="300斤"))
        self._confirm(draft)
        upd, msg = self.picking.re_record_weight(
            int(draft["id"]), {"鲜叶重量": "150", "重量单位": "公斤"})
        self.assertIsNone(upd)
        self.assertIn("已登记生效", msg)


if __name__ == "__main__":
    unittest.main()
