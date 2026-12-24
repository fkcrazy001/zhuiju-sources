#!/usr/bin/env python3
"""Sync sources + apps from awesome-zhuiju-free and youhunwl/TVAPP into WebHomeTV/FongMi-ready output.

Data sources:
  https://github.com/laoma528/awesome-zhuiju-free (CC BY 4.0)
  https://github.com/youhunwl/TVAPP                (Apache-2.0)
Generator:   sync_sources.py

Outputs (under --out, default ./out):
  index.html                   Landing page: what is this / download apps / configure sources
  apps.html, apps.json         App download page (open-source first, plain-language notes, deduped by name/version)
  report.html, report.md       Probe report page / raw markdown
  zhuiju-vod-multi.json        Passthrough multi-warehouse config ({"urls":[...]}) for WebHomeTV/FongMi
  zhuiju-live.json             Live playlist config ({"lives":[...]})
  zhuiju-vod-clean-multi.json  Multi-warehouse config pointing at sanitized copies in ./clean/
  clean/*.json                 Sanitized single-warehouse configs (no hosts/doh/proxy/spider, CMS sites only)

Only Python 3 stdlib is required.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import html
import json
import os
import re
import shutil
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


TVAPP_MIRRORS = [
    "https://raw.githubusercontent.com/youhunwl/TVAPP/main/README.md",
    "https://cdn.jsdelivr.net/gh/youhunwl/TVAPP@main/README.md",
    "https://gh-proxy.com/https://raw.githubusercontent.com/youhunwl/TVAPP/main/README.md",
]
TVAPP_REPO = "https://github.com/youhunwl/TVAPP"
ZHUJU_REPO = "https://github.com/laoma528/awesome-zhuiju-free"

# 同一个软件在两个仓库里名字不一样时的归并表（key 为 norm_name 之后的名字）
APP_ALIAS = {
    "fongmi蜂蜜": "fongmi影视",
    "羊壳peekpro": "peekpro",
}

# 给小白看的白话说明（key 为 norm_name(name)）。tag 是用途标签。
APP_DESC = {
    # ---- 影视盒子（空壳，需要自己填源）----
    "tvbox(白壳/黑壳)": {"desc": "最基础的空壳盒子：装好是空的，要自己填源地址。完全开源、没有广告，首页那三个源就是给它这类软件用的。白壳轻量、黑壳功能多，任选一个。", "tag": "空壳 · 要填源"},
    "webhometv": {"desc": "FongMi 的改进版，开源。可以把首页换成漂亮网页（比如首页推荐的追剧网页），手机和电视的配置还能同步。功能多，要自己填源。", "tag": "空壳 · 要填源"},
    "fongmi影视": {"desc": "圈里最有名的“蜂蜜影视”，部分开源。播放流畅，支持弹幕、直播、投屏，电视版和手机版都有。是空壳，要自己填源。本站直接下载的是仓库内的 v5.6.3 电视版；最新的 5.9.8 只在网盘，见「其他下载来源」。", "tag": "空壳 · 要填源"},
    "影视仓": {"desc": "老牌空壳盒子，用遥控器操作很顺手，支持“多仓”（一次配很多线路）。闭源；要自己填源；需要安卓 6.0 以上。", "tag": "空壳 · 要填源"},
    "影视仓v3": {"desc": "影视仓的老电视专用版，安卓 4.4 以下的老电视、老盒子装这个。要自己填源。", "tag": "老电视专用 · 要填源"},
    "新五岳影视tv": {"desc": "装完不用设置，内置海量片源，可看直播，4K 不用扫码，只有电视版。", "tag": "内置源 · 装完就能看"},
    "小苹果影视": {"desc": "内置上百条线路，不用填源，装上就能看。适合嫌配置麻烦的人。", "tag": "内置源 · 装完就能看"},
    "及时雨影视": {"desc": "和小苹果影视同一个作者，多了缓存下载功能（能播的就能下载）。", "tag": "内置源 · 装完就能看"},
    "月光宝盒box": {"desc": "内置好片源的盒子，装上不用填源就能看。片源由作者维护，可能失效或弹广告。", "tag": "内置源 · 装完就能看"},
    "月光宝盒max": {"desc": "月光宝盒的多仓版：内置多条线路，默认是宝盒的源，可在设置里更换。", "tag": "内置源 · 装完就能看"},
    "月光宝盒plus": {"desc": "月光宝盒功能最全的版本，点播 + 直播都有，内置片源。", "tag": "内置源 · 装完就能看"},
    "宝盒tv": {"desc": "基于 OK 影视做的、内置片源的影视 TV。", "tag": "内置源 · 装完就能看"},
    "宝盒tv(fm内置版)": {"desc": "基于 FongMi 壳子做的、内置片源的宝盒版本。", "tag": "内置源 · 装完就能看"},
    "欧歌影视": {"desc": "基于影视仓魔改，内置欧歌的源，装完就能看；有广告请别信。", "tag": "内置源 · 装完就能看"},
    "欧歌影视魔改": {"desc": "欧歌影视的另一个魔改版本，同样内置源，装完就能看。", "tag": "内置源 · 装完就能看"},
    "七星影仓": {"desc": "基于影视仓、内置片源的版本，进去点“配置”再点确定即可。目前可能失效。", "tag": "内置源 · 装完就能看"},
    "七星影仓v3": {"desc": "七星影仓的老电视专用版，安卓 4.4 以下可用，内置片源。", "tag": "老电视专用 · 内置源"},
    "好好看tv版": {"desc": "网飞猫同系列的干净版本，无广告，内置片源。", "tag": "内置源 · 装完就能看"},
    "饭太硬": {"desc": "内置“饭太硬”片源的版本。目前状态不太好，能不能用看运气。", "tag": "内置源"},
    "fm影视内置共存版": {"desc": "FongMi 的内置多仓版：自带线路，不用自己配源，还能和别的版本同时装（共存）。", "tag": "内置源 · 装完就能看"},
    "ok影视内置共存版": {"desc": "OK 影视的内置多仓版：自带多条线路，可与原版同时装（共存）。", "tag": "内置源 · 装完就能看"},
    # ---- 影视盒子（二开空壳）----
    "ok影视": {"desc": "FongMi 的改版，加了不少新功能，遥控器体验好。是空壳，要自己填源。文件带“电视版”的装在电视上。", "tag": "空壳 · 要填源"},
    "ok影视pro": {"desc": "OK 影视的增强版：多了在线字幕、弹幕搜索和 VLC/MPV 播放器，但要看广告激活 Pro；不想看广告就用标准版。", "tag": "空壳 · 要填源"},
    "peekpro": {"desc": "FongMi 的改版，界面颜值高，支持弹幕。要自己填源。", "tag": "空壳 · 要填源"},
    "newbox": {"desc": "基于黑壳 TVBox 改的，支持多仓、有手机版。要自己填源。", "tag": "空壳 · 要填源"},
    "mediamix(原521影视)": {"desc": "基于 FongMi 蜂蜜版改的空壳，界面简洁，有电视版和手机版。要自己填源。", "tag": "空壳 · 要填源"},
    "mediamix(521影视)": {"desc": "基于 FongMi 蜂蜜版改的空壳，界面简洁，有电视版和手机版。要自己填源。", "tag": "空壳 · 要填源"},
    "影视魔改": {"desc": "FongMi 的魔改版，手机电视都能用，还支持实时语音字幕翻译。要自己填源。", "tag": "空壳 · 要填源"},
    "xmbox": {"desc": "开源的小盒子播放器，界面简洁，电视和手机都能用。要自己填源。", "tag": "空壳 · 要填源"},
    "猫窝meow": {"desc": "开源的新一代盒子，手机/电脑/电视都能用，可导入 TVBox/FongMi 的源。比较新，适合愿意折腾的人；要自己填源。", "tag": "空壳 · 要填源"},
    "小猫影视": {"desc": "多平台播放器（安卓/Windows/Mac 等），支持 VOD / JS 扩展源，适合多设备都用的人。", "tag": "空壳 · 要填源"},
    "动漫鸭": {"desc": "名字叫动漫鸭，其实是多线路影视播放器；内置源，不用注册登录、无广告，装完就能看。", "tag": "内置源 · 装完就能看"},
    "uz影视": {"desc": "免费追剧 + 直播，支持投屏，iOS / 安卓 / 电脑都有。", "tag": "多平台"},
    "cinetry": {"desc": "多平台的本地影音播放器（安卓/Windows/Mac 等），偏本地片库，不是专门看电视的。", "tag": "播放器"},
    "影视box合集": {"desc": "很多空壳安装包的合集页，不知道选哪个的话，直接用上面的推荐就好。", "tag": "合集页"},
    # ---- 播放器 ----
    "kodi": {"desc": "开源的全能媒体播放器，适合折腾本地片库和插件的高手；只是想看电视的话不用装它。", "tag": "播放器"},
    "mxplayer播放器": {"desc": "本地视频播放器，不是用来看在线影视的；已去广告并自带解码器。", "tag": "播放器"},
    "mxplayer播放器pro版": {"desc": "MX Player 专业版（解锁了 VIP）；本地播放用免费版就够了。", "tag": "播放器"},
}


def fix_url(u: str) -> str:
    u = (u or "").strip().strip("`")
    u = re.sub(r"^(https?):/(?!/)", r"\1://", u)
    return u


def norm_url(u: str) -> str:
    """Normalized URL used for deduplication across the two upstream repos."""
    u = fix_url(u)
    try:
        p = urllib.parse.urlsplit(u)
        scheme = p.scheme.lower()
        host = (p.hostname or "").lower()
        try:
            host = host.encode("idna").decode("ascii")
        except Exception:
            host = ".".join(l if l.isascii() else "xn--" + l.encode("punycode").decode("ascii") for l in host.split("."))
        port = p.port
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None
        netloc = host + (f":{port}" if port else "")
        path = p.path.rstrip("/")
        return urllib.parse.urlunsplit((scheme, netloc, path, p.query, ""))
    except Exception:
        return u.rstrip("/").lower()


def strip_md(s: str) -> str:
    s = s or ""
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = s.replace("**", "").replace("`", "")
    return re.sub(r"\s+", " ", s).strip()


def norm_name(s: str) -> str:
    s = strip_md(s)
    s = re.sub(r"\s+", "", s).lower()
    s = s.replace("（", "(").replace("）", ")")
    s = s.rstrip("。. ")
    return APP_ALIAS.get(s, s)


def version_key(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "")))


def parse_tvapp_readme(text: str) -> dict:
    """Parse youhunwl/TVAPP README: app tables + 接口源/直播源 code blocks."""
    out = {"apps": [], "vod": [], "live": []}
    lines = text.splitlines()
    cat_map = {"TVBox 影视": "vod", "影音播放器": "player", "电视直播": "live"}
    section = ""
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        hm = re.match(r"^#{2,4}\s+(.*)$", line)
        if hm:
            section = strip_md(hm.group(1))
            i += 1
            continue
        if line.startswith("| APP名称") or line.startswith("|APP名称"):
            header = [c.strip() for c in line.strip("|").split("|")]
            idx = {h: k for k, h in enumerate(header)}
            cat = cat_map.get(section)
            i += 2  # header separator row
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if len(cells) < len(header):
                    cells += [""] * (len(header) - len(cells))

                def cell(key):
                    k = idx.get(key)
                    return cells[k] if k is not None and k < len(cells) else ""

                name = strip_md(cell("APP名称"))
                dl_cell = cell("下载地址")
                dm = re.search(r"\]\(([^)]+)\)", dl_cell)
                url = dm.group(1).strip() if dm else ""
                if url.startswith("/"):
                    url = TVAPP_REPO + "/blob/main" + url
                if cat and name:
                    out["apps"].append({
                        "name": name,
                        "version": cell("版本").strip(),
                        "url": url,
                        "status": cell("状态").strip(),
                        "open_source": cell("源码开源").strip(),
                        "remark": strip_md(cell("备注")),
                        "category": cat,
                        "source": "TVAPP",
                    })
                i += 1
            continue
        i += 1

    # fenced blocks under "接口源" / "直播源" sections
    mode = None
    in_code = False
    group = ""
    for raw in lines:
        line = raw.strip()
        if line.startswith("## "):
            title = line[3:].strip()
            mode = "vod" if title.startswith("接口源") else "live" if title.startswith("直播源") else None
            in_code = False
            group = ""
            continue
        if line.startswith("```"):
            in_code = not in_code
            continue
        if not in_code or not mode or not line:
            continue
        if "http" not in line and (line.endswith("：") or line.endswith(":")):
            group = line.rstrip("：:").strip()
            continue
        url_part, _, name_part = line.partition("#")
        url = fix_url(url_part.strip())
        if not url.startswith("http"):
            continue
        name = name_part.strip() or url
        if mode == "vod":
            out["vod"].append({"url": url, "name": name, "group": group, "multi": "多仓" in group})
        else:
            out["live"].append({"url": url, "name": name, "group": group})
    return out


def collect_apps(tvapp_apps: list, zhuiju_resources: list) -> list:
    """Merge apps from both repos: same app -> keep the newer version."""
    merged: dict[str, dict] = {}
    order: list[str] = []

    def upsert(entry: dict):
        key = norm_name(entry["name"])
        entry["key"] = key
        entry.setdefault("alt_urls", [])
        if key not in merged:
            merged[key] = entry
            order.append(key)
            return
        cur = merged[key]

        def merge_meta(dst: dict, src: dict):
            urls = (dst.get("alt_urls") or []) + [src.get("url")] + (src.get("alt_urls") or [])
            dst["alt_urls"] = sorted({u for u in urls if u and u != dst.get("url")})
            dst["sources"] = sorted(set((dst.get("sources") or [dst.get("source")]) + (src.get("sources") or [src.get("source")])))
            dst["open_source"] = dst.get("open_source") or src.get("open_source") or ""
            dst["remark"] = dst.get("remark") or src.get("remark") or ""
            dst["status"] = dst.get("status") or src.get("status") or ""

        nv, cv = version_key(entry.get("version")), version_key(cur.get("version"))
        newer = nv > cv or (nv == cv and entry.get("source") == "TVAPP" and cur.get("source") != "TVAPP") or (bool(nv) and not cv)
        if newer:
            new = dict(entry)
            merge_meta(new, cur)
            merged[key] = new
        else:
            merge_meta(cur, entry)

    for a in tvapp_apps:
        upsert({
            "name": a["name"], "version": a.get("version", ""), "url": a.get("url", ""),
            "category": a.get("category", "vod"), "source": "TVAPP", "sources": ["TVAPP"],
            "open_source": {"🟢": "green", "🟡": "partial"}.get((a.get("open_source") or "").strip(), ""),
            "status": (a.get("status") or "").strip(), "remark": a.get("remark", ""), "alt_urls": [],
        })
    for r in zhuiju_resources:
        if r.get("category") != "player":
            continue
        key = norm_name(r["name"])
        open_tag = "green" if any("开源" in t for t in (r.get("tags") or [])) else ""
        upsert({
            "name": r["name"], "version": "", "url": r["url"],
            "category": "player" if key == "kodi" else "vod",
            "source": "awesome-zhuiju-free", "sources": ["awesome-zhuiju-free"],
            "open_source": open_tag, "status": "",
            "remark": r.get("summary_short") or r.get("summary") or "", "alt_urls": [],
        })
    apps = []
    for k in order:
        a = merged[k]
        info = APP_DESC.get(k, {})
        a["desc"] = info.get("desc") or a.get("remark") or ""
        a["tag"] = info.get("tag", "")
        apps.append(a)
    return apps



# ---------------------------------------------------------------- APK mirroring

# 部署时把这些开源推荐软件的 APK 下载到 out/apk/ 并改为本站下载链接（GitHub Pages 托管）。
# 只镜像「优先推荐 · 开源软件」里能在上游仓库内自动拿到的文件；其余软件保持原链接。
# 注意 GitHub Pages 站点软上限 1GB，这里的总量控制在 400MB 左右。
MIRROR_PLAN = {
    "tvbox(白壳/黑壳)": {
        "repo": "youhunwl/TVAPP",
        "picks": [
            {"pattern": r"^TVBox/TVBox_takagen99_\d+-\d+-arm64-generic-java\.apk$", "label": "黑壳 · 电视 64位"},
            {"pattern": r"^TVBox/TVBox_takagen99_\d+-\d+-armeabi-generic-java\.apk$", "label": "黑壳 · 电视 32位（老电视）"},
            {"pattern": r"^TVBox/TVBox_q215613905_\d+-\d+-java\.apk$", "label": "白壳 · 通用（32/64位）"},
            {"pattern": r"^TVBox/TVBox_q215613905_\d+-\d+-java32\.apk$", "label": "白壳 · 32位"},
        ],
    },
    "xmbox": {
        "repo": "youhunwl/TVAPP",
        "picks": [
            {"pattern": r"^影视/XMBOX/leanback-arm64_v8a\.apk$", "label": "电视版 64位"},
            {"pattern": r"^影视/XMBOX/leanback-arm64_v7a\.apk$", "label": "电视版 32位（老电视）"},
        ],
    },
    "fongmi影视": {
        "repo": "youhunwl/TVAPP",
        "picks": [
            {"pattern": r"^影视/FongMi影视/(?P<ver>\d+(?:\.\d+)+)/FM影视TV端-64位.*\.apk$", "label": "电视版 64位（v{ver}）"},
            {"pattern": r"^影视/FongMi影视/(?P<ver>\d+(?:\.\d+)+)/FM影视TV端-32位.*\.apk$", "label": "电视版 32位（老电视，v{ver}）"},
        ],
    },
    "猫窝meow": {
        "release": "upchr/meow",
        "asset_pattern": r"^MeowTV_02_tv_\d+(?:\.\d+)+\.apk$",
        "label": "电视版 {tag}",
    },
}


def fmt_size(n: int) -> str:
    n = int(n or 0)
    return f"{n / 1048576:.0f} MB" if n >= 1048576 else f"{max(n, 0) / 1024:.0f} KB"


def gh_headers() -> dict:
    h = {"User-Agent": "zhuiju-sources-sync", "Accept": "application/vnd.github+json"}
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        h["Authorization"] = "Bearer " + tok
    return h


def gh_json(url: str, timeout: float = 40):
    req = urllib.request.Request(url, headers=gh_headers())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def mirror_tree(repo: str, override: dict | None) -> list:
    """List blobs (path, size) of a repo's main branch via GitHub API (or a local override for testing)."""
    if override and repo in override:
        return override[repo]
    data = gh_json(f"https://api.github.com/repos/{repo}/git/trees/main?recursive=1")
    return [{"path": e["path"], "size": int(e.get("size") or 0)} for e in data.get("tree", []) if e.get("type") == "blob"]


