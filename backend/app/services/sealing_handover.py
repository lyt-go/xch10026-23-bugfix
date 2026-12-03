"""现场交接（封孔完工登记）领域服务。

班组实物完工后在现场交接页提交：原准备号、实际完工时间、现场负责人。
交接页按原准备号能查到已收记录，且同一原准备号只允许一份现场事实：
  - 异常观测生效时若现场交接还只是准备（无交接登记），首次完工必须停下。
  - 异常生效前已登记的完工是历史事实：异常生效时自动转待复核，
    重投原上报只取回同一份记录，不能当成一次新的完成上报。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.abnormal_handling import AbnormalHandlingService
from app.services.base import BaseModuleService
from app.store import store


class SealingHandoverService(BaseModuleService):
    MODULE = "sealing_handover"
    ENTITY = "现场交接登记"
    OPERATION_TERM = "现场交接"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "交接编号", "原准备号", "钻孔编号", "实际完工时间", "现场负责人",
        "交接登记时间", "阻断观测号", "阻断处置号", "备注说明",
    ]
    REQUIRED_FIELDS = ["原准备号", "钻孔编号", "实际完工时间", "现场负责人"]
    STATUS_ORDER = ["已接收", "待复核", "已确认"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS = []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, ["register_missing_" + field for field in missing]

        prep_no = str(values.get("原准备号") or "").strip()
        bh_id = str(values.get("钻孔编号") or "").strip()
        rows = store.rows(self.MODULE)

        # 同一原准备号只允许一份现场事实：重投原上报直接取回原登记，
        # 不能把在途实做写成未做，也不能生成第二次完工。
        existing = next((r for r in rows if r.get("原准备号") == prep_no), None)
        if existing:
            return existing, []

        prep = next(
            (r for r in store.rows("sealing_preparation") if r.get("准备编号") == prep_no),
            None,
        )
        if prep is None:
            return None, [f"sealing_handover_preparation_not_found_{prep_no}"]
        if prep.get("钻孔编号") != bh_id:
            return None, [f"sealing_handover_borehole_mismatch_{prep_no}_{bh_id}"]
        if prep.get("status") == "已封孔":
            return None, [f"sealing_handover_{prep_no}_already_sealed"]

        # 异常生效时若现场还只是准备（无任何交接登记），当前作业必须停下，
        # 阻断信息带回实际拦截的异常观测，班组可凭原准备号在处置后继续。
        handling = AbnormalHandlingService().active_handling_for_borehole(bh_id)
        if handling:
            return None, [
                f"sealing_handover_blocked_by_abnormal_obs_{handling.get('观测记录号', '')}"
            ]

        entry = {"id": max((int(r.get("id", 0)) for r in rows), default=0) + 1}
        entry.update({field: values.get(field, "") for field in self.LIST_FIELDS})
        entry["交接编号"] = f"HAND-{prep_no}"
        entry["交接登记时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 实物完工经现场交接登记即视为已接收；后续若异常生效会被联动转待复核。
        entry["status"] = "已接收"
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)

        # 准备回执推进到已接收：准备只是准备，交接登记才代表实物完成。
        # 注意必须在嵌套事务内重新取回同一行，外层读到的是另一份临时列表。
        with store.edit("sealing_preparation"):
            live_prep = next(
                r for r in store.rows("sealing_preparation")
                if r.get("准备编号") == prep_no
            )
            live_prep["status"] = "已接收"
            live_prep["pending"] = True
        return entry, []

    def find_by_preparation_no(self, prep_no: str) -> dict[str, Any] | None:
        """现场交接页按原准备号查已收记录。"""
        return next(
            (r for r in store.rows(self.MODULE) if r.get("原准备号") == prep_no),
            None,
        )
