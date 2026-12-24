#!/usr/bin/env python3
"""Sync sources from laoma528/awesome-zhuiju-free into WebHomeTV/FongMi-ready configs.

Data source: https://github.com/laoma528/awesome-zhuiju-free (CC BY 4.0)
Generator:   sync_sources.py

Outputs (under --out, default ./out):
  zhuiju-vod-multi.json        Passthrough multi-warehouse config ({"urls":[...]}) for WebHomeTV/FongMi
  zhuiju-live.json             Live playlist config built from the "subscription" category
  zhuiju-vod-clean-multi.json  Multi-warehouse config pointing at sanitized copies in ./clean/ (clean mode)
  clean/<id>.json              Sanitized single-warehouse configs (no hosts/doh/proxy/spider, CMS sites only)
  report.md                    Human-readable probe report

Only Python 3 stdlib is required.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_SOURCE = "https://raw.githubusercontent.com/laoma528/awesome-zhuiju-free/main/resources/resources.json"
MIRRORS = [
    DEFAULT_SOURCE,
    "https://cdn.jsdelivr.net/gh/laoma528/awesome-zhuiju-free@main/resources/resources.json",
    "https://gh-proxy.com/" + DEFAULT_SOURCE,
]
UA = "okhttp/3.15"
MAX_BYTES = 2_500_000
# Top-level keys dropped in clean mode (can redirect DNS / proxy traffic / run code).
RISKY_TOP_KEYS = ["hosts", "doh", "proxy", "rules", "ads", "headers", "spider", "flags", "lives"]
KEEP_TOP_KEYS = ["wallpaper", "logo", "notice", "danmaku", "sites", "parses"]
SITE_KEEP_KEYS = [
    "key", "name", "lang", "type", "api", "ext", "playUrl", "searchable", "quickSearch",
    "changeable", "playerType", "style", "categories", "header", "click", "indexs",
]


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def ascii_host(url: str) -> str:
    """Percent/IDN-safe URL for urllib (keeps path/query untouched)."""
    try:
        p = urllib.parse.urlsplit(url)
        host = p.hostname or ""
        try:
            host_ascii = host.encode("idna").decode("ascii")
        except Exception:
            # Built-in idna codec (IDNA 2003) rejects some CJK labels; fall back to per-label punycode.
            labels = []
            for label in host.split("."):
                if label.isascii():
                    labels.append(label)
                else:
                    labels.append("xn--" + label.encode("punycode").decode("ascii"))
            host_ascii = ".".join(labels)
        if host == host_ascii and url.isascii():
            return url
        netloc = host_ascii + (f":{p.port}" if p.port else "")
        path = urllib.parse.quote(p.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = urllib.parse.quote(p.query, safe="=&%:@!$'()*+,;/?-._~")
        return urllib.parse.urlunsplit((p.scheme, netloc, path, query, p.fragment))
    except Exception:
        return url


def fetch(url: str, timeout: float) -> tuple[int, bytes, str]:
    """Return (http_code, body, final_url). Raises on network error."""
    req = urllib.request.Request(ascii_host(url), headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read(MAX_BYTES)
        return resp.status, body, resp.geturl()


def decode_text(body: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return body.decode(enc)
        except UnicodeDecodeError:
            continue
    return body.decode("utf-8", "replace")


def parse_json_lenient(text: str):
    """TVBox configs in the wild use // comments, trailing commas and raw control chars."""
    text = text.lstrip("\ufeff").strip()
    candidates = [text]
    cleaned = re.sub(r"(?m)^\s*//.*$", "", text)
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.S)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    if cleaned != text:
        candidates.append(cleaned)
    last_err: Exception | None = None
    for cand in candidates:
        try:
            return json.loads(cand, strict=False)
        except Exception as e:
            last_err = e
        try:
            return json.JSONDecoder(strict=False).raw_decode(cand.lstrip())[0]
        except Exception as e:
            last_err = e
    raise last_err


