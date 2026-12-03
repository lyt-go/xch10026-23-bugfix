"""异常观测处置领域服务。

每条处置记录对应一次水文观测异常的完整生命周期：
  待处置（异常登记生效） → 已关闭（复测确认关闭）
原测量值、异常说明和复测结论全程留痕；做过复测仍保留原证据。
处置记录只能由水文观测动作联动生成，不允许手工新增，避免同一次异常出现两条处置。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class AbnormalHandlingService(BaseModuleService):
    MODULE = "abnormal_handling"
    ENTITY = "异常观测处置"
    OPERATION_TERM = "登记处置"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "处置编号", "钻孔编号", "观测记录号", "原测量值", "异常说明",
        "观测人", "复测结论", "处置时间", "复测时间", "备注说明",
    ]
    REQUIRED_FIELDS = ["处置编号", "钻孔编号", "观测记录号", "原测量值"]
    STATUS_ORDER = ["待处置", "已关闭"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS = []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 处置单只能由水文观测的「标记异常」联动开立，手工登记一律拒绝，
        # 保证重投标记异常时不会产生第二条异常处理。
        return None, ["abnormal_handling_no_manual_create"]

    def open_handling(
        self,
        gw_entry: dict[str, Any],
        remark: str | None,
        source_request_id: str | None = None,
    ) -> dict[str, Any]:
        """异常登记生效时开立处置单；已关闭的处置单重新生效时原地重开。

        同一观测始终只有一条处置单：待处置时重复标记直接取回；
        复测关闭后再次标记则原地重开，原测量值与历次复测结论全部保留。
        """
        from datetime import datetime

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = store.rows(self.MODULE)
        existing = next(
            (r for r in rows if r.get("观测记录号") == gw_entry["id"]), None
        )
        if existing is not None:
            history = existing.setdefault("处置历史", [])
            if existing.get("status") == "待处置":
                history.append({"时间": now, "事件": "重复标记（幂等取回）", "说明": (remark or "").strip()})
                return existing
            # 已关闭后异常重新成立：原地重开，历史证据不清除。
            existing["status"] = self.STATUS_ORDER[0]
            existing["pending"] = True
            existing["abnormal"] = True
            existing["异常说明"] = (remark or "").strip() or existing.get("异常说明", "")
            history.append({"时间": now, "事件": "异常重新标记，处置单重开", "说明": (remark or "").strip()})
            return existing

        entry = {"id": max((int(r.get("id", 0)) for r in rows), default=0) + 1}
        entry.update({field: "" for field in self.LIST_FIELDS})
        entry.update(
            {
                "处置编号": f"ABN-GW-{gw_entry['id']:04d}",
                "钻孔编号": gw_entry.get("钻孔编号", ""),
                "观测记录号": gw_entry["id"],
                # 原测量值快照：复测关闭后原始证据仍保留在处置单里。
                "原测量值": gw_entry.get("稳定水位", ""),
                "异常说明": (remark or "").strip() or "观测员登记观测值异常，待复测处置",
                "观测人": gw_entry.get("观测人", ""),
                "处置时间": gw_entry.get("异常标记时间", now),
                "复测结论": "",
                "复测时间": "",
                "来源请求号": source_request_id or "",
                "处置历史": [
                    {"时间": now, "事件": "异常登记生效，处置单开立", "说明": (remark or "").strip()}
                ],
                "备注说明": "",
            }
        )
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = True
        rows.append(entry)
        return entry

    def close_handling(self, gw_id: int, conclusion: str, closed_at: str) -> dict[str, Any] | None:
        """复测确认后关闭对应观测的处置单，保留原测量值与处置痕迹。"""
        rows = store.rows(self.MODULE)
        handling = next((r for r in rows if r.get("观测记录号") == gw_id), None)
        if handling is None:
            return None
        # 历次复测结论累积留痕，最新结论同时放在主字段便于列表展示。
        history = handling.setdefault("处置历史", [])
        history.append({"时间": closed_at, "事件": "复测关闭", "说明": conclusion})
        handling["复测结论"] = conclusion
        handling["复测时间"] = closed_at
        handling["status"] = "已关闭"
        handling["pending"] = False
        handling["abnormal"] = False
        return handling

    def active_handling_for_borehole(self, borehole_id: str) -> dict[str, Any] | None:
        """返回该钻孔当前仍生效（待处置）的异常观测处置单。"""
        return next(
            (
                r
                for r in store.rows(self.MODULE)
                if r.get("钻孔编号") == borehole_id and r.get("status") == "待处置"
            ),
            None,
        )

    def list_for_borehole(self, borehole_id: str) -> list[dict[str, Any]]:
        """查询某钻孔全部异常处置（含已关闭），原测量值与处置均可查。"""
        return [
            r
            for r in store.rows(self.MODULE)
            if r.get("钻孔编号") == borehole_id
        ]