def download_file(url: str, dest: Path, timeout: float = 240) -> int:
    req = urllib.request.Request(ascii_host(url), headers={"User-Agent": UA})
    tmp = str(dest) + ".part"
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1024 * 256)
    os.replace(tmp, dest)
    return dest.stat().st_size


def mirror_apps(apps: list, out_dir: Path, base: str, budget_bytes: int, tree_override: dict | None = None) -> int:
    """Download APKs listed in MIRROR_PLAN into out/apk/ and point those apps at the local copy."""
    apk_dir = out_dir / "apk"
    apk_dir.mkdir(parents=True, exist_ok=True)
    base = base.rstrip("/")
    used = 0
    trees: dict[str, list] = {}
    rel_cache: dict[str, dict] = {}
    for app in apps:
        plan = MIRROR_PLAN.get(app.get("key"))
        if not plan:
            continue
        downloads = []
        try:
            if "release" in plan:
                repo = plan["release"]
                if repo not in rel_cache:
                    rel_cache[repo] = gh_json(f"https://api.github.com/repos/{repo}/releases/latest")
                rel = rel_cache[repo]
                tag = re.sub(r"^(?:release[-_]|v)", "", strip_md(rel.get("tag_name") or ""))
                for asset in rel.get("assets") or []:
                    if not re.search(plan["asset_pattern"], asset.get("name") or ""):
                        continue
                    size = int(asset.get("size") or 0)
                    if size and used + size > budget_bytes:
                        log(f"[mirror] budget exceeded, skip {app['name']} {asset.get('name')}")
                        continue
                    fname = re.sub(r'[\\/:*?"<>|]', "-", asset["name"])
                    n = download_file(asset["browser_download_url"], apk_dir / fname)
                    used += n
                    downloads.append({"label": plan["label"].format(tag=tag), "url": f"{base}/apk/{urllib.parse.quote(fname)}",
                                      "size": n, "file": fname})
                    break
            else:
                repo = plan["repo"]
                if repo not in trees:
                    trees[repo] = mirror_tree(repo, tree_override)
                for pick in plan["picks"]:
                    rx = re.compile(pick["pattern"])
                    matches = []
                    for e in trees[repo]:
                        m = rx.match(e["path"])
                        if m:
                            matches.append((version_key(m.groupdict().get("ver", "")), e, m.groupdict()))
                    if not matches:
                        continue
                    matches.sort(key=lambda x: x[0], reverse=True)
                    _, entry, gd = matches[0]
                    path, size = entry["path"], int(entry.get("size") or 0)
                    if size and used + size > budget_bytes:
                        log(f"[mirror] budget exceeded, skip {app['name']} {path}")
                        continue
                    fname = re.sub(r'[\\/:*?"<>|]', "-", os.path.basename(path))
                    url = f"https://raw.githubusercontent.com/{repo}/main/" + urllib.parse.quote(path)
                    n = download_file(url, apk_dir / fname)
                    used += n
                    downloads.append({"label": pick["label"].format(**gd), "url": f"{base}/apk/{urllib.parse.quote(fname)}",
                                      "size": n, "file": fname})
        except Exception as ex:
            log(f"[mirror] {app['name']} failed: {type(ex).__name__}: {str(ex)[:80]}")
        if downloads:
            app["downloads"] = downloads
            app["mirrored"] = True
            if app.get("url") and app["url"] not in [d["url"] for d in downloads]:
                alts = list(app.get("alt_urls") or [])
                if app["url"] not in alts:
                    alts.insert(0, app["url"])
                app["alt_urls"] = alts
                app["url"] = downloads[0]["url"]
            log("[mirror] {}: {}".format(app["name"], ", ".join(f"{d['file']} ({fmt_size(d['size'])})" for d in downloads)))
    log(f"[mirror] total {used / 1048576:.0f} MB in {apk_dir}")
    return used


