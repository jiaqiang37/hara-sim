"""把跑出来的 trace 烘成自包含 HTML，并可选打包成可部署的静态目录。

    python tools/build_viz.py                     # 烘 viz/hara-sim.html
    python tools/build_viz.py --watch              # 改场景/代码自动重烘
    python tools/build_viz.py --dist               # 同时产出 dist/（含随机路径与 nginx 片段）
    python tools/build_viz.py --only 11_link_down_negctl

为什么烘而不是起服务：浏览器在 ``file://`` 下不让 fetch 本地 json（CORS）。
数据内联后单文件几百 KB，双击就能看，也能直接传到服务器。
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hara_sim import run as runmod  # noqa: E402
from hara_sim import scenario as scenario_mod  # noqa: E402

TEMPLATE = ROOT / "viz" / "template.html"
OUT = ROOT / "viz" / "hara-sim.html"
PLACEHOLDER = "__HARA_DATA__"
TOKEN_FILE = ROOT / "viz" / ".deploy_token"
DIST = ROOT / "dist"
FEATURES = ROOT / "features.json"

OPS = {
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    ">":  lambda a, b: a > b,
    "<":  lambda a, b: a < b,
}


def _dig(obj, dotted: str):
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, list):
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(dotted)
    return cur


def verify_features(seed: int) -> tuple[bool, list[dict]]:
    """硬性指标闸门。

    每登记一个功能，必须同时给出三样：更新了什么 / 验证了什么 / 可视化在哪。
    验证项会**真跑对应场景**并对结果做断言；任何一项不满足，就不出页面。
    这是「硬性指标」的字面实现——不是写在文档里的承诺，是构建期的门。
    """
    if not FEATURES.exists():
        return True, []
    feats = json.loads(FEATURES.read_text(encoding="utf-8"))
    cache: dict[str, dict] = {}
    rows: list[dict] = []
    all_ok = True

    for f in feats:
        problems: list[str] = []
        if not f.get("changed"):
            problems.append("没有登记「更新了什么」")
        if not f.get("verified"):
            problems.append("没有登记「验证了什么」")
        if not f.get("viz"):
            problems.append("没有登记可视化位置")
        results = []
        for item in f.get("verified", []):
            sid = item["scenario"]
            if sid not in cache:
                scn = scenario_mod.load(ROOT / "scenarios" / f"{sid}.json")
                cache[sid] = runmod.run(scn, seed=seed)
            res = cache[sid]
            try:
                actual = _dig(res, item["metric"])
                good = bool(OPS[item["op"]](actual, item["value"]))
                note = f"{item['metric']} = {actual!r} {item['op']} {item['value']!r}"
            except Exception as exc:
                actual, good = f"<{type(exc).__name__}>", False
                note = f"{item['metric']} 取不到（{exc}）"
            results.append({"scenario": sid, "note": note, "ok": good})
            if not good:
                problems.append(f"{sid}: {note}")
        rows.append({"id": f["id"], "title": f.get("title", ""),
                     "changed": f.get("changed", []), "viz": f.get("viz", ""),
                     "results": results, "ok": not problems, "problems": problems})
        if problems:
            all_ok = False
    return all_ok, rows


def deploy_token() -> str:
    """随机长路径。生成一次后固定，避免每次部署换 URL。"""
    if TOKEN_FILE.exists():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if len(tok) >= 12:
            return tok
    tok = secrets.token_hex(12)
    TOKEN_FILE.write_text(tok, encoding="utf-8")
    return tok


def collect(seed: int, only: list[str] | None, features: list[dict] | None = None) -> dict:
    scns = scenario_mod.load_all(ROOT / "scenarios")
    if only:
        want = set(only)
        scns = [s for s in scns if s.sid in want]
    payload = {"seed": seed, "scenarios": [], "features": features or []}
    for scn in scns:
        res = runmod.run(scn, seed=seed, out_root=None, verbose=False,
                         include_records=True)
        recs = res.pop("records_dump", [])
        payload["scenarios"].append({
            "id": scn.sid,
            "description": scn.description,
            "duration_us": scn.duration_us,
            "negative_control": scn.negative_control,
            "verdict": res["verdict"],
            "failed": res["failed"],
            "vacuous": res["vacuous"],
            "invariants": res["invariants"],
            "faults": scn.faults,
            "faults_nl": res.get("faults_nl", []),
            "title_zh": res.get("title_zh", scn.sid),
            "final_wheels": res["final_wheels"],
            "final_x_m": res["final_x_m"],
            "trace_hash": res["trace_hash"],
            "bus": res["bus"],
            "records": recs,
        })
        print(f"  {scn.sid:<28} {res['verdict']:<8} {len(recs):>4} 条记录")
    return payload


def build(seed: int, only: list[str] | None, out: Path, quiet: bool = False) -> Path:
    if not TEMPLATE.exists():
        raise SystemExit(f"缺模板: {TEMPLATE}")
    ok, features = verify_features(seed)
    if not quiet:
        print("功能闸门：")
        for row in features:
            mark = "OK  " if row["ok"] else "FAIL"
            print(f"  {mark} {row['id']}  {row['title']}")
            for r in row["results"]:
                print(f"        {'✓' if r['ok'] else '✗'} {r['scenario']}: {r['note']}")
            for pbm in row["problems"]:
                print(f"        ! {pbm}")
    if features and not ok:
        raise SystemExit("功能闸门未通过：上面的 ✗ / ! 必须处理完才能出页面")
    payload = collect(seed, only, features)
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    blob = blob.replace("</", "<\\/")          # 防止 </script> 提前闭合
    html = TEMPLATE.read_text(encoding="utf-8").replace(PLACEHOLDER, blob)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    if not quiet:
        print(f"写出: {out}  ({out.stat().st_size / 1024:.0f} KB, "
              f"{len(payload['scenarios'])} 个场景)")
    return out


def write_dist(html: Path) -> None:
    tok = deploy_token()
    site = DIST / tok
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text(html.read_text(encoding="utf-8"), encoding="utf-8")

    # 根路径给一个不含信息的 404，避免有人扫到 / 就知道这里有东西
    (DIST / "index.html").write_text(
        "<!doctype html><meta charset=utf-8><title>404</title>"
        "<body style='font:14px sans-serif;padding:40px;color:#666'>Not Found</body>",
        encoding="utf-8")

    conf = f"""# --- hara-sim 静态站（只读）---------------------------------------------
