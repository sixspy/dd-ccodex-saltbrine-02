"""sb_f02 红测 · 争用 —— 盯【坨秤互斥】：两路并发无有效互斥时皆扣。

复现方式：同一司磅账号（同一枚登录令牌 → 同一 holder 名）对同一坨同时发起两路
发运扣余，每路吨数各自不超过余盐、但合计超过余盐。基线 ResourceMutex 以
``holder == 用户名`` 判定，同账号双请求被当作可重入而双双放行；扣减又是
``remain = 旧值 - 吨数`` 的绝对赋值，两路都从同一旧值计算，结果两路正式发运单
全部落账（两路皆扣），堆坨台账与发运日志对账被打穿。

修复口径（甲）：锁改为每次获取签发独立 lease 令牌，任一未过期锁都拒绝第二路
（含同账号）；扣减改为事务内条件原子更新 ``remain = remain - ? WHERE remain >= ?``。

本文件在修复前运行必须 **pytest 见红**。
"""
from __future__ import annotations

import threading

import pytest

from backend.mutex import ResourceMutex
from backend.ship_flow import ShipmentFlow
from sb_f02_helpers import WRITER, formal_deduction_state, seed_cry02_case


def test_race_mutex_lease_excludes_same_holder_double_acquire(client):
    """互斥原语：同账号两路并发抢同一坨秤锁，只允许一路拿到 lease。"""
    _c, store = client
    mutex = ResourceMutex(store=store)
    barrier = threading.Barrier(2)
    tokens: dict[str, object] = {}
    errors: list[str] = []

    def acquire(tag: str) -> None:
        barrier.wait()
        try:
            tokens[tag] = mutex.acquire_lease("mound:race-unit", "salter", ttl_seconds=30)
        except Exception as exc:  # 红测基线无 acquire_lease
            errors.append(f"{tag}:{type(exc).__name__}:{exc}")

    threads = [threading.Thread(target=acquire, args=(tag,)) for tag in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    won = [tag for tag, tok in tokens.items() if tok]
    assert len(won) == 1, f"同账号双抢锁应只赢一路，实际 tokens={tokens}"
    # 赢的 lease 必须是一次性令牌，且与锁行内令牌一致。
    winner = won[0]
    lock_row = store.fetch_one(
        "SELECT holder, lease_token FROM sb_resource_lock WHERE resource_key=?",
        ("mound:race-unit",),
    )
    assert lock_row is not None
    assert lock_row["lease_token"] == tokens[winner]
    mutex.release_lease("mound:race-unit", tokens[winner])


def _run_concurrent_dispatches(store, mound_id: int, ton_a: float, ton_b: float, rounds: int = 1):
    outcomes: list[tuple[str, str, str]] = []
    for _ in range(rounds):
        barrier = threading.Barrier(2)

        def fire(tag: str, ton: float) -> None:
            barrier.wait()
            try:
                flow = ShipmentFlow(store=store)
                row = flow.dispatch_deduct(WRITER, mound_id, ton, f"争用收货-{tag}")
                outcomes.append((tag, "OK", str(row.get("ship_code"))))
            except Exception as exc:
                outcomes.append((tag, "ERR", getattr(exc, "code", type(exc).__name__)))

        threads = [
            threading.Thread(target=fire, args=("A", ton_a)),
            threading.Thread(target=fire, args=("B", ton_b)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    return outcomes


def test_race_two_concurrent_paths_only_one_deduction(client):
    """端到端：同坨双请求（各 6 吨、余盐 10）不得两路皆扣；正式栏与发运单必须对账闭合。"""
    _c, store = client
    case = seed_cry02_case(
        store,
        recheck_result=None,
        stacked_ton=10.0,
        remain_ton=10.0,
        mound_code="MOUND-RACE-01",
        cert_code="CERT-RACE-01",
    )
    outcomes = _run_concurrent_dispatches(store, case["mound_id"], 6.0, 6.0)

    ok = [o for o in outcomes if o[1] == "OK"]
    blocked = [o for o in outcomes if o[1] == "ERR"]
    assert len(ok) == 1, f"应恰好一路扣成功，实际 outcomes={outcomes}"
    assert len(blocked) == 1 and blocked[0][2] in {"MOUND_LOCKED", "SHIP_RACE"}, outcomes

    state = formal_deduction_state(store, case["mound_id"])
    assert state["ship_count"] == 1, state
    assert state["ship_ton_sum"] == pytest.approx(6.0), state
    assert state["formal_remain"] == pytest.approx(4.0), state
    # 台账恒等式：入库吨 = 正式发运合计 + 当前余盐。
    mound = state["mound"]
    assert abs(mound["stacked_ton"] - state["ship_ton_sum"] - mound["remain_ton"]) < 1e-6, state
    assert mound["remain_ton"] >= 0


@pytest.mark.parametrize("round_idx", range(5))
def test_race_repeated_double_requests_never_over_deduct(client, round_idx):
    """连发 5 轮独立坨，每轮双路并发；任何一轮都不得打穿坨秤互斥。"""
    _c, store = client
    case = seed_cry02_case(
        store,
        recheck_result=None,
        stacked_ton=20.0,
        remain_ton=20.0,
        mound_code=f"MOUND-RACE-R{round_idx}",
        cert_code=f"CERT-RACE-R{round_idx}",
    )
    outcomes = _run_concurrent_dispatches(store, case["mound_id"], 12.0, 12.0)
    ok = [o for o in outcomes if o[1] == "OK"]
    state = formal_deduction_state(store, case["mound_id"])
    assert len(ok) == 1, (round_idx, outcomes)
    assert state["ship_count"] == 1
    assert state["ship_ton_sum"] == pytest.approx(12.0)
    assert state["formal_remain"] == pytest.approx(8.0)
    assert state["mound"]["remain_ton"] >= 0
