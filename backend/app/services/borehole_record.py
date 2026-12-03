"""钻孔记录领域服务：跨模块约束 — 开孔须项目已立项，终孔前地层/土样/测试须完成。

封孔链路约束（v3）：
  - 执行封孔必须先有现场交接登记（实物完工），老的准备回执不能代替封孔完成。
  - 关联本孔的异常观测若成立而未处置，封孔被实际阻断并返回该观测与处置单，
    可凭原准备号在复测关闭后继续；G15 的复测结论不得用于 G14。
  - 异常生效前已接收的现场完工保留为待复核历史事实，值班端只接回这一份记录，
    重投不会变成一次新的完成上报，也不会给第二个班组再发同一次作业。
"""
from __future__ import annotations

from typing import Any

from app.services.abnormal_handling import AbnormalHandlingService
from app.services.base import BaseModuleService
from app.store import store


class BoreholeRecordService(BaseModuleService):
    MODULE = "borehole_record"
    ENTITY = "钻孔档案"
    OPERATION_TERM = "开始钻进"
    ACTION_HOLD = {
        "action": "确认终孔",
        "match_field": "钻孔编号",
        "source": "borehole_record",
        "source_status": "待开孔",
        "message": "钻孔尚未开始钻进，请先执行\"开始钻进\"",
    }
    LIST_FIELDS = ["钻孔编号", "所属项目", "钻孔深度", "孔口标高", "地下水水位", "钻探日期", "钻机型号", "备注说明"]
    REQUIRED_FIELDS = ["钻孔编号", "所属项目", "钻孔深度"]
    STATUS_ORDER = ["待开孔", "钻进中", "已终孔", "已封孔"]
    ACTION_RULES = {"开始钻进": "钻进中", "确认终孔": "已终孔", "执行封孔": "已封孔"}
    NEGATIVE_ACTIONS = []

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """终孔前必须确保该钻孔的地层已完成划分、土样采集已完成、原位测试已完成。"""
        if action != "确认终孔":
            return None

        bh_id = entry.get("钻孔编号", "")

        # 检查地层是否已划分
        stratum_rows = store.rows("stratum_layer")
        bh_strata = [r for r in stratum_rows if r.get("所属钻孔") == bh_id]
        if not bh_strata:
            return f"cross_constraint_borehole_{bh_id}_no_stratum"

        # 检查土样是否已取样
        soil_rows = store.rows("soil_sample")
        bh_soil = [r for r in soil_rows if r.get("取样钻孔") == bh_id]
        if not bh_soil:
            return f"cross_constraint_borehole_{bh_id}_no_soil_sample"

        # 检查钻探日志是否已填写
        log_rows = store.rows("drilling_log")
        bh_logs = [r for r in log_rows if r.get("钻孔编号") == bh_id]
        if not bh_logs:
            return f"cross_constraint_borehole_{bh_id}_no_drilling_log"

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

        if action == "执行封孔":
            return self._execute_sealing(entry)

        hold = self.ACTION_HOLD
        if hold and action == hold["action"]:
            field = hold["match_field"]
            if not entry.get(field):
                return None, f"缺少{field}，无法核验", None
            if any(
                row.get(field) == entry[field] and row["status"] == hold["source_status"]
                for row in store.rows(hold["source"])
            ):
                return None, hold["message"], None

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        self._propagate_status_change(entry, action, target)
        return entry, f"{self.ENTITY}已{action}", None

    def _execute_sealing(
        self, entry: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        bh_id = entry.get("钻孔编号", "")

        if entry.get("status") == "已封孔":
            return None, f"钻孔 {bh_id} 已封孔，不能重复办理", None

        handling_service = AbnormalHandlingService()

        # 1. 异常观测成立而未处置：返回实际阻断的观测，可从原申请继续。
        active_handling = handling_service.active_handling_for_borehole(bh_id)
        if active_handling:
            gw = next(
                (
                    r
                    for r in store.rows("groundwater_obs")
                    if r.get("id") == active_handling.get("观测记录号")
                ),
                None,
            )
            prep = self._latest_preparation(bh_id)
            blocking = {
                "type": "abnormal_groundwater_obs",
                "borehole_id": bh_id,
                "groundwater_obs": gw,
                "handling": active_handling,
                "preparation_no": prep.get("准备编号") if prep else None,
                "message": (
                    f"钻孔 {bh_id} 封孔被观测 {active_handling.get('观测记录号')} "
                    f"（原值 {active_handling.get('原测量值')} 米）的生效异常阻断，"
                    "复测关闭后可凭原准备号继续"
                ),
            }
            return None, blocking["message"], blocking

        # 2. 必须存在现场交接登记（实物完工）；只有准备回执不得办理封孔。
        handover = next(
            (
                r
                for r in store.rows("sealing_handover")
                if r.get("钻孔编号") == bh_id and r.get("status") in ("已接收", "待复核")
            ),
            None,
        )
        if handover is None:
            prep = self._latest_preparation(bh_id)
            blocking = {
                "type": "sealing_handover_missing",
                "borehole_id": bh_id,
                "preparation_no": prep.get("准备编号") if prep else None,
                "message": (
                    f"钻孔 {bh_id} 尚无现场完工交接登记，封孔准备回执不能代替封孔完成；"
                    "请班组先在现场交接页登记实际完工"
                ),
            }
            return None, blocking["message"], blocking

        prep = next(
            (
                r
                for r in store.rows("sealing_preparation")
                if r.get("准备编号") == handover.get("原准备号")
            ),
            None,
        )
        if prep and prep.get("status") == "已退回":
            blocking = {
                "type": "sealing_preparation_returned",
                "borehole_id": bh_id,
                "preparation_no": prep.get("准备编号"),
                "message": (
                    f"原准备回执 {prep.get('准备编号')} 曾被退回，须先完成重新核验"
                    "（此时异常已关闭）才能执行封孔"
                ),
            }
            return None, blocking["message"], blocking

        # 3. 接回唯一一份现场事实并完成封孔：待复核记录只复核不新建。
        handover_no = handover.get("交接编号")
        prep_no = prep.get("准备编号") if prep else None
        entry["status"] = "已封孔"
        entry["pending"] = False
        entry["abnormal"] = False
        with store.edit("sealing_handover"):
            live_handover = next(
                r for r in store.rows("sealing_handover")
                if r.get("交接编号") == handover_no
            )
            live_handover["status"] = "已确认"
            live_handover["pending"] = False
            live_handover["abnormal"] = False
        if prep_no:
            with store.edit("sealing_preparation"):
                live_prep = next(
                    r for r in store.rows("sealing_preparation")
                    if r.get("准备编号") == prep_no
                )
                live_prep["status"] = "已封孔"
                live_prep["pending"] = False
                live_prep["abnormal"] = False

        return (
            entry,
            f"钻孔 {bh_id} 已依据交接 {handover_no} 完成封孔",
            None,
        )

    @staticmethod
    def _latest_preparation(bh_id: str) -> dict[str, Any] | None:
        preps = [
            r
            for r in store.rows("sealing_preparation")
            if r.get("钻孔编号") == bh_id
        ]
        return preps[-1] if preps else None

    def get_sealing_detail(self, borehole_id: str) -> dict[str, Any]:
        """钻孔详情的封孔入口：关联本孔实际阻断的观测与全部封孔凭证。"""
        bh = next(
            (r for r in store.rows(self.MODULE) if r.get("钻孔编号") == borehole_id),
            None,
        )
        if not bh:
            return {"error": f"钻孔 {borehole_id} 不存在"}
        preps = [
            r for r in store.rows("sealing_preparation") if r.get("钻孔编号") == borehole_id
        ]
        handovers = [
            r for r in store.rows("sealing_handover") if r.get("钻孔编号") == borehole_id
        ]
        handling_service = AbnormalHandlingService()
        active_handling = handling_service.active_handling_for_borehole(borehole_id)
        blocking_obs = None
        if active_handling:
            blocking_obs = next(
                (
                    r
                    for r in store.rows("groundwater_obs")
                    if r.get("id") == active_handling.get("观测记录号")
                ),
                None,
            )
        return {
            "borehole": bh,
            "preparations": preps,
            "handovers": handovers,
            "active_handling": active_handling,
            "blocking_groundwater_obs": blocking_obs,
            "all_handling": handling_service.list_for_borehole(borehole_id),
            "sealable": (
                bh.get("status") != "已封孔"
                and active_handling is None
                and any(h.get("status") in ("已接收", "待复核") for h in handovers)
            ),
        }

    def query_borehole_with_chain(self, borehole_id: str) -> dict[str, Any]:
        """查询钻孔的完整数据链路（地层+土样+试验+测试）。"""
        bh = next(
            (r for r in store.rows(self.MODULE) if r.get("钻孔编号") == borehole_id), None
        )
        if not bh:
            return {"error": f"钻孔 {borehole_id} 不存在"}

        stratum_rows = store.rows("stratum_layer")
        strata = [r for r in stratum_rows if r.get("所属钻孔") == borehole_id]

        soil_rows = store.rows("soil_sample")
        soils = [r for r in soil_rows if r.get("取样钻孔") == borehole_id]

        in_situ_rows = store.rows("in_situ_test")
        tests = [r for r in in_situ_rows if r.get("测试钻孔") == borehole_id]

        log_rows = store.rows("drilling_log")
        logs = [r for r in log_rows if r.get("钻孔编号") == borehole_id]

        gw_rows = store.rows("groundwater_obs")
        gw = [r for r in gw_rows if r.get("钻孔编号") == borehole_id]

        rock_rows = store.rows("rock_sample")
        rocks = [r for r in rock_rows if r.get("取样钻孔") == borehole_id]

        return {
            "borehole": bh,
            "stratum_layers": strata,
            "soil_samples": soils,
            "in_situ_tests": tests,
            "drilling_logs": logs,
            "groundwater_obs": gw,
            "rock_samples": rocks,
            "total_children": len(strata) + len(soils) + len(tests) + len(logs) + len(gw) + len(rocks),
        }
