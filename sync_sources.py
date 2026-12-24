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
import html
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


def render_index(base: str, generated_at: str, upstream_updated_at, vod_count: int,
                 clean_count: int, live_count: int, repo_url: str | None,
                 vod_rows: list | None = None, live_rows: list | None = None,
                 clean_rows: list | None = None) -> str:
    """Static landing page listing the three generated configs + embedded probe report."""
    e = html.escape
    b = base.rstrip("/")

    def kind_badge(kind: str) -> str:
        cls = "ok" if kind in ("single", "multi", "live") else "bad"
        return f'<span class="kind {cls}">{e(str(kind))}</span>'

    def table(headers: list[str], rows: list[str]) -> str:
        th = "".join(f"<th>{e(h)}</th>" for h in headers)
        return f'<div class="table-wrap"><table><thead><tr>{th}</tr></thead><tbody>\n' + "\n".join(rows) + "\n</tbody></table></div>"

    vod_html_rows = []
    for name, url, kind, sites, ks, risky, note in (vod_rows or []):
        vod_html_rows.append(
            f'<tr><td title="{e(url)}">{e(str(name))}</td><td>{kind_badge(kind)}</td>'
            f'<td class="num">{e(str(sites))}</td><td class="mono">{e(ks)}</td>'
            f'<td class="mono">{e(risky)}</td><td class="note">{e(note)}</td></tr>'
        )
    live_html_rows = []
    for name, url, kind, note in (live_rows or []):
        live_html_rows.append(
            f'<tr><td title="{e(url)}">{e(str(name))}</td><td>{kind_badge(kind)}</td>'
            f'<td class="note">{e(note)}</td></tr>'
        )
    clean_html_rows = []
    for disp, url, kept, fname, note in (clean_rows or []):
        out = f'<a href="clean/{e(fname)}">{e(fname)}</a>' if fname not in ("-", "") else "-"
        clean_html_rows.append(
            f'<tr><td title="{e(url)}">{e(str(disp))}</td><td class="num">{e(str(kept))}</td>'
            f'<td class="mono">{out}</td><td class="note">{e(str(note))}</td></tr>'
        )
    report_html = "\n".join([
        '  <section class="report" id="report">',
        '    <h2>探测报告</h2>',
        f'    <p class="meta">生成于 {e(generated_at)} · 上游数据 updated_at={e(str(upstream_updated_at or "unknown"))} · '
        f'可用线路（透传）{vod_count} 条 · 清洗后线路 {clean_count} 条 · 直播源 {live_count} 条</p>',
        '    <h3>点播配置探测（tvbox_config）</h3>',
        table(["名称", "结果", "站点数", "jar/js/py/http", "风险字段", "备注"], vod_html_rows),
        '    <h3>直播源探测（subscription）</h3>',
        table(["名称", "结果", "备注"], live_html_rows),
        '    <h3>清洗明细（clean/）</h3>',
        table(["名称", "保留站点数", "输出文件", "备注"], clean_html_rows),
        '  </section>',
    ])
    cards = [
        {
            "no": "①", "id": "u-vod", "title": "透传多仓", "badge": "源最多",
            "desc": f"直接引用上游列出的 {vod_count} 条配置（单仓 + 多仓），线路最全。"
                    "配置里自带的 hosts / doh / proxy 会被客户端应用，csp_ 站点会下载并运行第三方 spider jar"
                    "（WebHomeTV 会先弹「远程依赖确认」）。",
            "url": f"{b}/zhuiju-vod-multi.json",
        },
        {
            "no": "②", "id": "u-clean", "title": "清洗多仓", "badge": "最安全",
            "desc": f"脚本把每个源重新下载清洗：删掉 hosts / doh / proxy / rules / ads / headers / spider，"
                    f"只保留 type 0/1 的苹果 CMS 采集站，共 {clean_count} 条线路。不执行任何第三方 jar，源比 ① 少。",
            "url": f"{b}/zhuiju-vod-clean-multi.json",
        },
        {
            "no": "③", "id": "u-live", "title": "直播源", "badge": "IPTV",
            "desc": f"直播配置（{{\"lives\":[...]}}）：从上游 subscription 分类里探测可用的 m3u / txt 直播源，"
                    f"共 {live_count} 条。填到 WebHomeTV 的直播配置里使用。",
            "url": f"{b}/zhuiju-live.json",
        },
    ]
    card_html = []
    for c in cards:
        card_html.append(f"""      <article class="card">
        <div class="card-top"><h2><span class="no">{c["no"]}</span>{e(c["title"])}</h2><span class="badge">{e(c["badge"])}</span></div>
        <p class="desc">{e(c["desc"])}</p>
        <div class="url-row"><code id="{c["id"]}">{e(c["url"])}</code><button type="button" data-copy="{c["id"]}">复制</button></div>
      </article>""")
    extra_links = [
        '<a href="zhuiju-vod-multi.json">透传 JSON</a>',
        '<a href="zhuiju-vod-clean-multi.json">清洗 JSON</a>',
        '<a href="zhuiju-live.json">直播 JSON</a>',
        '<a href="report.md">探测报告 report.md</a>',
    ]
    if repo_url:
        extra_links.append(f'<a href="{e(repo_url)}">源码仓库</a>')
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>zhuiju-sources · WebHomeTV / FongMi 配置入口</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: #0b1020; color: #e6e9f2;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
    line-height: 1.65; }}
  main {{ max-width: 920px; margin: 0 auto; padding: 40px 20px 56px; }}
  h1 {{ margin: 0 0 6px; font-size: 30px; letter-spacing: .5px; }}
  .sub {{ margin: 0 0 8px; color: #9aa4c0; font-size: 15px; }}
  .meta {{ margin: 0 0 28px; color: #6f7a99; font-size: 13px; }}
  .meta a, a {{ color: #7fb4ff; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  .cards {{ display: grid; gap: 16px; }}
  .card {{ background: #131a30; border: 1px solid #232d4d; border-radius: 14px; padding: 18px 20px; }}
  .card-top {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; }}
  .card h2 {{ margin: 0; font-size: 19px; }}
  .no {{ color: #7fb4ff; margin-right: 8px; }}
  .badge {{ font-size: 12px; padding: 2px 10px; border-radius: 999px; background: #1d2a4d; color: #9ec1ff; white-space: nowrap; }}
  .desc {{ margin: 10px 0 14px; color: #b9c2da; font-size: 14px; }}
  .url-row {{ display: flex; gap: 8px; align-items: stretch; }}
  .url-row code {{ flex: 1; min-width: 0; overflow-x: auto; white-space: nowrap; background: #0b1020;
    border: 1px solid #2a3558; border-radius: 8px; padding: 9px 12px; font-size: 13px; color: #cfe0ff; }}
  .url-row button {{ background: #2f6fed; color: #fff; border: 0; border-radius: 8px; padding: 0 16px;
    font-size: 14px; cursor: pointer; white-space: nowrap; }}
  .url-row button:hover {{ background: #3f7efc; }}
  .url-row button.done {{ background: #1f8f5f; }}
  .how {{ margin-top: 30px; }}
  .how h2 {{ font-size: 18px; margin: 0 0 8px; }}
  .how ol {{ margin: 0 0 12px; padding-left: 22px; color: #b9c2da; font-size: 14px; }}
  .how code {{ background: #131a30; padding: 1px 6px; border-radius: 5px; color: #cfe0ff; }}
  .links {{ font-size: 13px; color: #6f7a99; }}
  .links a {{ margin-right: 4px; }}
  .report {{ margin-top: 34px; }}
  .report h2 {{ font-size: 18px; margin: 0 0 4px; }}
  .report h3 {{ font-size: 15px; margin: 22px 0 8px; color: #cfd6ea; }}
  .report .meta {{ margin: 0 0 6px; }}
  .table-wrap {{ overflow-x: auto; border: 1px solid #232d4d; border-radius: 10px; background: #131a30; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 7px 10px; text-align: left; vertical-align: top; border-bottom: 1px solid #1c2440; }}
  th {{ color: #9aa4c0; font-weight: 600; white-space: nowrap; background: #10162b; }}
  tr:last-child td {{ border-bottom: 0; }}
  td.num {{ text-align: right; white-space: nowrap; }}
  td.mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; color: #a9b6d6; white-space: nowrap; }}
  td.note {{ color: #9aa4c0; }}
  .kind {{ font-size: 12px; padding: 1px 8px; border-radius: 999px; white-space: nowrap; }}
  .kind.ok {{ background: #123a2a; color: #7ee2b0; }}
  .kind.bad {{ background: #3a1a1e; color: #ff9aa5; }}
  footer {{ margin-top: 28px; padding-top: 14px; border-top: 1px solid #1c2440; color: #6f7a99; font-size: 12px; }}
</style>
</head>
<body>
<main>
  <header>
    <h1>zhuiju-sources</h1>
    <p class="sub">WebHomeTV / FongMi 用的追剧配置入口 · 每天自动同步并部署</p>
    <p class="meta">生成于 {e(generated_at)} · 上游数据 updated_at={e(str(upstream_updated_at or "unknown"))} ·
      数据来源 <a href="https://github.com/laoma528/awesome-zhuiju-free">awesome-zhuiju-free</a>（CC BY 4.0）</p>
  </header>

  <section class="cards">
{chr(10).join(card_html)}
  </section>

  <section class="how">
    <h2>怎么用</h2>
    <ol>
      <li>WebHomeTV 打开「配置」→「点播配置」→ 新增配置，名字随意，地址粘贴 ① 或 ②（点上面的「复制」）。</li>
      <li>保存并加载后，<code>urls</code> 多仓会展开成一条条线路：第一条自动加载，其余在配置列表里切换。</li>
      <li>直播：设置 → 直播配置 → 填 ③ 的地址。</li>
    </ol>
    <p class="links">原始文件：{' · '.join(extra_links)} · <a href="#report">查看下方探测报告 ↓</a></p>
  </section>

{report_html}

  <footer>
    本页只做配置同步：不托管、不推荐任何影视内容；所有源均为第三方链接，时活时死，版权风险由使用者自行承担。每天北京时间 10:00 自动更新。
  </footer>
</main>
<script>
document.querySelectorAll("button[data-copy]").forEach(function (btn) {{
  btn.addEventListener("click", function () {{
    var text = document.getElementById(btn.dataset.copy).textContent;
    function done() {{
      btn.textContent = "已复制";
      btn.classList.add("done");
      setTimeout(function () {{ btn.textContent = "复制"; btn.classList.remove("done"); }}, 1500);
    }}
    if (navigator.clipboard && navigator.clipboard.writeText) {{
      navigator.clipboard.writeText(text).then(done, fallback);
    }} else {{
      fallback();
    }}
    function fallback() {{
      var ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try {{ document.execCommand("copy"); done(); }} finally {{ document.body.removeChild(ta); }}
    }}
  }});
}});
</script>
</body>
</html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=None, help="resources.json URL (default: upstream raw, with mirrors fallback)")
    ap.add_argument("--out", default="out", help="output directory (default: ./out)")
    ap.add_argument("--timeout", type=float, default=12.0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--base-url", default=None,
                    help="public base URL that serves <out>/ (used in configs and index.html)")
    ap.add_argument("--repo-url", default=None, help="source repository URL shown on index.html")
    ap.add_argument("--no-probe", action="store_true", help="skip probing; trust upstream availability report only")
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    clean_dir = out_dir / "clean"
    out_dir.mkdir(parents=True, exist_ok=True)
    clean_dir.mkdir(parents=True, exist_ok=True)
    base = (args.base_url or "https://raw.githubusercontent.com/<YOUR_GITHUB_USER>/<YOUR_REPO>/main/out").rstrip("/")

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
    vod_rows = []
    for r, pr in results:
        kinds = pr.get("api_kinds")
        ks = f"{kinds['jar']}/{kinds['js']}/{kinds['py']}/{kinds['http']}" if kinds else "-"
        risky = ",".join(pr.get("risky_fields", [])) or "-"
        vod_rows.append((r["name"], r["url"], pr["kind"], str(pr.get("sites", "-")), ks, risky, pr["note"]))
    live_rows = [(r["name"], r["url"], lr["kind"], lr["note"]) for r, lr in live_results]
    clean_rows = list(clean_report)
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
    for name, url, kind, sites, ks, risky, note in vod_rows:
        lines.append(f"| {name} | {url} | {kind} | {sites} | {ks} | {risky} | {note} |")
    lines += [
        "",
        "## subscription 探测结果",
        "",
        "| 名称 | URL | 结果 | 备注 |",
        "|---|---|---|---|",
    ]
    for name, url, kind, note in live_rows:
        lines.append(f"| {name} | {url} | {kind} | {note} |")
    if clean_rows:
        lines += [
            "",
            "## 清洗明细（clean/）",
            "",
            "| 名称 | 原始 URL | 保留站点数 | 输出文件 | 备注 |",
            "|---|---|---|---|---|",
        ]
        for disp, url, kept, fname, note in clean_rows:
            lines.append(f"| {disp} | {url} | {kept} | {fname} | {note} |")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 7. landing page
    index_html = render_index(
        base=base,
        generated_at=now_iso(),
        upstream_updated_at=data.get("updated_at"),
        vod_count=len(urls),
        clean_count=len(clean_entries),
        live_count=len(lives),
        repo_url=args.repo_url,
        vod_rows=vod_rows,
        live_rows=live_rows,
        clean_rows=clean_rows,
    )
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")
    log(f"[done] outputs in {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