BASE_CSS = """
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #0b1020; color: #e6e9f2;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
    line-height: 1.65; }
  main { max-width: 920px; margin: 0 auto; padding: 40px 20px 56px; }
  h1 { margin: 0 0 6px; font-size: 30px; letter-spacing: .5px; }
  .sub { margin: 0 0 8px; color: #b9c2da; font-size: 16px; }
  .meta { margin: 0 0 24px; color: #6f7a99; font-size: 13px; }
  .meta a, a { color: #7fb4ff; text-decoration: none; }
  a:hover { text-decoration: underline; }
  .block { margin-top: 30px; }
  .block h2 { font-size: 20px; margin: 0 0 8px; display: flex; align-items: center; gap: 10px; }
  .step { display: inline-flex; width: 26px; height: 26px; border-radius: 50%; background: #2f6fed; color: #fff;
    align-items: center; justify-content: center; font-size: 14px; flex: none; }
  .lead { margin: 0 0 12px; color: #b9c2da; font-size: 15px; }
  .steps { margin: 0; padding-left: 22px; color: #b9c2da; font-size: 14px; }
  .steps li { margin: 4px 0; }
  .steps b { color: #e6e9f2; }
  .big-btn { display: inline-block; background: #2f6fed; color: #fff; font-size: 16px; font-weight: 600;
    padding: 12px 26px; border-radius: 10px; margin-top: 4px; }
  .big-btn:hover { background: #3f7efc; text-decoration: none; }
  .cards { display: grid; gap: 16px; }
  .card { background: #131a30; border: 1px solid #232d4d; border-radius: 14px; padding: 18px 20px; }
  .card.rec { border-color: #2f6fed; box-shadow: 0 0 0 1px rgba(47, 111, 237, .35) inset; }
  .card-top { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  .card h2 { margin: 0; font-size: 19px; }
  .no { color: #7fb4ff; margin-right: 8px; }
  .badge { font-size: 12px; padding: 2px 10px; border-radius: 999px; background: #1d2a4d; color: #9ec1ff; white-space: nowrap; }
  .card.rec .badge { background: #1f4fbf; color: #fff; }
  .desc { margin: 10px 0 14px; color: #b9c2da; font-size: 14px; }
  .url-row { display: flex; gap: 8px; align-items: stretch; }
  .url-row code { flex: 1; min-width: 0; overflow-x: auto; white-space: nowrap; background: #0b1020;
    border: 1px solid #2a3558; border-radius: 8px; padding: 9px 12px; font-size: 13px; color: #cfe0ff; }
  .url-row button { background: #2f6fed; color: #fff; border: 0; border-radius: 8px; padding: 0 16px;
    font-size: 14px; cursor: pointer; white-space: nowrap; }
  .url-row button:hover { background: #3f7efc; }
  .url-row button.done { background: #1f8f5f; }
  .dl-sm { display: inline-block; font-size: 13px; color: #9ec1ff; border: 1px solid #2a3558; border-radius: 8px;
    padding: 6px 12px; white-space: nowrap; }
  .dl-sm:hover { background: #1b2545; text-decoration: none; }
  .how { margin-top: 30px; }
  .how h2 { font-size: 18px; margin: 0 0 8px; }
  .how ol { margin: 0 0 12px; padding-left: 22px; color: #b9c2da; font-size: 14px; }
  .how code { background: #131a30; padding: 1px 6px; border-radius: 5px; color: #cfe0ff; }
  .links { font-size: 13px; color: #6f7a99; }
  .links a { margin-right: 4px; }
  .back { display: inline-block; margin-bottom: 16px; font-size: 14px; }
  .star-btn { display: inline-flex; align-items: center; gap: 6px; background: #1d2a4d; border: 1px solid #2a3a66;
    color: #ffd479; padding: 6px 14px; border-radius: 999px; font-size: 14px; }
  .star-btn:hover { background: #26365f; text-decoration: none; }
  .report { margin-top: 34px; }
  .report h2 { font-size: 18px; margin: 0 0 4px; }
  .report h3 { font-size: 15px; margin: 22px 0 8px; color: #cfd6ea; }
  .report .meta { margin: 0 0 6px; }
  .table-wrap { overflow-x: auto; border: 1px solid #232d4d; border-radius: 10px; background: #131a30; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 7px 10px; text-align: left; vertical-align: top; border-bottom: 1px solid #1c2440; }
  th { color: #9aa4c0; font-weight: 600; white-space: nowrap; background: #10162b; }
  tr:last-child td { border-bottom: 0; }
  td.num { text-align: right; white-space: nowrap; }
  td.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; color: #a9b6d6; white-space: nowrap; }
  td.note { color: #9aa4c0; }
  .kind { font-size: 12px; padding: 1px 8px; border-radius: 999px; white-space: nowrap; }
  .kind.ok { background: #123a2a; color: #7ee2b0; }
  .kind.bad { background: #3a1a1e; color: #ff9aa5; }
  footer { margin-top: 28px; padding-top: 14px; border-top: 1px solid #1c2440; color: #6f7a99; font-size: 12px; }
"""

