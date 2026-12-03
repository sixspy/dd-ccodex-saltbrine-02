"""晒卤业务不变量校验。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore

GRADE_MOISTURE_CAP = 0.35
MIN_BRIX_FOR_SEAL = 18.0
MIN_STACK_TON = 0.5


class PolicyViolation(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self) -> Dict[str, str]:
        return {"code": self.code, "message": self.message}


class BrinePolicy(StoreBindingMixin):
    def __init__(self, store: Optional[SaltbrineStore] = None) -> None:
        super().__init__(store)

    def assert_evap_exists(self, evap_id: int) -> Dict[str, Any]:
        row = self.store.fetch_one("SELECT * FROM sb_evap_reading WHERE id=?", (evap_id,))
        if not row:
            raise PolicyViolation("EVAP_MISSING", "蒸发池卤度采集记录不存在")
        return row

    def assert_sealed_for_grade(self, brine_seal_id: int) -> Dict[str, Any]:
        seal = self.store.fetch_one("SELECT * FROM sb_brine_seal WHERE id=?", (brine_seal_id,))
        if not seal:
            raise PolicyViolation("SEAL_MISSING", "卤度快照不存在")
        if seal["status"] != "sealed":
            raise PolicyViolation("SEAL_NOT_SEALED", "未封存卤度快照禁止出正式分级证")
        prior = self.store.fetch_one(
            """
            SELECT id FROM sb_crystal_grade
            WHERE brine_seal_id=? AND voided=0
            """,
            (brine_seal_id,),
        )
        if prior:
            raise PolicyViolation("GRADE_DUP", "该封存快照已关联未作废分级证")
        return seal

    def latest_recheck(self, cert_id: int) -> Optional[Dict[str, Any]]:
        """最新一条复检结论（复检台账只追加，以最大 id 为当前有效结论）。"""
        return self.store.fetch_one(
            "SELECT * FROM sb_cert_recheck WHERE cert_id=? ORDER BY id DESC LIMIT 1",
            (cert_id,),
        )

    def assert_grade_hold_clear(self, cert: Dict[str, Any]) -> Dict[str, Any]:
        """甲口径合格标记核验：证面合格印泥有效，且最新复检未判 fail 暂扣。

        CRY-02 假绿根因：复检未过只追加 sb_cert_recheck(result='fail')，
        并不回销证面 qualified=1 的旧印泥；放行闸必须同时读两处状态。
        """
        if cert["voided"]:
            raise PolicyViolation("CERT_VOID", "分级证已作废")
        if not cert["qualified"]:
            raise PolicyViolation("CERT_NOT_QUALIFIED", "未合格正式分级证禁止堆坨入库")
        recheck = self.latest_recheck(cert["id"])
        if recheck is not None and recheck["result"] == "fail":
            note = recheck.get("note") or "复检未通过"
            raise PolicyViolation(
                "GRADE_HOLD",
                f"分级证复检未过已暂扣（{note}），证面旧合格标记不得作绿灯，禁止发运扣余",
            )
        return cert

    def assert_grade_qualified_for_stack(self, cert_id: int) -> Dict[str, Any]:
        cert = self.store.fetch_one("SELECT * FROM sb_crystal_grade WHERE id=?", (cert_id,))
        if not cert:
            raise PolicyViolation("CERT_MISSING", "分级证不存在")
        return self.assert_grade_hold_clear(cert)

    def assert_grade_qualified_for_ship(self, cert_id: int) -> Dict[str, Any]:
        cert = self.assert_grade_qualified_for_stack(cert_id)
        seal = self.store.fetch_one(
            "SELECT status FROM sb_brine_seal WHERE id=?",
            (cert["brine_seal_id"],),
        )
        if not seal or seal["status"] != "sealed":
            raise PolicyViolation("SEAL_BROKEN", "分级证关联快照未封存，禁止发运")
        return cert

    def grade_lamp(self, cert: Dict[str, Any], seal_status: Optional[str] = None) -> Dict[str, Any]:
        """页面证灯与服务闸共用的有效灯态裁定（绿/红 + 中文原因）。"""
        reasons: List[str] = []
        if cert.get("voided"):
            reasons.append("分级证已作废")
        if not cert.get("qualified"):
            reasons.append("分级证未合格")
        recheck = self.latest_recheck(cert["id"]) if cert.get("id") is not None else None
        recheck_result = recheck["result"] if recheck else None
        if recheck_result == "fail":
            reasons.append(f"复检未过已暂扣：{recheck.get('note') or '复检不合格'}")
        if seal_status is not None and seal_status != "sealed":
            reasons.append("关联卤度快照未封存")
        return {
            "lamp": "red" if reasons else "green",
            "reasons": reasons,
            "recheck_result": recheck_result,
        }

    def evaluate_grade_quality(self, moisture_pct: float, net_ton: float, grade_class: str) -> bool:
        if net_ton < MIN_STACK_TON:
            return False
        if moisture_pct > GRADE_MOISTURE_CAP:
            return False
        allowed = {"优级", "一级", "工业盐", "副产盐"}
        if grade_class not in allowed:
            return False
        return True

    def can_seal_brix(self, brix: float) -> bool:
        return brix >= MIN_BRIX_FOR_SEAL

    def mound_remain_ok(self, mound_id: int, ship_ton: float) -> Dict[str, Any]:
        mound = self.store.fetch_one("SELECT * FROM sb_salt_mound WHERE id=?", (mound_id,))
        if not mound:
            raise PolicyViolation("MOUND_MISSING", "堆坨不存在")
        if ship_ton <= 0:
            raise PolicyViolation("SHIP_ZERO", "发运吨数须大于零")
        if ship_ton > mound["remain_ton"] + 1e-6:
            raise PolicyViolation("SHIP_OVER", "发运吨数超过坨内余盐")
        return mound

    def tide_salinity_monotone(self, start: float, end: float) -> None:
        if end < start:
            raise PolicyViolation("TIDE_SALINITY", "纳潮结束后盐度不应低于起始盐度")

    def evap_brix_range(self, brix: float) -> None:
        if brix < 0 or brix > 42:
            raise PolicyViolation("BRIX_RANGE", "卤度读数超出合理量程")

    def link_tide_to_evap(self, tide_id: Optional[int], pool_code: str) -> None:
        if tide_id is None:
            return
        tide = self.store.fetch_one("SELECT pond_code FROM sb_tide_ledger WHERE id=?", (tide_id,))
        if not tide:
            raise PolicyViolation("TIDE_LINK", "关联纳潮账不存在")
        if not pool_code.startswith(tide["pond_code"][:2]):
            raise PolicyViolation("TIDE_LINK", "蒸发池编码与纳潮池区段不匹配")