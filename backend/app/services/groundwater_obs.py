"""水文观测领域服务：跨模块约束 — 观测以钻孔为前提，异常水位联动封孔链路。

修复点（异常观测登记）：
  1. 标记异常在同一事务内联动钻孔、封孔准备和处置单，不再开嵌套写事务，
     杜绝「服务端已生效、接口却报锁错误、刷新仍是待观测」的状态脱节。
  2. 重投同一标记动作（request_id 相同）由幂等台账回放同一次结果；
     即使没有 request_id，已处于异常水位的记录重复标记也只返回原处置单，
     不会产生第二条异常处理。
  3. 复测水位关闭处置单但保留原测量值证据，关闭后本孔封孔可继续办理。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.abnormal_handling import AbnormalHandlingService
from app.services.base import BaseModuleService
from app.store import store


class GroundwaterObsService(BaseModuleService):
    MODULE = "groundwater_obs"
    ENTITY = "水文记录"
    OPERATION_TERM = "确认记录"
    ACTION_HOLD = None
    LIST_FIELDS = ["钻孔编号", "初见水位", "稳定水位", "观测日期", "水温数据", "观测人", "水位状态", "备注说明"]
    REQUIRED_FIELDS = ["钻孔编号", "初见水位", "稳定水位"]
    STATUS_ORDER = ["待观测", "已观测", "已确认", "异常水位"]
    ACTION_RULES = {"确认记录": "已观测", "复测水位": "已确认", "标记异常": "异常水位"}
    NEGATIVE_ACTIONS = []

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """确认记录前钻孔须已钻进。"""
        if action == "确认记录":
            bh_id = entry.get("钻孔编号", "")
            bh_rows = store.rows("borehole_record")
            bh = next((r for r in bh_rows if r.get("钻孔编号") == bh_id), None)
            if not bh:
                return f"cross_constraint_groundwater_{bh_id}_borehole_not_found"
            if bh.get("status") == "待开孔":
                return f"cross_constraint_groundwater_{bh_id}_borehole_not_started"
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
            return None, constraint_err, None

        handling_service = AbnormalHandlingService()

        if action == "标记异常":
            return self._mark_abnormal(entry, remark, handling_service)
        if action == "复测水位":
            return self._remeasure(entry, remark, handling_service)

        # 确认记录走通用状态流转。
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        return entry, f"{self.ENTITY}已{action}", None

    def _mark_abnormal(
        self,
        entry: dict[str, Any],
        remark: str | None,
        handling_service: AbnormalHandlingService,
    ) -> tuple[dict[str, Any], str, None]:
        """标记异常生效：同一事务内联动钻孔、封孔准备，并开立唯一处置单。"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        already = entry.get("status") == "异常水位"

        entry["status"] = "异常水位"
        entry["pending"] = True
        entry["abnormal"] = True
        entry.setdefault("异常标记时间", now)

        # 联动 1：钻孔异常标记（同一事务，可重入，不再抢锁）。
        bh_id = entry.get("钻孔编号", "")
        with store.edit("borehole_record"):
            for bh in store.rows("borehole_record"):
                if bh.get("钻孔编号") == bh_id:
                    bh["abnormal"] = True
                    break

        # 联动 2：处置单开立；已存在则取回同一份，绝不生成第二条处置。
        with store.edit("abnormal_handling"):
            handling = handling_service.open_handling(entry, remark)

        # 联动 3：已发出但尚未实物完工的封孔准备回执一律退回，需重新核验；
        # 已经现场接收的完工登记保留为历史事实，只转入待复核。
        with store.edit("sealing_preparation"):
            for prep in store.rows("sealing_preparation"):
                if prep.get("钻孔编号") != bh_id:
                    continue
                prep["阻断观测号"] = entry["id"]
                prep["阻断处置号"] = handling.get("处置编号", "")
                if prep.get("status") in ("待施工", "已退回"):
                    # 还只是准备：退回准备，需拿原准备号完成重新核验。
                    prep["status"] = "已退回"
                    prep["pending"] = True
                    prep["abnormal"] = True
                elif prep.get("status") == "已接收":
                    # 现场已接收实物完成：保留事实，业务转待复核，不回退成准备。
                    prep["status"] = "待复核"
                    prep["pending"] = True
                    prep["abnormal"] = True
        with store.edit("sealing_handover"):
            for handover in store.rows("sealing_handover"):
                if handover.get("钻孔编号") != bh_id:
                    continue
                if handover.get("status") == "已接收":
                    handover["status"] = "待复核"
                    handover["pending"] = True
                    handover["阻断观测号"] = entry["id"]
                    handover["阻断处置号"] = handling.get("处置编号", "")

        message = (
            f"异常观测已生效（原处置单 {handling.get('处置编号')}，未重复开立）"
            if already
            else "异常观测已登记并联动封孔链路"
        )
        return entry, message, None

    def _remeasure(
        self,
        entry: dict[str, Any],
        remark: str | None,
        handling_service: AbnormalHandlingService,
    ) -> tuple[dict[str, Any], str, None]:
        """复测水位：关闭处置单、解除钻孔异常标记；原测量值证据保留。"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conclusion = (remark or "").strip() or "复测合格，异常关闭"

        with store.edit("abnormal_handling"):
            handling = handling_service.close_handling(entry["id"], conclusion, now)
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["复测时间"] = now
        entry["复测结论"] = conclusion

        bh_id = entry.get("钻孔编号", "")
        # 仅当本孔没有其他生效中的异常观测时才解除钻孔异常标记，
        # 保证 G15 的复测结论不会作用到 G14，各孔互不串用。
        still_active = any(
            h.get("钻孔编号") == bh_id and h.get("status") == "待处置"
            for h in store.rows("abnormal_handling")
        )
        if not still_active:
            with store.edit("borehole_record"):
                for bh in store.rows("borehole_record"):
                    if bh.get("钻孔编号") == bh_id:
                        bh["abnormal"] = False
                        break

        # 退回的准备回执解除阻断，但仍需班组拿着原准备号完成重新核验。
        if not still_active:
            with store.edit("sealing_preparation"):
                for prep in store.rows("sealing_preparation"):
                    if (
                        prep.get("钻孔编号") == bh_id
                        and prep.get("status") == "已退回"
                    ):
                        prep["abnormal"] = False

        message = (
            f"复测完成，处置单 {handling.get('处置编号')} 已关闭，可按原准备号重新核验后继续封孔"
            if handling
            else "复测完成，水文记录恢复已确认"
        )
        return entry, message, None

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """联动逻辑已内联到 _run_action，保留空实现兼容基类骨架。"""
        return None

    def get_water_level_report(self, borehole_id: str) -> dict[str, Any]:
        """获取钻孔水位报告。"""
        rows = store.rows(self.MODULE)
        gw = next((r for r in rows if r.get("钻孔编号") == borehole_id), None)
        if not gw:
            return {"borehole_id": borehole_id, "error": "无水文观测记录"}
        return {
            "borehole_id": borehole_id,
            "initial_water_level": gw.get("初见水位", ""),
            "stable_water_level": gw.get("稳定水位", ""),
            "water_temp": gw.get("水温数据", ""),
            "water_state": gw.get("水位状态", ""),
            "status": gw.get("status", ""),
            "observer": gw.get("观测人", ""),
        }
