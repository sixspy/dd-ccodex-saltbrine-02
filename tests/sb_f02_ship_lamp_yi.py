"""sb_f02 红测 · 乙盯点 —— 盯【发运扣余页】缺证/证假绿可扣假通。

注意：本任务正确性口径已择定 **甲写法**（服务端同事务硬闸），不混用乙的影子发运匣。
本文件对应工单中「失败测乙盯发运扣余页缺证可扣假通」：从发运扣余页的装载契约、
证灯（lamp）数据与提交边界三个层面盯住页面层假绿——
  1. /ship 页面必须有证灯挂载位与南堤秤房规程勾验（对读印泥 / 刮砣校零 / 司磅长双签）；
  2. /api/ship/lamp 必须按「有效合格标记（含最新复检结论）」给每个坨亮绿/红灯；
  3. 页面提交所走的 /api/ship/dispatch 对缺证、未过复检证必须 409 且正式栏零增。

修复前运行必须 **pytest 见红**（基线页面无证灯、无 /api/ship/lamp，且假绿证可被扣）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from conftest import login_writer
from sb_f02_helpers import formal_deduction_state, seed_cry02_case


SHIP_PAGE_PATH = "/ship"
SHIP_ASSET_PATH = "/assets/app.js"


def test_yi_ship_page_contains_lamp_mount_and_scalehouse_ritual_gates(client):
    """页面契约：发运扣余页必须渲染证灯，并把对读印泥/刮砣校零/双签做成提交前置勾验。"""
    c, _store = client
    page = c.get(SHIP_PAGE_PATH)
    assert page.status_code == 200
    html = page.text
    # 证灯挂载位（基线 ship.html 只有 alert 与表单，没有 lamp 区）。
    assert 'id="sb-ship-lamp"' in html, "发运扣余页缺少证灯挂载位 sb-ship-lamp"
    # 南堤秤房规程三项勾验，缺一不可（翘板司磅先对读证页印泥再秤读）。
    assert 'data-sb-ritual="seal-read"' in html, "缺少「先对读分级证印泥」勾验"
    assert 'data-sb-ritual="scale-zero"' in html, "缺少「石秤砣刮盐校零」勾验"
    assert 'name="witness"' in html or 'id="sb-ship-witness"' in html, "缺少司磅长竹册双签栏"
    assert "印泥" in html, "页面须明示对读分级证印泥规程"

    js = c.get(SHIP_ASSET_PATH)
    assert js.status_code == 200
    script = js.text
    # 前端必须有纯函数证灯判定与 lamp 数据装载，且提交前拦截红灯/未勾验。
    assert "shipLampState" in script, "app.js 未暴露 shipLampState 证灯判定"
    assert "/api/ship/lamp" in script, "app.js 未装载 /api/ship/lamp 证灯"
    assert "seal_checked" in script and "scale_zeroed" in script, "提交体未携带秤房勾验"
    assert "GRADE_HOLD" in script or "recheck" in script, "前端未识别复检暂扣红灯"


def test_yi_ship_lamp_endpoint_marks_failed_recheck_mound_red(client):
    """证灯数据：CRY-02 坨（旧合格印泥 + 复检 fail）必须亮红灯并给原因；种子好坨绿灯。"""
    c, store = client
    login_writer(c)
    cry02 = seed_cry02_case(
        store, recheck_result="fail", mound_code="MOUND-CRY02-Y1", cert_code="CERT-CRY02-Y1"
    )
    resp = c.get("/api/ship/lamp")
    assert resp.status_code == 200, f"/api/ship/lamp 不存在或异常：{resp.status_code}"
    items = resp.json()["items"]
    by_mound = {int(it["mound_id"]): it for it in items}
    assert cry02["mound_id"] in by_mound
    lamp = by_mound[cry02["mound_id"]]
    assert lamp["lamp"] == "red", lamp
    assert lamp["recheck_result"] == "fail", lamp
    assert any("复检" in r or "暂扣" in r for r in lamp.get("reasons", [])), lamp
    # 种子 MOUND-DEMO01（CERT-DEMO01 合格、无复检）必须绿灯。
    seed_lamp = by_mound.get(1)
    assert seed_lamp is not None and seed_lamp["lamp"] == "green", seed_lamp


def test_yi_page_submission_for_missing_cert_cannot_false_pass(client):
    """页面假通盯点：表单填一个不存在的堆坨/缺证 ID，提交必须被挡且正式栏零增。"""
    c, store = client
    login_writer(c)
    missing_mound_id = 999999
    resp = c.post(
        "/api/ship/dispatch",
        json={
            "mound_id": missing_mound_id,
            "ship_ton": 1.0,
            "consignee": "缺证假通探针",
            "seal_checked": True,
            "scale_zeroed": True,
            "witness": "司磅长·竹册双签",
        },
    )
    assert resp.status_code == 409, resp.text
    # 缺证/缺坨不得在正式扣余栏留下任何发运单。
    rows = store.fetch_all("SELECT COUNT(*) AS c FROM sb_shipment WHERE mound_id=?", (missing_mound_id,))
    assert int(rows[0]["c"]) == 0


def test_yi_page_submission_for_cry02_red_lamp_is_blocked_with_zero_ledger_change(client):
    """页面路径复现 CRY-02：红灯坨经页面表单提交不得假通，正式扣余栏零改。"""
    c, store = client
    login_writer(c)
    case = seed_cry02_case(
        store, recheck_result="fail", mound_code="MOUND-CRY02-Y3", cert_code="CERT-CRY02-Y3"
    )
    before = formal_deduction_state(store, case["mound_id"])
    resp = c.post(
        "/api/ship/dispatch",
        json={
            "mound_id": case["mound_id"],
            "ship_ton": 4.0,
            "consignee": "页面红灯假通探针",
            "seal_checked": True,
            "scale_zeroed": True,
            "witness": "司磅长·竹册双签",
        },
    )
    assert resp.status_code == 409, f"页面红灯竟假通：{resp.status_code} {resp.text}"
    after = formal_deduction_state(store, case["mound_id"])
    assert after == before, (before, after)


def test_yi_ship_page_html_mentions_no_shadow_box_mixing():
    """口径一致性守卫：本任务择定甲口径，页面不得另建影子发运匣/升正链路造成混用。"""
    root = Path(__file__).resolve().parent.parent
    html = (root / "frontend" / "ship.html").read_text(encoding="utf-8")
    js = (root / "frontend" / "assets" / "app.js").read_text(encoding="utf-8")
    # 允许在注释/文案中说明「不设影子匣」，但不得出现影子发运匣写入接口。
    assert "/api/ship/shadow" not in js and "shadow_promote" not in js
    assert re.search(r"影子发运匣", html + js) is None or "不设影子" in (html + js)