# 访问：https://DOMAIN/{tok}/   （Basic Auth）
# 没有账号的人：只能看，不能改。改内容请走 SSH + 重新 build，站点本身不提供写入口。

server {{
    listen 80;
    server_name DOMAIN;
    return 301 https://$host$request_uri;
}}

server {{
    listen 443 ssl http2;
    server_name DOMAIN;

    ssl_certificate     /etc/letsencrypt/live/DOMAIN/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/DOMAIN/privkey.pem;

    root  /var/www/hara-sim;
    index index.html;

    # 只有这个路径能拿到页面，且必须过 Basic Auth
    location = /{tok}/ {{
        auth_basic           "hara-sim";
        auth_basic_user_file /etc/nginx/.htpasswd-hara;
        try_files /{tok}/index.html =404;
        add_header Cache-Control "no-store";
    }}

    location / {{
        return 404;
    }}
}}
# ------------------------------------------------------------------------
"""
    (DIST / "nginx.conf.example").write_text(conf, encoding="utf-8")
    print(f"\n部署包: {DIST}")
    print(f"  站点目录: dist/{tok}/index.html")
    print(f"  nginx 片段: dist/nginx.conf.example")
    print(f"  访问路径: https://<域名>/{tok}/")


def watch(seed: int, only: list[str] | None, out: Path, interval: float = 1.5) -> None:
    watched = [TEMPLATE, *sorted((ROOT / "scenarios").glob("*.json")),
               *sorted((ROOT / "hara_sim").glob("*.py"))]
    stamps = {p: p.stat().st_mtime for p in watched if p.exists()}
    print(f"监听 {len(stamps)} 个文件，Ctrl+C 退出")
    while True:
        time.sleep(interval)
        changed = [p for p, m in stamps.items() if p.exists() and p.stat().st_mtime > m]
        if not changed:
            continue
        for p in changed:
            stamps[p] = p.stat().st_mtime
        print(f"\n[{time.strftime('%H:%M:%S')}] 变更: {', '.join(p.name for p in changed)}")
        try:
            build(seed, only, out)
        except SystemExit as exc:
            print(f"  构建失败: {exc}")
        except Exception as exc:                     # 单次失败不该杀掉监听
            print(f"  构建异常: {type(exc).__name__}: {exc}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser("build_viz")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--dist", action="store_true", help="同时产出可部署的 dist/")
    args = ap.parse_args(argv)

    print(f"烘焙场景 (seed={args.seed}) ...")
    html = build(args.seed, args.only, Path(args.out))
    if args.dist:
        write_dist(html)
    if args.watch:
        watch(args.seed, args.only, Path(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
