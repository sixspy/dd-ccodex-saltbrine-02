"""发运扣坨余盐（saltbrine-02 · CRY-02，正确性口径择定【甲写法】）。

甲口径不变量：
  发运扣余写入（UPDATE sb_salt_mound 余盐 + INSERT sb_shipment 正式单）必须与
  分级证合格标记（qualified / voided / 最新复检结论 / 快照状态）在**同一个数据库
  事务**内核验；证未过则抛 PolicyViolation，事务回滚，正式扣余栏零增、正式单零增。

并发安全：
  坨秤资源用一次性 lease 令牌互斥（同账号双请求也互斥）；扣减用事务内条件
  原子更新 ``remain_ton = remain_ton - ? WHERE id=? AND remain_ton >= ?``，
  即使锁失效也不可能扣成负余盐或双扣。
"""
from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional

from backend.identity import OperatorProfile
from backend.mutex import ResourceMutex
from backend.policy import BrinePolicy, PolicyViolation
from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore


def _ship_code() -> str:
    return "SHIP-" + secrets.token_hex(4).upper()


class ShipmentFlow(StoreBindingMixin):
    def __init__(
        self,
        store: Optional[SaltbrineStore] = None,
        policy: Optional[BrinePolicy] = None,
        mutex: Optional[ResourceMutex] = None,
    ) -> None:
        super().__init__(store)
        self._policy_override = policy
        self._mutex_override = mutex

    @property
    def policy(self) -> BrinePolicy:
        if self._policy_override is not None:
            return self._policy_override
        return BrinePolicy(self.store)

    @property
    def mutex(self) -> ResourceMutex:
        if self._mutex_override is not None:
            return self._mutex_override
        return ResourceMutex(self.store)

    def list_shipments(self, limit: int = 60) -> List[Dict[str, Any]]:
        return self.store.fetch_all(
            """
            SELECT sh.*, m.mound_code, m.remain_ton AS mound_remain, g.cert_code
            FROM sb_shipment sh
            JOIN sb_salt_mound m ON m.id=sh.mound_id
            JOIN sb_crystal_grade g ON g.id=sh.grade_cert_id
            ORDER BY sh.shipped_at DESC LIMIT ?
            """,
            (limit,),
        )

    def get_shipment(self, ship_id: int) -> Optional[Dict[str, Any]]:
        return self.store.fetch_one("SELECT * FROM sb_shipment WHERE id=?", (ship_id,))

    def lamp_status(self) -> List[Dict[str, Any]]:
        """发运扣余页证灯：每个坨一行，灯态由服务端按甲口径裁定。"""
        rows = self.store.fetch_all(
            """
            SELECT m.id AS mound_id, m.mound_code, m.yard_slot, m.remain_ton,
                   m.stacked_ton,
                   g.id AS cert_id, g.cert_code, g.grade_class,
                   g.qualified, g.voided,
                   s.status AS seal_status,
                   (SELECT r.result FROM sb_cert_recheck r
                      WHERE r.cert_id=g.id ORDER BY r.id DESC LIMIT 1) AS recheck_result,
                   (SELECT r.note FROM sb_cert_recheck r
                      WHERE r.cert_id=g.id ORDER BY r.id DESC LIMIT 1) AS recheck_note
            FROM sb_salt_mound m
            JOIN sb_crystal_grade g ON g.id=m.grade_cert_id
            JOIN sb_brine_seal s ON s.id=g.brine_seal_id
            ORDER BY m.stacked_at DESC
            """
        )
        items: List[Dict[str, Any]] = []
        for row in rows:
            cert_view = {
                "id": row["cert_id"],
                "qualified": row["qualified"],
                "voided": row["voided"],
            }
            lamp = self.policy.grade_lamp(cert_view, seal_status=row["seal_status"])
            if row["recheck_result"] == "fail" and row["recheck_note"]:
                lamp["reasons"] = [
                    f"复检未过已暂扣：{row['recheck_note']}" if "复检未过" in reason else reason
                    for reason in lamp["reasons"]
                ]
            items.append(
                {
                    "mound_id": row["mound_id"],
                    "mound_code": row["mound_code"],
                    "yard_slot": row["yard_slot"],
                    "remain_ton": row["remain_ton"],
                    "stacked_ton": row["stacked_ton"],
                    "cert_id": row["cert_id"],
                    "cert_code": row["cert_code"],
                    "grade_class": row["grade_class"],
                    "qualified": row["qualified"],
                    "voided": row["voided"],
                    "seal_status": row["seal_status"],
                    "recheck_result": row["recheck_result"],
                    "lamp": lamp["lamp"],
                    "reasons": lamp["reasons"],
                }
            )
        return items

    def dispatch_deduct(
        self,
        actor: OperatorProfile,
        mound_id: int,
        ship_ton: float,
        consignee: str,
        *,
        seal_checked: bool = False,
        scale_zeroed: bool = False,
        witness: str = "",
    ) -> Dict[str, Any]:
        # —— 快速预检：友好报错，且不占用坨秤锁 ——
        self.policy.mound_remain_ok(mound_id, ship_ton)
        pre_mound = self.store.fetch_one(
            "SELECT grade_cert_id FROM sb_salt_mound WHERE id=?", (mound_id,)
        )
        if not pre_mound:
            raise PolicyViolation("MOUND_MISSING", "堆坨不存在")
        self.policy.assert_grade_qualified_for_ship(pre_mound["grade_cert_id"])

        # —— 坨秤互斥：一次性 lease，同账号双请求同样互斥 ——
        lock_key = f"mound:{mound_id}"
        lease = self.mutex.acquire_lease(lock_key, actor.username, ttl_seconds=20)
        if lease is None:
            raise PolicyViolation("MOUND_LOCKED", "坨秤正被其它司磅占用，互斥未放行")

        ship_id = 0
        code = _ship_code()
        new_remain: Optional[float] = None
        try:
            shipped_at = self.store.now_iso()
            # —— 甲口径核心：证合格标记核验与扣余写入在同一数据库事务内 ——
            with self.store.transaction() as conn:
                fresh = conn.execute(
                    "SELECT remain_ton, grade_cert_id FROM sb_salt_mound WHERE id=?",
                    (mound_id,),
                ).fetchone()
                if not fresh:
                    raise PolicyViolation("MOUND_MISSING", "堆坨不存在")

                cert = conn.execute(
                    "SELECT * FROM sb_crystal_grade WHERE id=?",
                    (fresh["grade_cert_id"],),
                ).fetchone()
                if not cert:
                    raise PolicyViolation("CERT_MISSING", "分级证不存在")
                # 同事务内复核有效灯态（含最新复检 fail 暂扣）；不过即整段回滚。
                self.policy.assert_grade_hold_clear(dict(cert))
                seal = conn.execute(
                    "SELECT status FROM sb_brine_seal WHERE id=?",
                    (cert["brine_seal_id"],),
                ).fetchone()
                if not seal or seal["status"] != "sealed":
                    raise PolicyViolation("SEAL_BROKEN", "分级证关联快照未封存，禁止发运")

                # 条件原子扣减：余盐不足或已被并发改动时 rowcount=0，整段失败。
                upd = conn.execute(
                    """
                    UPDATE sb_salt_mound
                       SET remain_ton = remain_ton - ?
                     WHERE id = ? AND remain_ton >= ?
                    """,
                    (ship_ton, mound_id, ship_ton),
                )
                if upd.rowcount != 1:
                    raise PolicyViolation("SHIP_RACE", "坨内余盐已变化或不足，扣减未生效")

                cur = conn.execute(
                    """
                    INSERT INTO sb_shipment(
                        ship_code, mound_id, grade_cert_id, ship_ton, consignee,
                        shipped_at, dispatcher
                    ) VALUES (?,?,?,?,?,?,?)
                    """,
                    (
                        code,
                        mound_id,
                        fresh["grade_cert_id"],
                        ship_ton,
                        consignee,
                        shipped_at,
                        actor.display_name,
                    ),
                )
                ship_id = int(cur.lastrowid)
                remain_row = conn.execute(
                    "SELECT remain_ton FROM sb_salt_mound WHERE id=?", (mound_id,)
                ).fetchone()
                new_remain = round(float(remain_row["remain_ton"]), 4)

            # 事务提交成功后再写扣余札记（骑缝：ship_code 同号印痕）。
            self.store.audit(
                "ship_deduct",
                "shipment",
                ship_id,
                actor.username,
                {
                    "ship_code": code,
                    "ship_ton": ship_ton,
                    "remain": new_remain,
                    "lease": lease,
                    "seal_checked": bool(seal_checked),
                    "scale_zeroed": bool(scale_zeroed),
                    "witness": witness,
                    "counterfoil": code,
                },
            )
            out = self.get_shipment(ship_id) or {}
            out["mound_remain_after"] = new_remain
            return out
        finally:
            self.mutex.release_lease(lock_key, lease)