def classify(config: dict) -> dict:
    """Inspect a single-warehouse config."""
    sites = config.get("sites") if isinstance(config.get("sites"), list) else []
    types = {"0": 0, "1": 0, "3": 0, "4": 0, "other": 0}
    api_kinds = {"jar": 0, "js": 0, "py": 0, "http": 0}
    for s in sites:
        if not isinstance(s, dict):
            continue
        t = str(s.get("type"))
        types[t if t in types else "other"] += 1
        api = str(s.get("api") or "")
        if api.startswith("csp_") or t == "3" and not (".js" in api or api.startswith(("js:", "py:"))):
            api_kinds["jar"] += 1
        elif ".js" in api or api.startswith(("js:", "./lib", "node:")):
            api_kinds["js"] += 1
        elif api.startswith("py:") or ".py" in api:
            api_kinds["py"] += 1
        else:
            api_kinds["http"] += 1
    return {
        "sites": len(sites),
        "types": types,
        "api_kinds": api_kinds,
        "has_spider": bool(config.get("spider")),
        "risky_fields": [k for k in ("hosts", "doh", "proxy", "rules", "ads", "headers") if config.get(k)],
    }


def probe_config(url: str, timeout: float) -> dict:
    res = {"url": url, "kind": "error", "note": ""}
    try:
        code, body, _ = fetch(url, timeout)
    except urllib.error.HTTPError as e:
        res["note"] = f"HTTP {e.code}"
        return res
    except Exception as e:
        res["note"] = f"{type(e).__name__}: {str(e)[:60]}"
        return res
    if code not in (200, 206):
        res["note"] = f"HTTP {code}"
        return res
    text = decode_text(body)
    stripped = text.lstrip()
    if stripped.startswith(("<!doctype", "<html", "<HTML")) or body[:2] in (b"\xff\xd8", b"\x89P"):
        res["note"] = "返回的不是 JSON（HTML 页面或图片）"
        return res
    try:
        cfg = parse_json_lenient(text)
    except Exception as e:
        res["note"] = f"JSON 解析失败：{str(e)[:40]}"
        return res
    if not isinstance(cfg, dict):
        res["note"] = "顶层不是 JSON 对象"
        return res
    if cfg.get("msg"):
        res["note"] = f"msg: {str(cfg.get('msg'))[:40]}"
        return res
    if isinstance(cfg.get("urls"), list):
        lines = [x for x in cfg["urls"] if (isinstance(x, str) and x) or (isinstance(x, dict) and x.get("url"))]
        res["kind"] = "multi"
        res["lines"] = [{"name": (x.get("name") if isinstance(x, dict) else "") or (x.get("url") if isinstance(x, dict) else x),
                         "url": x.get("url") if isinstance(x, dict) else x} for x in lines]
        res["note"] = f"多仓 urls x{len(lines)}"
        return res
    if isinstance(cfg.get("storeHouse"), list):
        res["kind"] = "storehouse"
        res["note"] = "影视仓 storeHouse 多仓（FongMi/WebHomeTV 不支持）"
        return res
    if isinstance(cfg.get("sites"), list):
        res["kind"] = "single"
        res.update(classify(cfg))
        res["note"] = f"单仓 sites={res['sites']} jar/js/py/http={res['api_kinds']['jar']}/{res['api_kinds']['js']}/{res['api_kinds']['py']}/{res['api_kinds']['http']}"
        return res
    res["note"] = f"无 urls/sites 字段，keys={list(cfg.keys())[:5]}"
    return res


def sanitize_single(config: dict) -> tuple[dict | None, int]:
    """Return (cleaned config or None, number of kept sites)."""
    sites = []
    for s in config.get("sites") or []:
        if not isinstance(s, dict):
            continue
        if str(s.get("type")) not in ("0", "1"):
            continue
        api = str(s.get("api") or "")
        if api.startswith(("csp_", "js:", "py:", "node:")):
            continue
        if not api and str(s.get("type")) != "0":
            continue
        sites.append({k: v for k, v in s.items() if k in SITE_KEEP_KEYS})
    if not sites:
        return None, 0
    out = {}
    for k in KEEP_TOP_KEYS:
        if k in config:
            out[k] = config[k]
    out["sites"] = sites
    parses = []
    for p in config.get("parses") or []:
        if isinstance(p, dict) and p.get("type") in (0, 1, "0", "1"):
            parses.append({k: v for k, v in p.items() if k in ("name", "type", "url", "flag")})
    if parses:
        out["parses"] = parses
    return out, len(sites)


