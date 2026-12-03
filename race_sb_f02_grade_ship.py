#!/usr/bin/env python3
"""sb_f02 / saltbrine-02 · 坨秤互斥并发双请求脚本。

场景：南堤秤房翘板，同一司磅账号（salter）对同一坨同时发出两路发运扣余请求，
打坨秤互斥。脚本默认自起一个临时 SQLite 的 uvicorn 服务，登录后用双线程
屏障齐发 POST /api/ship/dispatch，再直接对账盐仓持久层与扣余日志骑缝：

  1. 两路响应：正确互斥下恰有一路 200，另一路 409（MOUND_LOCKED/SHIP_RACE）；
  2. 台账恒等式：sb_salt_mound.remain_ton == stacked_ton - SUM(sb_shipment.ship_ton)，
     且 remain_ton >= 0（两路无锁皆扣时恒等式被打穿、余盐可为负被绝对赋值覆盖）；
  3. 骑缝对齐：每张正式发运单 ship_code 在 sb_audit_trail 的 ship_deduct 札记中
     有同号印痕（木滑轮印痕↔扣余日志骑缝）。

退出码：互斥成立且对账闭合 = 0；复现「两路皆扣」或对账失败 = 1。
用法：
  /workspace/.venv/bin/python race_sb_f02_grade_ship.py
  /workspace/.venv/bin/python race_sb_f02_grade_ship.py --base-url http://127.0.0.1:13140 --db /workspace/data/saltbrine.db
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

ROOT = Path(__file__).resolve().parent
ACCOUNT = ("salter", "brine-demo")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_health(base_url: str, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            r = httpx.get(base_url + "/api/health", timeout=2.0)
            if r.status_code == 200 and r.json().get("status") == "ok":
                return
        except Exception as exc:  # 服务尚未起来
            last = exc
        time.sleep(0.4)
    raise RuntimeError(f"服务未在 {timeout}s 内就绪：{last}")


def login(base_url: str) -> str:
    r = httpx.post(
        base_url + "/api/auth/login",
        json={"username": ACCOUNT[0], "password": ACCOUNT[1]},
        timeout=10.0,
    )
    r.raise_for_status()
    return r.json()["token"]


def fire_two(base_url: str, token: str, mound_id: int, ton: float) -> List[Dict[str, Any]]:
    barrier = threading.Barrier(2)
    results: List[Dict[str, Any]] = [None, None]  # type: ignore[list-item]

    def fire(idx: int, tag: str) -> None:
        barrier.wait()
        try:
            with httpx.Client(base_url=base_url, timeout=20.0) as client:
                r = client.post(
                    "/api/ship/dispatch",
                    headers={"X-Saltbrine-Token": token},
                    json={
                        "mound_id": mound_id,
                        "ship_ton": ton,
                        "consignee": f"南堤秤房争用-{tag}",
                        "seal_checked": True,   # 已先对读分级证印泥
                        "scale_zeroed": True,  # 石秤砣结盐已刮净校零
                        "witness": "司磅长·竹册双签",
                    },
                )
            try:
                body = r.json()
            except Exception:
                body = {"raw": r.text[:200]}
            results[idx] = {"tag": tag, "status": r.status_code, "body": body}
        except Exception as exc:
            results[idx] = {"tag": tag, "status": -1, "body": {"error": repr(exc)}}

    threads = [
        threading.Thread(target=fire, args=(0, "甲路")),
        threading.Thread(target=fire, args=(1, "乙路")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def reconcile(db_path: Path, mound_id: int, focus_codes: Optional[List[str]] = None) -> Dict[str, Any]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        mound = conn.execute(
            "SELECT mound_code, stacked_ton, remain_ton FROM sb_salt_mound WHERE id=?",
            (mound_id,),
        ).fetchone()
        agg = conn.execute(
            "SELECT COUNT(*) c, COALESCE(SUM(ship_ton),0) s FROM sb_shipment WHERE mound_id=?",
            (mound_id,),
        ).fetchone()
        codes = [r["ship_code"] for r in conn.execute(
            "SELECT ship_code FROM sb_shipment WHERE mound_id=? ORDER BY id", (mound_id,)
        )]

        def counterfoil(code: str) -> bool:
            row = conn.execute(
                """
                SELECT id FROM sb_audit_trail
                WHERE action='ship_deduct' AND entity='shipment'
                  AND json_extract(detail_json,'$.ship_code')=?
                """,
                (code,),
            ).fetchone()
            return row is not None

        # 本次并发双请求产生的单号才是骑缝核对焦点；种子历史单（无审计札记）不纳入判定。
        focus = [c for c in (focus_codes or []) if c]
        aligned = [c for c in focus if counterfoil(c)]
        missing = [c for c in focus if not counterfoil(c)]
        return {
            "mound": dict(mound) if mound else None,
            "ship_count": int(agg["c"]),
            "ship_sum": round(float(agg["s"]), 4),
            "codes": codes,
            "focus_codes": focus,
            "aligned_counterfoils": aligned,
            "missing_counterfoils": missing,
            "identity_ok": bool(
                mound
                and abs(float(mound["remain_ton"]) - (float(mound["stacked_ton"]) - float(agg["s"]))) < 1e-6
                and float(mound["remain_ton"]) >= -1e-9
            ),
        }
    finally:
        conn.close()


def render_report(args: argparse.Namespace, responses: List[Dict[str, Any]], rec: Dict[str, Any], server_mode: str) -> bool:
    ok_count = sum(1 for r in responses if r["status"] == 200)
    blocked = [r for r in responses if r["status"] == 409]
    exclusivity_ok = ok_count == 1 and len(blocked) == 1
    counterfoil_ok = not rec["missing_counterfoils"]
    passed = exclusivity_ok and rec["identity_ok"] and counterfoil_ok

    print("=" * 72)
    print("滩涂班报 · saltbrine-02 / CRY-02 · 坨秤互斥并发双请求札记")
    print(f"时间(UTC)        : {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
    print(f"服务模式         : {server_mode}")
    print(f"靶标坨 ID        : {args.mound_id}  每路吨数: {args.ton}")
    print(f"秤房规程         : 先对读分级证印泥 → 刮净石秤砣结盐校零 → 司磅长竹册双签")
    print("-" * 72)
    for r in responses:
        detail = r["body"] if r["status"] != 409 else (r["body"].get("detail") or r["body"])
        print(f"[{r['tag']}] HTTP {r['status']}  {json.dumps(detail, ensure_ascii=False)[:220]}")
    print("-" * 72)
    m = rec["mound"] or {}
    print(f"堆坨台账         : {m.get('mound_code')} 入库 {m.get('stacked_ton')}t / 现余 {m.get('remain_ton')}t")
    print(f"正式发运单       : {rec['ship_count']} 张，合计 {rec['ship_sum']}t")
    print(f"骑缝对齐(本次印痕↔日志): 焦点单号 {len(rec['focus_codes'])} 张，对齐 {len(rec['aligned_counterfoils'])} 张"
          + (f"，缺骑缝 {rec['missing_counterfoils']}" if rec["missing_counterfoils"] else ""))
    print(f"台账恒等式闭合   : {'是' if rec['identity_ok'] else '否（两路无锁皆扣，账被打穿）'}")
    print(f"互斥判定         : 成功 {ok_count} 路 / 拦截 {len(blocked)} 路 → "
          f"{'互斥成立' if exclusivity_ok else '互斥失效（两路皆扣或异常）'}")
    print("=" * 72)
    if passed:
        print("结论：GREEN —— 坨秤互斥有效，仅一路正式扣余，台账与骑缝全部对齐。")
    else:
        print("结论：RED —— 复现 CRY-02 争用缺陷：两路并发无有效互斥（同账号锁重入 + 绝对赋值），")
        print("      两路正式扣盐皆落账，正式扣余栏被打穿。须按甲口径在同一事务内核验+条件扣减+lease 互斥。")
    return passed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=None, help="已运行的服务地址；不给定则自起临时服务")
    ap.add_argument("--db", default=None, help="对账用 SQLite 路径（自起服务时自动使用临时库）")
    ap.add_argument("--mound-id", type=int, default=1)
    ap.add_argument("--ton", type=float, default=20.0)
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()

    proc: Optional[subprocess.Popen] = None
    db_path: Optional[Path] = Path(args.db) if args.db else None
    base_url = args.base_url
    server_mode = "external"
    try:
        if base_url is None:
            db_dir = Path(tempfile.mkdtemp(prefix="sb_f02_race_"))
            db_path = db_dir / "race.db"
            port = args.port or free_port()
            base_url = f"http://127.0.0.1:{port}"
            env = dict(os.environ)
            env["SALTBRINE_DB"] = str(db_path)
            env["SALTBRINE_PORT"] = str(port)
            proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            server_mode = f"spawned uvicorn pid={proc.pid} db={db_path}"
            wait_health(base_url)

        token = login(base_url)
        responses = fire_two(base_url, token, args.mound_id, args.ton)
        assert db_path is not None and db_path.is_file(), f"数据库不存在：{db_path}"
        # 给审计/连接落盘一点余量。
        time.sleep(0.3)
        focus_codes = [
            (r.get("body") or {}).get("item", {}).get("ship_code")
            for r in responses
            if r.get("status") == 200
        ]
        rec = reconcile(db_path, args.mound_id, focus_codes=focus_codes)
        passed = render_report(args, responses, rec, server_mode)
        return 0 if passed else 1
    except Exception as exc:
        print(f"脚本执行失败：{type(exc).__name__}: {exc}")
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                out = proc.communicate(timeout=5)[0]
                print("---- uvicorn 输出尾部 ----")
                print("\n".join(out.splitlines()[-25:]))
            except Exception:
                proc.kill()
        return 2
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except Exception:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