APPS_CSS = """
  .guide { background: #131a30; border: 1px solid #232d4d; border-radius: 14px; padding: 16px 20px; margin-bottom: 8px; }
  .guide h2 { margin: 0 0 8px; font-size: 17px; }
  .guide ul { margin: 0; padding-left: 20px; color: #b9c2da; font-size: 14px; }
  .guide li { margin: 5px 0; }
  .guide b { color: #e6e9f2; }
  .app { background: #131a30; border: 1px solid #232d4d; border-radius: 14px; padding: 16px 20px; }
  .app h3 { margin: 0; font-size: 18px; }
  .app-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
  .ver { color: #9aa4c0; font-size: 13px; font-family: ui-monospace, Menlo, Consolas, monospace; white-space: nowrap; }
  .tags { margin: 8px 0 0; display: flex; flex-wrap: wrap; gap: 6px; }
  .tag { font-size: 12px; padding: 1px 9px; border-radius: 999px; background: #1d2a4d; color: #9ec1ff; white-space: nowrap; }
  .tag.good { background: #123a2a; color: #7ee2b0; }
  .tag.partial { background: #3a3215; color: #ffd479; }
  .tag.warn { background: #3a1a1e; color: #ff9aa5; }
  .app .desc { margin: 10px 0 14px; }
  .app-foot { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
  .dl { display: inline-block; background: #2f6fed; color: #fff; font-size: 14px; padding: 8px 20px; border-radius: 8px; }
  .dl:hover { background: #3f7efc; text-decoration: none; }
  .alt { font-size: 12px; color: #6f7a99; }
  .list { display: grid; gap: 14px; }
  details { margin-top: 22px; background: #131a30; border: 1px solid #232d4d; border-radius: 12px; padding: 12px 16px; }
  details summary { cursor: pointer; font-size: 16px; font-weight: 600; }
  details .table-wrap { margin-top: 10px; }
  .back { display: inline-block; margin-bottom: 16px; font-size: 14px; }
"""

