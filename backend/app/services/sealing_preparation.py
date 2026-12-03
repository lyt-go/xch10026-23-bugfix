"""封孔准备回执领域服务。

钻孔班组在实物封孔前先取得准备回执，状态机：
  待施工 → 已接收（现场完工登记后由交接记录驱动）→ 已封孔（值班端执行封孔）
  待施工/已退回 ──异常观测生效──▶ 已退回（拿原准备号完成重新核验后回待施工）
  已接收且交接已登记 ──异常观测生效──▶ 待复核（现场实物完成是历史事实，不回退成准备）

约束：
  - 同一钻孔只允许一张在途（未封孔）准备回执，重复办理返回原回执，不重复发作业。
  - 已封孔的准备回执不能再次办理，老的准备回执不能代替封孔完成。
"""
from __future__ import annotations

from typing import Any

from app.services.abnormal_handling import AbnormalHandlingService
from app.services.base import BaseModuleService
from app.store import store


ACTIVE_PREP_STATUSES = ("待施工", "已退回", "已接收", "待复核")


class SealingPreparationService(BaseModuleService):
    MODULE = "sealing_preparation"
    ENTITY = "封孔准备回执"
    OPERATION_TERM = "办理准备"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "准备编号", "钻孔编号", "封孔工艺", "准备人", "准备时间",
        "阻断观测号", "阻断处置号", "退回原因", "重新核验时间", "备注说明",
    ]
    REQUIRED_FIELDS = ["准备编号", "钻孔编号", "准备人"]
    STATUS_ORDER = ["待施工", "已退回", "已接收", "待复核", "已封孔"]
    ACTION_RULES = {"完成重新核验": "待施工"}
    NEGATIVE_ACTIONS = []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, ["register_missing_" + field for field in missing]

        bh_id = str(values.get("钻孔编号") or "").strip()
        bh = next(
            (r for r in store.rows("borehole_record") if r.get("钻孔编号") == bh_id),
            None,
        )
        if not bh:
            return None, [f"cross_ref_parent_not_found_钻孔编号_{bh_id}"]

        rows = store.rows(self.MODULE)
        # 已封孔：老准备回执不能代替封孔完成，也不能再发同一次作业。
        sealed = next(
            (r for r in rows if r.get("钻孔编号") == bh_id and r.get("status") == "已封孔"),
            None,
        )
        if sealed:
            return None, [f"sealing_preparation_{bh_id}_already_sealed"]

        # 在途准备回执已存在：重复办理直接返回同一份，不再给第二个班组发同一次作业。
        active = next(
            (r for r in rows if r.get("钻孔编号") == bh_id and r.get("status") in ACTIVE_PREP_STATUSES),
            None,
        )
        if active:
            return active, []

        entry = {"id": max((int(r.get("id", 0)) for r in rows), default=0) + 1}
        entry.update({field: values.get(field, "") for field in self.LIST_FIELDS})
        entry["status"] = "待施工"
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        if action != "完成重新核验":
            return None
        if entry.get("status") != "已退回":
            return "sealing_preparation_recheck_only_for_returned"
        # 异常未关闭前不允许通过重新核验。
        active = AbnormalHandlingService().active_handling_for_borehole(
            entry.get("钻孔编号", "")
        )
        if active:
            return f"sealing_preparation_blocked_by_handling_{active.get('处置编号', '')}"
        return None

    def _run_action(
        self,
        entry_id: int,
        action: str,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围", None

        constraint_err = self._check_cross_constraint(entry, action, target)
        if constraint_err:
            blocking = None
            if constraint_err.startswith("sealing_preparation_blocked_by_handling"):
                blocking = AbnormalHandlingService().active_handling_for_borehole(
                    entry.get("钻孔编号", "")
                )
            return None, constraint_err, blocking

        if action == "完成重新核验":
            from datetime import datetime
            entry["status"] = "待施工"
            entry["pending"] = True
            entry["abnormal"] = False
            entry["重新核验时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            entry["退回原因"] = ""
            return entry, f"准备回执 {entry.get('准备编号')} 已完成重新核验，恢复待施工", None

        return None, f"动作「{action}」不属于{self.MODULE}可执行范围", None

    def get_preparation_detail(self, prep_no: str) -> dict[str, Any] | None:
        """按原准备号恢复：区分原准备直接恢复与曾被退回需重新核验。"""
        prep = next(
            (r for r in store.rows(self.MODULE) if r.get("准备编号") == prep_no),
            None,
        )
        if prep is None:
            return None
        handover = next(
            (
                r
                for r in store.rows("sealing_handover")
                if r.get("原准备号") == prep_no
            ),
            None,
        )
        handling = AbnormalHandlingService()
        active_handling = handling.active_handling_for_borehole(prep.get("钻孔编号", ""))
        if prep.get("status") == "已退回":
            resume_state = "退回待重新核验"
            resume_hint = "原准备回执曾被异常观测退回，须先完成重新核验才能继续封孔"
        elif prep.get("status") == "待复核":
            resume_state = "现场完工待复核"
            resume_hint = "现场已接收班组实物完成，值班端复核后执行封孔，重投不会生成新完工"
        elif prep.get("status") == "已封孔":
            resume_state = "已封孔"
            resume_hint = "该准备号对应封孔已完成，老准备回执不能重复办理"
        else:
            resume_state = "原准备恢复"
            resume_hint = "准备回执仍有效，可继续现场完工登记"
        return {
            "preparation": prep,
            "resume_state": resume_state,
            "resume_hint": resume_hint,
            "handover": handover,
            "active_handling": active_handling,
        }
