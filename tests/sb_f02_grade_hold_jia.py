"""sb_f02 红测 · 甲写法 —— 盯【发运扣余服务】增正式扣盐。

甲口径（本任务选定的正确性口径，与乙的影子发运匣不得混用）：
  发运扣余写入必须与分级证合格标记（含复检暂扣结论）在同一数据库事务内核验；
  证未过（不合格 / 作废 / 复检 fail 暂扣 / 快照失封）则整段失败回滚，
  扣余正式栏 sb_salt_mound.remain_ton 零增（即零扣减）、sb_shipment 零新增。

CRY-02 复现：CERT-CRY02 证面 qualified=1（旧合格印泥），但午后复检判 fail，
司磅误把旧绿灯当放行。基线服务只看 qualified 标，会把未过复检证当绿灯并正式扣余。

本文件在修复前运行必须 **pytest 见红**；修复（甲口径落地）后转绿。
"""
from __future__ import annotations

import pytest

from backend.policy import PolicyViolation
from backend.ship_flow import ShipmentFlow
from conftest import login_writer
from sb_f02_helpers import (
    WRITER,
    counterfoil_alignment,
    formal_deduction_state,
    seed_cry02_case,
)


def test_jia_cry02_failed_recheck_service_must_not_add_formal_deduction(client):
    """甲·服务主盯点：未过复检证走发运扣余服务，不得新增任何正式扣盐。"""
    c, store = client
    login_writer(c)
    case = seed_cry02_case(store, recheck_result="fail")
    before = formal_deduction_state(store, case["mound_id"])

    resp = c.post(
        "/api/ship/dispatch",
        json={
            "mound_id": case["mound_id"],
            "ship_ton": 2.5,
            "consignee": "南堤秤房·CRY02",
            "seal_checked": True,
            "scale_zeroed": True,
            "witness": "司磅长·竹册双签",
        },
    )

    after = formal_deduction_state(store, case["mound_id"])
    # 硬闸：必须 409 且错误码指向分级证暂扣/不合格，而不是 200 假通。
    assert resp.status_code == 409, (
        f"CRY-02 未过复检证竟被放行：status={resp.status_code} body={resp.text}"
    )
    code = (resp.json().get("detail") or {}).get("code") if resp.headers.get(
        "content-type", ""
    ).startswith("application/json") else None
    assert code in {"GRADE_HOLD", "CERT_NOT_QUALIFIED", "CERT_VOID", "SEAL_BROKEN"}, code
    # 甲口径核心：正式扣余栏零增、正式发运单零新增、余盐原样。
    assert after["ship_count"] == before["ship_count"] == 0, after
    assert after["ship_ton_sum"] == before["ship_ton_sum"] == 0.0, after
    assert after["formal_remain"] == before["formal_remain"] == 10.0, after
    # 失败不得留下半截骑缝札记。
    align = counterfoil_alignment(store, case["mound_id"])
    assert align["aligned"] == [] and align["missing_counterfoil"] == [], align


def test_jia_direct_flow_raises_grade_hold_and_rolls_back(client):
    """甲·服务层直调：同一事务内核验失败时抛 GRADE_HOLD，且无写入残留。"""
    _c, store = client
    case = seed_cry02_case(
        store, recheck_result="fail", mound_code="MOUND-CRY02-J2", cert_code="CERT-CRY02-J2"
    )
    flow = ShipmentFlow(store=store)
    with pytest.raises(PolicyViolation) as excinfo:
        flow.dispatch_deduct(WRITER, case["mound_id"], 3.0, "直调探针收货")
    assert excinfo.value.code == "GRADE_HOLD", excinfo.value.code

    state = formal_deduction_state(store, case["mound_id"])
    assert state["ship_count"] == 0
    assert state["formal_remain"] == 10.0


def test_jia_transaction_gate_also_catches_plain_unqualified_cert(client):
    """甲·回归：qualified=0 的未合格正式证同样在事务内被整段拦下。"""
    c, store = client
    login_writer(c)
    case = seed_cry02_case(
        store,
        recheck_result=None,
        cert_qualified=0,
        mound_code="MOUND-CRY02-J3",
        cert_code="CERT-CRY02-J3",
    )
    resp = c.post(
        "/api/ship/dispatch",
        json={"mound_id": case["mound_id"], "ship_ton": 1.0, "consignee": "X"},
    )
    assert resp.status_code == 409
    state = formal_deduction_state(store, case["mound_id"])
    assert state["ship_count"] == 0 and state["formal_remain"] == 10.0


def test_jia_recheck_pass_restores_green_and_deduction_commits_atomically(client):
    """甲·复检闭环：最新复检 pass 后绿灯恢复，扣余与发运单同事务落账、骑缝对齐。"""
    c, store = client
    login_writer(c)
    case = seed_cry02_case(
        store,
        recheck_result="fail",
        mound_code="MOUND-CRY02-J4",
        cert_code="CERT-CRY02-J4",
    )
    # 先 fail 必须拦。
    blocked = c.post(
        "/api/ship/dispatch",
        json={"mound_id": case["mound_id"], "ship_ton": 2.0, "consignee": "先拦"},
    )
    assert blocked.status_code == 409
    # 复检合格（过审）→ 有效合格标记恢复。
    from sb_f02_helpers import add_recheck

    add_recheck(
        store,
        case["cert_id"],
        "pass",
        note="风停后复检水分达标",
        moisture_pct=0.21,
        created_at="2025-12-03T15:10:00Z",
    )
    ok = c.post(
        "/api/ship/dispatch",
        json={
            "mound_id": case["mound_id"],
            "ship_ton": 2.0,
            "consignee": "放行收货",
            "seal_checked": True,
            "scale_zeroed": True,
            "witness": "司磅长·竹册双签",
        },
    )
    assert ok.status_code == 200, ok.text
    state = formal_deduction_state(store, case["mound_id"])
    assert state["ship_count"] == 1
    assert state["ship_ton_sum"] == pytest.approx(2.0)
    assert state["formal_remain"] == pytest.approx(8.0)
    align = counterfoil_alignment(store, case["mound_id"])
    assert align["missing_counterfoil"] == [] and len(align["aligned"]) == 1


def test_jia_read_models_exclude_recheck_held_from_qualified_views(client):
    """甲口径一致性：盐田首页 dashboard 的合格证列表与编年史健康度
    也必须把「旧合格印泥 + 最新复检 fail」的暂扣证排除/上报，不得显示为绿灯。"""
    c, store = client
    login_writer(c)
    case = seed_cry02_case(
        store,
        recheck_result="fail",
        mound_code="MOUND-CRY02-READ",
        cert_code="CERT-CRY02-READ",
    )
    dash = c.get("/api/dashboard/summary")
    assert dash.status_code == 200
    qualified_codes = {g["cert_code"] for g in dash.json()["qualified_certs"]}
    assert case["cert_code"] not in qualified_codes, qualified_codes
    assert "CERT-DEMO01" in qualified_codes

    health = c.get("/api/chronicle/health")
    assert health.status_code == 200
    body = health.json()
    assert body["healthy"] is False
    assert any("暂扣" in v or "复检" in v for v in body["violations"]), body["violations"]
    # 健康统计里的 grades_ok 同样不得计入暂扣证（种子好证仍计 1）。
    assert body["stats"]["grades_ok"] == 1, body["stats"]