COPY_JS = """
document.querySelectorAll("button[data-copy]").forEach(function (btn) {
  btn.addEventListener("click", function () {
    var text = document.getElementById(btn.dataset.copy).textContent;
    function done() {
      btn.textContent = "已复制";
      btn.classList.add("done");
      setTimeout(function () { btn.textContent = "复制"; btn.classList.remove("done"); }, 1500);
    }
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); done(); } finally { document.body.removeChild(ta); }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, fallback);
    } else {
      fallback();
    }
  });
});
"""


def _kind_badge(kind: str) -> str:
    cls = "ok" if kind in ("single", "multi", "live") else "bad"
    return f'<span class="kind {cls}">{html.escape(str(kind))}</span>'


def _table(headers: list, rows: list) -> str:
    th = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    return '<div class="table-wrap"><table><thead><tr>' + th + "</tr></thead><tbody>\n" + "\n".join(rows) + "\n</tbody></table></div>"


def render_index(base: str, generated_at: str, upstream_updated_at, vod_count: int,
                 clean_count: int, live_count: int, repo_url: str | None,
                 app_count: int = 0) -> str:
    """Landing page: 1) what is this  2) download apps  3) configure sources (report lives on report.html)."""
    e = html.escape
    b = base.rstrip("/")

    carousel = []
    for c in [
        {"no": "①", "id": "u-vod", "title": "透传多仓", "badge": "线路最多", "rec": False,
         "desc": f"直接把网上整理的 {vod_count} 条线路地址打包在一起，线路最多。但配置里带着第三方插件（spider jar）和网络设置（hosts/doh/proxy），加载时软件会先弹窗让你确认，适合懂一点、想要更多源的人。",
         "url": f"{b}/zhuiju-vod-multi.json"},
        {"no": "②", "id": "u-clean", "title": "清洗多仓", "badge": "推荐 · 最安全", "rec": True,
         "desc": f"我们把插件和网络设置全部去掉，只保留普通的片源站，共 {clean_count} 条线路，用起来更放心。不确定选哪个就用它；线路比 ① 少一些。",
         "url": f"{b}/zhuiju-vod-clean-multi.json"},
        {"no": "③", "id": "u-live", "title": "直播源", "badge": "看电视直播", "rec": False,
         "desc": f"专门用来看电视频道（央视、卫视等）的源，共 {live_count} 条。它不能用来看电影，要填在软件的「直播配置」里。",
         "url": f"{b}/zhuiju-live.json"},
    ]:
        carousel.append(
            f'      <article class="card{" rec" if c["rec"] else ""}">\n'
            f'        <div class="card-top"><h2><span class="no">{c["no"]}</span>{e(c["title"])}</h2><span class="badge">{e(c["badge"])}</span></div>\n'
            f'        <p class="desc">{e(c["desc"])}</p>\n'
            f'        <div class="url-row"><code id="{c["id"]}">{e(c["url"])}</code><button type="button" data-copy="{c["id"]}">复制</button></div>\n'
            f'      </article>')

    extra_links = [
        '<a href="apps.html">软件下载页</a>',
        '<a href="zhuiju-vod-multi.json">透传 JSON</a>',
        '<a href="zhuiju-vod-clean-multi.json">清洗 JSON</a>',
        '<a href="zhuiju-live.json">直播 JSON</a>',
        '<a href="report.md">report.md</a>',
    ]
    if repo_url:
        extra_links.append(f'<a href="{e(repo_url)}">源码仓库</a>')
    star_html = (f'<p style="margin:0 0 22px"><a class="star-btn" href="{e(repo_url)}" target="_blank" rel="noopener">⭐ 点个 Star 支持一下</a></p>'
                 if repo_url else "")

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>zhuiju-sources · 电视看片配置入口</title>
<style>{BASE_CSS}</style>
</head>
<body>
<main>
  <header>
    <h1>zhuiju-sources</h1>
    <p class="sub">在电视上装个软件，填一个视频源地址，就能免费看很多高清电影、电视剧和直播</p>
    <p class="meta">生成于 {e(generated_at)} · 数据来源 <a href="{ZHUJU_REPO}">awesome-zhuiju-free</a>（CC BY 4.0）、
      <a href="{TVAPP_REPO}">TVAPP</a>（Apache-2.0）· 上游 updated_at={e(str(upstream_updated_at or "unknown"))}</p>
    {star_html}
  </header>

  <section class="block" id="what">
    <h2><span class="step">1</span>这是干什么的？</h2>
    <p class="lead">很简单：把下面的软件装到电视上，再把一个「视频源」地址填进软件里，就能看很多高清电影、电视剧和电视直播。三步搞定：</p>
    <ol class="steps">
      <li><b>下载软件</b>：点下面第 2 步，挑一个软件下载并装到电视上。</li>
      <li><b>打开软件</b>：找到「配置地址」或「点播配置」。</li>
      <li><b>粘贴源地址</b>：点第 3 步任意一个源的「复制」，粘贴进去保存即可。</li>
    </ol>
  </section>

  <section class="block" id="apps">
    <h2><span class="step">2</span>下载软件</h2>
    <p class="lead">共整理了 {app_count} 款软件：开源的、装完就能看的、老电视专用的都有，每款都写了小白说明，点进去挑一个。</p>
    <a class="big-btn" href="apps.html">打开软件下载页 →</a>
  </section>

  <section class="block" id="sources">
    <h2><span class="step">3</span>配置视频源</h2>
    <p class="lead">软件本身只是个“空壳播放器”，填了源地址才有片可看。下面三个源的区别看说明，任选一个点「复制」：</p>
    <div class="cards">
{chr(10).join(carousel)}
    </div>
    <p class="links" style="margin-top:14px">怎么用：软件里打开「配置」→「点播配置」→ 新增配置，粘贴 ① 或 ②；导入后会展开成多条线路，第一条自动加载，其余在配置列表里切换。直播填在「直播配置」里。<br>
    原始文件：{' · '.join(extra_links)} · <a href="report.html">查看探测报告 →</a></p>
  </section>

  <footer>
    本页只做配置同步和软件链接整理：不托管、不推荐任何影视内容；所有源均为第三方链接，时活时死，版权风险由使用者自行承担。下载软件请只走本页给出的原仓库链接，任何要你付费的都是骗子。每天北京时间 10:00 自动更新。
  </footer>