def probe_live(url: str, timeout: float) -> dict:
    res = {"url": url, "kind": "error", "note": ""}
    try:
        code, body, _ = fetch(url, timeout)
        text = decode_text(body[:200_000])
    except urllib.error.HTTPError as e:
        res["note"] = f"HTTP {e.code}"
        return res
    except Exception as e:
        res["note"] = f"{type(e).__name__}: {str(e)[:60]}"
        return res
    head = text.lstrip()[:400]
    if head.startswith(("<!doctype", "<html", "<HTML")) or "github.com" in (res["url"] or ""):
        res["note"] = "不是直播源文本（网页/仓库）"
        return res
    if ("#EXTM3U" in text) or ("#genre" in text) or ".m3u8" in text or ".ts" in text or ",#genre" in text:
        res["kind"] = "live"
        res["note"] = f"直播源文本 {len(body)}B"
    else:
        res["note"] = "内容不像 m3u/txt 直播源"
    return res


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "src"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=None, help="resources.json URL (default: upstream raw, with mirrors fallback)")
    ap.add_argument("--out", default="out", help="output directory (default: ./out)")
    ap.add_argument("--timeout", type=float, default=12.0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--base-url", default=None,
                    help="public base URL that serves <out>/clean/, used in zhuiju-vod-clean-multi.json")
    ap.add_argument("--no-probe", action="store_true", help="skip probing; trust upstream availability report only")
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    clean_dir = out_dir / "clean"
    out_dir.mkdir(parents=True, exist_ok=True)
    clean_dir.mkdir(parents=True, exist_ok=True)

    # 1. load resources.json
    src_candidates = [args.src] if args.src else MIRRORS
    data = None
    for u in src_candidates:
        try:
            _, body, _ = fetch(u, 20)
            data = json.loads(decode_text(body))
            log(f"[src] loaded {len(data.get('resources', []))} resources from {u}")
            break
        except Exception as e:
            log(f"[src] failed {u}: {e}")
    if not data:
        log("failed to load resources.json from all mirrors")
        return 1
    resources = data.get("resources", [])
    attribution = {
        "_meta": {
            "source": "https://github.com/laoma528/awesome-zhuiju-free",
            "license": "CC BY 4.0",
            "upstream_updated_at": data.get("updated_at"),
            "generated_at": now_iso(),
            "generator": "sync_sources.py",
        }
    }

    tv_items = [r for r in resources if r.get("category") == "tvbox_config"]
    live_items = [r for r in resources if r.get("category") == "subscription"]

    # 2. probe VOD configs
    log(f"[probe] {len(tv_items)} tvbox_config entries")
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        results = list(ex.map(lambda r: (r, probe_config(r["url"], args.timeout)), tv_items))
    log(f"[probe] {len(live_items)} subscription entries")
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        live_results = list(ex.map(lambda r: (r, probe_live(r["url"], args.timeout)), live_items))

    # 3. passthrough multi-warehouse (FongMi/WebHomeTV urls format)
    urls = []
    seen = set()
    for r, pr in results:
        if pr["kind"] in ("single", "multi") and r["url"] not in seen:
            seen.add(r["url"])
            urls.append({"name": r["name"], "url": r["url"]})
    passthrough = dict(attribution)
    passthrough["urls"] = urls
    (out_dir / "zhuiju-vod-multi.json").write_text(json.dumps(passthrough, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. live config
    lives = []
    for r, lr in live_results:
        if lr["kind"] == "live":
            lives.append({"name": r["name"], "type": 0, "url": r["url"], "ua": "", "epg": "", "playerType": 1})
    live_cfg = dict(attribution)
    live_cfg["lives"] = lives
    (out_dir / "zhuiju-live.json").write_text(json.dumps(live_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5. clean mode: fetch, sanitize, write local copies + multi-warehouse pointing at them
    clean_entries = []
    clean_report = []
    if not args.no_probe:
        clean_jobs = []  # (display name, url, file slug)
        for r, pr in results:
            if pr["kind"] == "single":
                clean_jobs.append((r["name"], r["url"], r["id"]))
            elif pr["kind"] == "multi":
                for i, line in enumerate(pr.get("lines", [])):
                    clean_jobs.append((f"{r['name']}/{line['name']}", line["url"], f"{r['id']}-{i}-{slug(line['name'])}"))
        with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
            clean_results = list(ex.map(lambda j: (j, probe_config(j[1], args.timeout)), clean_jobs))
        base = (args.base_url or "https://raw.githubusercontent.com/<YOUR_GITHUB_USER>/<YOUR_REPO>/main/out").rstrip("/")
        for i, (job, pr) in enumerate(clean_results):
            disp, url, file_slug = job
            if pr["kind"] != "single":
                if pr["kind"] == "multi":
                    clean_report.append((disp, url, "-", "-", f"嵌套多仓，已忽略（{pr['note']}）"))
                else:
                    clean_report.append((disp, url, "-", "-", f"不可用（{pr['note']}）"))
                continue
            try:
                _, body, _ = fetch(url, args.timeout)
                cfg = parse_json_lenient(decode_text(body))
            except Exception as e:
                clean_report.append((disp, url, "-", "-", f"清洗失败: {e}"))
                continue
            cleaned, kept = sanitize_single(cfg)
            if not cleaned:
                clean_report.append((disp, url, "0", "-", "清洗后无 type 0/1 站点，已剔除"))
                continue
            fname = f"{file_slug}.json"
            payload = dict(attribution)
            payload.update(cleaned)
            (clean_dir / fname).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            clean_entries.append({"name": disp, "url": f"{base}/clean/{fname}"})
            clean_report.append((disp, url, str(kept), fname, "ok"))
        clean_multi = dict(attribution)
        clean_multi["urls"] = clean_entries
        (out_dir / "zhuiju-vod-clean-multi.json").write_text(json.dumps(clean_multi, ensure_ascii=False, indent=2), encoding="utf-8")

    # 6. report
    lines = [
        "# awesome-zhuiju-free 同步报告",
        "",
        f"- 生成时间：{now_iso()}",
        f"- 上游数据：https://github.com/laoma528/awesome-zhuiju-free（CC BY 4.0，updated_at={data.get('updated_at')}）",
        f"- 可用多仓线路（透传）：{len(urls)} 条 → `zhuiju-vod-multi.json`",
        f"- 清洗后多仓线路（无 hosts/doh/proxy/spider，仅保留 type 0/1 采集站）：{len(clean_entries)} 条 → `zhuiju-vod-clean-multi.json`",
        f"- 直播源：{len(lives)} 条 → `zhuiju-live.json`",
        "",
        "## tvbox_config 探测结果",
        "",
        "| 名称 | URL | 结果 | 站点数 | jar/js/py/http | 风险字段 | 备注 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r, pr in results:
        kinds = pr.get("api_kinds")
        ks = f"{kinds['jar']}/{kinds['js']}/{kinds['py']}/{kinds['http']}" if kinds else "-"
        risky = ",".join(pr.get("risky_fields", [])) or "-"
        lines.append(f"| {r['name']} | {r['url']} | {pr['kind']} | {pr.get('sites', '-')} | {ks} | {risky} | {pr['note']} |")
    lines += [
        "",
        "## subscription 探测结果",
        "",
        "| 名称 | URL | 结果 | 备注 |",
        "|---|---|---|---|",
    ]
    for r, lr in live_results:
        lines.append(f"| {r['name']} | {r['url']} | {lr['kind']} | {lr['note']} |")
    if clean_report:
        lines += [
            "",
            "## 清洗明细（clean/）",
            "",
            "| 名称 | 原始 URL | 保留站点数 | 输出文件 | 备注 |",
            "|---|---|---|---|---|",
        ]
        for disp, url, kept, fname, note in clean_report:
            lines.append(f"| {disp} | {url} | {kept} | {fname} | {note} |")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"[done] outputs in {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
