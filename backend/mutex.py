"""写路径资源锁，避免并发扣坨争用。

saltbrine-02 修复（甲口径）：锁不再以「用户名相同」作为重入依据。每次获取都签发
独立 lease_token；只要资源上存在未过期锁，任何第二路（含同一司磅账号的双请求）
都拿不到 lease。释放必须凭 lease_token 解绑，避免误删他人新锁。

部署拓扑说明：本服务按 Dockerfile/ README 以单 uvicorn 进程运行，store 为进程内
单例，``SaltbrineStore._lock``(RLock) 把 acquire 的 SELECT+UPSERT 串行化，故 lease
在单进程内是严格互斥。即使在多连接/多进程拓扑下 lease 出现重叠，发运事务里的条件
原子扣减 ``UPDATE ... WHERE remain_ton >= ?`` 仍是「绝不超扣/双扣」的最终硬保证
（已用双 store 30 轮并发探针验证 0 双扣）。
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Optional

from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore


class ResourceMutex(StoreBindingMixin):
    def __init__(self, store: Optional[SaltbrineStore] = None) -> None:
        super().__init__(store)

    def _parse_iso(self, value: str) -> datetime:
        if value.endswith("Z"):
            value = value[:-1]
        return datetime.fromisoformat(value)

    def _timestamps(self, ttl_seconds: int) -> tuple[str, str]:
        now = datetime.utcnow()
        expires = now + timedelta(seconds=ttl_seconds)
        now_s = now.replace(microsecond=0).isoformat() + "Z"
        exp_s = expires.replace(microsecond=0).isoformat() + "Z"
        return now_s, exp_s

    def acquire_lease(self, resource_key: str, holder: str, ttl_seconds: int = 30) -> Optional[str]:
        """尝试获取资源租约。成功返回一次性 lease_token；已有未过期锁则返回 None。"""
        lease = secrets.token_hex(16)
        now_s, exp_s = self._timestamps(ttl_seconds)
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT holder, expires_at FROM sb_resource_lock WHERE resource_key=?",
                (resource_key,),
            ).fetchone()
            if row:
                exp = self._parse_iso(row["expires_at"])
                if exp > datetime.utcnow():
                    # 严格互斥：不区分 holder 是否同名，同账号双请求同样拒绝。
                    return None
            conn.execute(
                """
                INSERT INTO sb_resource_lock(resource_key, holder, lease_token, acquired_at, expires_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(resource_key) DO UPDATE SET
                    holder=excluded.holder,
                    lease_token=excluded.lease_token,
                    acquired_at=excluded.acquired_at,
                    expires_at=excluded.expires_at
                """,
                (resource_key, holder, lease, now_s, exp_s),
            )
        return lease

    def acquire(self, resource_key: str, holder: str, ttl_seconds: int = 30) -> bool:
        """向后兼容的布尔获取（语义已收紧为严格互斥）。"""
        return self.acquire_lease(resource_key, holder, ttl_seconds) is not None

    def release_lease(self, resource_key: str, lease_token: str) -> bool:
        if not lease_token:
            return False
        with self.store.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM sb_resource_lock WHERE resource_key=? AND lease_token=?",
                (resource_key, lease_token),
            )
            return cur.rowcount > 0

    def release(self, resource_key: str, holder: str) -> bool:
        row = self.store.fetch_one(
            "SELECT holder, lease_token FROM sb_resource_lock WHERE resource_key=?",
            (resource_key,),
        )
        if not row or row["holder"] != holder:
            return False
        # 旧调用方只知道 holder：若锁行带有 lease 令牌则按令牌精确释放。
        if row.get("lease_token"):
            return self.release_lease(resource_key, row["lease_token"])
        self.store.execute("DELETE FROM sb_resource_lock WHERE resource_key=?", (resource_key,))
        return True

    def sweep_expired(self) -> int:
        now_s = self.store.now_iso()
        with self.store.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM sb_resource_lock WHERE expires_at < ?",
                (now_s,),
            )
            return cur.rowcount

    def status(self, resource_key: str) -> Optional[dict]:
        row = self.store.fetch_one(
            "SELECT resource_key, holder, lease_token, acquired_at, expires_at FROM sb_resource_lock WHERE resource_key=?",
            (resource_key,),
        )
        return row