</main>
<script>{COPY_JS}</script>
</body>
</html>
"""


def render_report(generated_at: str, upstream_updated_at, vod_count: int, clean_count: int,
                  live_count: int, app_count: int, vod_rows: list, live_rows: list,
                  clean_rows: list, repo_url: str | None = None) -> str:
    """Standalone probe-report page."""
    e = html.escape
    star_html = (f'<p style="margin:12px 0 0"><a class="star-btn" href="{e(repo_url)}" target="_blank" rel="noopener">⭐ 点个 Star 支持一下</a></p>'
                 if repo_url else "")

    vod_html_rows = []
    for name, url, kind, sites, ks, risky, note, src in (vod_rows or []):
        vod_html_rows.append(
            f'<tr><td title="{e(url)}">{e(str(name))}</td><td>{e(str(src))}</td><td>{_kind_badge(kind)}</td>'
            f'<td class="num">{e(str(sites))}</td><td class="mono">{e(ks)}</td>'
            f'<td class="mono">{e(risky)}</td><td class="note">{e(note)}</td></tr>')
    live_html_rows = []
    for name, url, kind, note, src in (live_rows or []):
        live_html_rows.append(
            f'<tr><td title="{e(url)}">{e(str(name))}</td><td>{e(str(src))}</td><td>{_kind_badge(kind)}</td>'
            f'<td class="note">{e(note)}</td></tr>')
    clean_html_rows = []
    for disp, url, kept, fname, note in (clean_rows or []):
        out = f'<a href="clean/{e(fname)}">{e(fname)}</a>' if fname not in ("-", "") else "-"
        clean_html_rows.append(
            f'<tr><td title="{e(url)}">{e(str(disp))}</td><td class="num">{e(str(kept))}</td>'
            f'<td class="mono">{out}</td><td class="note">{e(str(note))}</td></tr>')

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>探测报告 · zhuiju-sources</title>
<style>{BASE_CSS}</style>
</head>
<body>
<main>
  <a class="back" href="./">← 返回首页</a>
  <header>
    <h1>探测报告</h1>
    <p class="meta">生成于 {e(generated_at)} · 上游数据 updated_at={e(str(upstream_updated_at or "unknown"))} ·
      可用线路（透传）{vod_count} 条 · 清洗后线路 {clean_count} 条 · 直播源 {live_count} 条 · 软件 {app_count} 款</p>
    <p class="meta">来源：<a href="{ZHUJU_REPO}">awesome-zhuiju-free</a>（CC BY 4.0）、<a href="{TVAPP_REPO}">TVAPP</a>（Apache-2.0）·
      原始文本：<a href="report.md">report.md</a></p>
    {star_html}
  </header>

  <section class="report" id="report">
    <h3>点播配置探测（tvbox_config + TVAPP 接口源，已去重）</h3>
    {_table(["名称", "来源", "结果", "站点数", "jar/js/py/http", "风险字段", "备注"], vod_html_rows)}
    <h3>直播源探测（subscription + TVAPP 直播源，已去重）</h3>
    {_table(["名称", "来源", "结果", "备注"], live_html_rows)}
    <h3>清洗明细（clean/）</h3>
    {_table(["名称", "保留站点数", "输出文件", "备注"], clean_html_rows)}
  </section>

  <footer>
    探测来自 GitHub Actions runner（海外网络），你在国内电视上的实际连通性可能不同，以电视实测为准。每天北京时间 10:00 自动更新。
  </footer>
</main>
</body>
</html>
"""


def render_apps(base: str, generated_at: str, apps: list, extra_apps: list,
                repo_url: str | None, app_count: int) -> str:
    e = html.escape

    def card(a: dict) -> str:
        badges = []
        if a.get("open_source") == "green":
            badges.append('<span class="tag good">开源</span>')
        elif a.get("open_source") == "partial":
            badges.append('<span class="tag partial">部分开源</span>')
        if a.get("tag"):
            badges.append(f'<span class="tag">{e(a["tag"])}</span>')
        if a.get("status") == "🔴":
            badges.append('<span class="tag warn">可能已失效</span>')
        ver = f'<span class="ver">{e(a["version"])}</span>' if a.get("version") else ""
        alt = ""
        if a.get("alt_urls"):
            alt = '<span class="alt">其他下载来源：' + " · ".join(
                f'<a href="{e(u)}">链接 {i + 1}</a>' for i, u in enumerate(a["alt_urls"][:3])) + "</span>"
        dls = a.get("downloads") or []
        if dls:
            badges.insert(0, '<span class="tag good">本站下载</span>')
            primary = dls[0]
            dl = (f'<a class="dl" href="{e(primary["url"])}" download="{e(primary.get("file") or "")}">'
                  f'下载 {e(primary["label"])}（{fmt_size(primary.get("size", 0))}）→</a>')
            for d in dls[1:]:
                dl += (f'<a class="dl-sm" href="{e(d["url"])}" download="{e(d.get("file") or "")}">'
                       f'{e(d["label"])} · {fmt_size(d.get("size", 0))}</a>')
        else:
            dl = (f'<a class="dl" href="{e(a["url"])}" target="_blank" rel="noopener">去原仓库下载 →</a>'
                  if a.get("url") else '<span class="alt">暂无下载链接</span>')
        return (
            '      <article class="app">\n'
            f'        <div class="app-head"><h3>{e(a["name"])}</h3>{ver}</div>\n'
            f'        <div class="tags">{"".join(badges)}</div>\n'
            f'        <p class="desc">{e(a.get("desc") or a.get("remark") or "")}</p>\n'
            f'        <div class="app-foot">{dl}{alt}</div>\n'
            '      </article>')

    vod = [a for a in apps if a.get("category") == "vod"]
    open_vod = sorted([a for a in vod if a.get("open_source") in ("green", "partial")],
                      key=lambda a: 0 if a.get("open_source") == "green" else 1)
    other_vod = [a for a in vod if a.get("open_source") not in ("green", "partial")]
    players = [a for a in apps if a.get("category") == "player"]
    lives = [a for a in apps if a.get("category") == "live"]

    live_rows = []
    for a in lives:
        dl = f'<a href="{e(a["url"])}" target="_blank" rel="noopener">下载 / 查看 →</a>' if a.get("url") else "-"
        live_rows.append(
            f'<tr><td>{e(a["name"])}</td><td class="mono">{e(a.get("version") or "-")}</td>'
            f'<td class="note">{e(a.get("desc") or a.get("remark") or "")}</td><td>{dl}</td></tr>')
    live_table = _table(["名称", "版本", "说明", "下载"], live_rows) if live_rows else ""

    extra_rows = []
    for x in extra_apps:
        extra_rows.append(
            f'<tr><td>{e(x["name"])}</td><td class="note">{e(x.get("summary") or "")}</td>'
            f'<td><a href="{e(x["url"])}" target="_blank" rel="noopener">查看 →</a></td></tr>')
    extra_table = _table(["名称", "说明", "链接"], extra_rows) if extra_rows else ""
    star_html = (f'<p style="margin:12px 0 0"><a class="star-btn" href="{e(repo_url)}" target="_blank" rel="noopener">⭐ 点个 Star 支持一下</a></p>'
                 if repo_url else "")

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>下载软件 · zhuiju-sources</title>
<style>{BASE_CSS}{APPS_CSS}</style>
</head>
<body>
<main>
  <a class="back" href="./">← 返回首页</a>
  <header>
    <h1>下载软件</h1>
    <p class="sub">挑一个装到电视上，再回首页复制一个「视频源」地址填进去就能看片</p>
    <p class="meta">共 {app_count} 款 · 整理自 <a href="{TVAPP_REPO}">youhunwl/TVAPP</a> 与 <a href="{ZHUJU_REPO}">awesome-zhuiju-free</a> ·
      同名软件已对比版本并保留较新的那个 · 生成于 {e(generated_at)}</p>
    {star_html}
  </header>

  <section class="guide">
    <h2>30 秒看懂怎么选</h2>
    <ul>
      <li><b>下载说明</b>：带「<span class="tag good">本站下载</span>」标记的是本站托管的 APK，点按钮直接下载、不跳转；其他软件点「去原仓库下载」会打开 GitHub 或网盘（国内可能打不开）。</li>
      <li><b>想干净、安全</b>：选下面「优先推荐 · 开源软件」里的（TVBox、WebHomeTV、FongMi影视）。它们是空壳，装好后回首页复制 <b>①或②的源地址</b>（新手建议先试 ② 清洗源）填进「配置地址」就行。</li>
      <li><b>想装上就能看、不想填源</b>：选标着「内置源 · 装完就能看」的（小苹果影视、月光宝盒、欧歌影视…）。片源由软件作者维护，可能失效，也可能弹广告。</li>
      <li><b>老电视 / 老盒子（安卓 4.4 以下）</b>：找标着「老电视专用」的版本。</li>
      <li><b>手机 / 平板</b>：找文件名里带「手机版 / mobile」的；电视和盒子选「电视版 / TV / leanback」。</li>
    </ul>
  </section>

  <section class="block">
    <h2>⭐ 优先推荐 · 开源软件</h2>
    <p class="lead">免费、代码公开、没有广告，最放心；需要自己填一次源地址（见首页第 3 步）。</p>
    <div class="list">
{chr(10).join(card(a) for a in open_vod)}
    </div>
  </section>

  <section class="block">
    <h2>其他影视盒子</h2>
    <p class="lead">大多数是「内置源」，装完就能看；也有几款是 FongMi/OK 系的二开空壳，看标签区分。</p>
    <div class="list">
{chr(10).join(card(a) for a in other_vod)}
    </div>
  </section>

  <section class="block">
    <h2>播放器（可选）</h2>
    <p class="lead">不是看电视必须的，喜欢本地播放的可以装。</p>
    <div class="list">
{chr(10).join(card(a) for a in players)}
    </div>
  </section>

  <details>
    <summary>电视直播软件（可选，主要看央视/卫视等直播频道）</summary>
    <p class="lead" style="margin-top:8px">这些是专门的直播软件，多数内置直播源；也可以直接在影视盒子里把首页 ③ 直播源填到「直播配置」。</p>
    {live_table}
  </details>

  <details>
    <summary>其他影视 APP（动漫 / 番剧等，来自追剧指南，非 TVBox 生态）</summary>
    {extra_table}
  </details>

  <footer>
    本页只整理软件下载链接，不托管任何 APK、不推荐影视内容。请只从上面的原仓库链接下载；任何软件里让你付费、加群、输密码的都不要信。版权风险由使用者自行承担。
  </footer>
</main>
</body>
</html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=None, help="awesome-zhuiju-free resources.json URL")
    ap.add_argument("--tvapp-src", default=None, help="youhunwl/TVAPP README.md URL")
    ap.add_argument("--out", default="out", help="output directory (default: ./out)")
    ap.add_argument("--timeout", type=float, default=12.0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--base-url", default=None,
                    help="public base URL that serves <out>/ (used in configs and index.html)")
    ap.add_argument("--repo-url", default=None, help="source repository URL shown on index.html")
    ap.add_argument("--no-probe", action="store_true", help="skip probing; trust upstream availability report only")
    ap.add_argument("--mirror-apk", action="store_true",
                    help="download the open-source recommended APKs into <out>/apk and serve them from this site (Pages)")
    ap.add_argument("--mirror-max-mb", type=float, default=900.0, help="size budget for mirrored APKs (default 900 MB)")
    ap.add_argument("--mirror-tree", default=None, help="JSON file mapping repo -> [{path,size}] to bypass GitHub API (testing)")
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    clean_dir = out_dir / "clean"
    out_dir.mkdir(parents=True, exist_ok=True)
    clean_dir.mkdir(parents=True, exist_ok=True)
    base = (args.base_url or "https://raw.githubusercontent.com/<YOUR_GITHUB_USER>/<YOUR_REPO>/main/out").rstrip("/")

    # 1. load resources.json (awesome-zhuiju-free)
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

    # 1b. load TVAPP README
    tvapp = {"apps": [], "vod": [], "live": []}
    for u in ([args.tvapp_src] if args.tvapp_src else TVAPP_MIRRORS):
        try:
            _, body, _ = fetch(u, 20)
            tvapp = parse_tvapp_readme(decode_text(body))
            log(f"[src] loaded TVAPP README from {u}: apps={len(tvapp['apps'])} vod={len(tvapp['vod'])} live={len(tvapp['live'])}")
            break
        except Exception as e:
            log(f"[src] failed TVAPP {u}: {e}")

    attribution = {
        "_meta": {
            "sources": [ZHUJU_REPO + " (CC BY 4.0)", TVAPP_REPO + " (Apache-2.0)"],
            "zhuiju_updated_at": data.get("updated_at"),
            "generated_at": now_iso(),
            "generator": "sync_sources.py",
        }
    }

    tv_items = [r for r in resources if r.get("category") == "tvbox_config"]
    live_items = [r for r in resources if r.get("category") == "subscription"]

    # 2. probe everything
    log(f"[probe] zhuiju tvbox_config={len(tv_items)} subscription={len(live_items)}")
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        results = list(ex.map(lambda r: (r, probe_config(r["url"], args.timeout)), tv_items))
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        live_results = list(ex.map(lambda r: (r, probe_live(r["url"], args.timeout)), live_items))
    log(f"[probe] TVAPP vod={len(tvapp['vod'])} live={len(tvapp['live'])}")
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        tv_vod_results = list(ex.map(lambda en: (en, probe_config(en["url"], args.timeout)), tvapp["vod"]))
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        tv_live_results = list(ex.map(lambda en: (en, probe_live(en["url"], args.timeout)), tvapp["live"]))

    # 3. merge VOD sources (dedupe by normalized URL; TVAPP entries are kept even if unreachable here)
    tvapp_vod_keys = {norm_url(en["url"]) for en in tvapp["vod"]}
    seen_vod = {}
    merged_vod = []

    def add_vod(name, url, pr, source, slug_hint, force=False):
        key = norm_url(url)
        if key in seen_vod:
            return
        valid = pr["kind"] in ("single", "multi")
        if not (valid or force):
            return
        seen_vod[key] = True
        kinds = pr.get("api_kinds")
        ks = f"{kinds['jar']}/{kinds['js']}/{kinds['py']}/{kinds['http']}" if kinds else "-"
        risky = ",".join(pr.get("risky_fields", [])) or "-"
        note = pr["note"] if valid else f"{pr['note']}（本机探测失败，仍保留，国内网络或可访问）"
        src = source
        if source == "追剧指南" and key in tvapp_vod_keys:
            src = "两者"
        merged_vod.append({
            "name": name, "url": fix_url(url), "kind": pr["kind"], "sites": pr.get("sites", "-"),
            "ks": ks, "risky": risky, "note": note, "source": src,
            "slug": slug_hint, "lines": pr.get("lines", []),
        })

    for r, pr in results:
        add_vod(r["name"], r["url"], pr, "追剧指南", r.get("id") or slug(r["name"]))
    for i, (en, pr) in enumerate(tv_vod_results):
        add_vod(en["name"], en["url"], pr, "TVAPP", f"tvapp-{i}", force=True)

    urls = [{"name": m["name"], "url": m["url"]} for m in merged_vod]
    passthrough = dict(attribution)
    passthrough["urls"] = urls
    (out_dir / "zhuiju-vod-multi.json").write_text(json.dumps(passthrough, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. merge live sources
    seen_live = set()
    lives = []
    live_rows = []
    for r, lr in live_results:
        if lr["kind"] == "live":
            k = norm_url(r["url"])
            if k not in seen_live:
                seen_live.add(k)
                lives.append({"name": r["name"], "type": 0, "url": r["url"], "ua": "", "epg": "", "playerType": 1})
                live_rows.append((r["name"], r["url"], lr["kind"], lr["note"], "两者" if k in {norm_url(x["url"]) for x in tvapp["live"]} else "追剧指南"))
    for en, lr in tv_live_results:
        k = norm_url(en["url"])
        if k in seen_live:
            continue
        seen_live.add(k)
        nm = en["name"] or en["url"]
        if "ipv6" in en["group"].lower() or "IPv6" in en["group"]:
            nm += "（IPv6）"
        lives.append({"name": nm, "type": 0, "url": en["url"], "ua": "", "epg": "", "playerType": 1})
        note = lr["note"] if lr["kind"] == "live" else f"{lr['note']}（本机探测失败，仍保留）"
        live_rows.append((nm, en["url"], lr["kind"], note, "TVAPP"))
    live_cfg = dict(attribution)
    live_cfg["lives"] = lives
    (out_dir / "zhuiju-live.json").write_text(json.dumps(live_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5. clean mode: fetch, sanitize, write local copies + multi-warehouse pointing at them
    clean_entries = []
    clean_report = []
    if not args.no_probe:
        clean_jobs = []  # (display name, url, file slug)
        for m in merged_vod:
            if m["kind"] == "single":
                clean_jobs.append((m["name"], m["url"], m["slug"]))
            elif m["kind"] == "multi":
                for i, line in enumerate(m["lines"]):
                    clean_jobs.append((f"{m['name']}/{line.get('name') or line.get('url')}", line["url"], f"{m['slug']}-{i}-{slug(line.get('name') or 'line')}"))
        log(f"[clean] fetching {len(clean_jobs)} configs")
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

    # 6. apps
    apps = collect_apps(tvapp["apps"], resources)
    if args.mirror_apk:
        override = None
        if args.mirror_tree:
            try:
                override = json.loads(Path(args.mirror_tree).read_text(encoding="utf-8"))
            except Exception as ex:
                log(f"[mirror] bad --mirror-tree: {ex}")
        try:
            mirror_apps(apps, out_dir, base, int(args.mirror_max_mb * 1024 * 1024), override)
        except Exception as ex:
            log(f"[mirror] skipped: {type(ex).__name__}: {ex}")
    extra_apps = [
        {"name": r["name"], "url": r["url"], "summary": r.get("summary_short") or r.get("summary") or ""}
        for r in resources if r.get("category") == "video_app"
    ]
    apps_payload = dict(attribution)
    apps_payload["apps"] = [
        {k: a.get(k) for k in ("name", "version", "url", "alt_urls", "category", "open_source", "status", "tag", "desc", "sources", "mirrored", "downloads")}
        for a in apps
    ]
    (out_dir / "apps.json").write_text(json.dumps(apps_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    apps_html = render_apps(base, now_iso(), apps, extra_apps, args.repo_url, len(apps))
    (out_dir / "apps.html").write_text(apps_html, encoding="utf-8")
    log(f"[apps] merged {len(apps)} apps ({len(tvapp['apps'])} from TVAPP)")

    # 7. report
    vod_rows = [(m["name"], m["url"], m["kind"], str(m["sites"]), m["ks"], m["risky"], m["note"], m["source"]) for m in merged_vod]
    clean_rows = list(clean_report)
    lines = [
        "# zhuiju-sources 同步报告",
        "",
        f"- 生成时间：{now_iso()}",
        f"- 上游数据：{ZHUJU_REPO}（CC BY 4.0，updated_at={data.get('updated_at')}）、{TVAPP_REPO}（Apache-2.0）",
        f"- 可用多仓线路（透传）：{len(urls)} 条 → `zhuiju-vod-multi.json`（含 TVAPP 收录、本机探测失败但保留的地址）",
        f"- 清洗后多仓线路（无 hosts/doh/proxy/spider，仅保留 type 0/1 采集站）：{len(clean_entries)} 条 → `zhuiju-vod-clean-multi.json`",
        f"- 直播源：{len(lives)} 条 → `zhuiju-live.json`",
        f"- 软件：{len(apps)} 款 → `apps.html` / `apps.json`（两仓库同名软件已对比版本，保留较新者）",
        "",
        "## 点播配置探测结果（tvbox_config + TVAPP 接口源，已去重）",
        "",
        "| 名称 | 来源 | URL | 结果 | 站点数 | jar/js/py/http | 风险字段 | 备注 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, url, kind, sites, ks, risky, note, src in vod_rows:
        lines.append(f"| {name} | {src} | {url} | {kind} | {sites} | {ks} | {risky} | {note} |")
    lines += [
        "",
        "## 直播源探测结果（subscription + TVAPP 直播源，已去重）",
        "",
        "| 名称 | 来源 | URL | 结果 | 备注 |",
        "|---|---|---|---|---|",
    ]
    for name, url, kind, note, src in live_rows:
        lines.append(f"| {name} | {src} | {url} | {kind} | {note} |")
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

    # 7b. report page
    report_html = render_report(
        generated_at=now_iso(),
        upstream_updated_at=data.get("updated_at"),
        vod_count=len(urls),
        clean_count=len(clean_entries),
        live_count=len(lives),
        app_count=len(apps),
        vod_rows=vod_rows,
        live_rows=live_rows,
        clean_rows=clean_rows,
        repo_url=args.repo_url,
    )
    (out_dir / "report.html").write_text(report_html, encoding="utf-8")

    # 8. landing page
    index_html = render_index(
        base=base,
        generated_at=now_iso(),
        upstream_updated_at=data.get("updated_at"),
        vod_count=len(urls),
        clean_count=len(clean_entries),
        live_count=len(lives),
        repo_url=args.repo_url,
        app_count=len(apps),
    )
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")
    log(f"[done] outputs in {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
