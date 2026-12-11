# -*- coding: utf-8 -*-
"""海外源「站内可读」增强。

Hacker News / Steam / Product Hunt / GitHub 这四个源在国内直连打不开，
但它们的榜位本身有信息价值。日报的采集跑在 GitHub Actions 的海外机器上，
所以在这里把结构化内容抓一次、落到 data/ext_cache.json，页面直接读，
读者不需要访问原站。

抓取策略（每源用官方或稳定的结构化接口，不做全文爬取）：
  Steam        store.steampowered.com/api/appdetails  → 官方中文名 + 简介 + 价格
  Hacker News  hacker-news.firebaseio.com/v0/item     → 标题 + 分值 + 评论数
               hn.algolia.com/api/v1/items           → 前两条一级评论
  GitHub       api.github.com/repos                   → 描述 + star + 语言
  Product Hunt 详情页 og:description（无 token，Cloudflare 拦了就放弃）

英文内容会尝试机器翻译（google gtx 免费接口），失败保留英文原文；
本地没有外网时整段跳过，不拖慢采集。
"""
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
CACHE_PATH = DATA / "ext_cache.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
TIMEOUT = 8
TTL_DAYS = 45          # 缓存保留天数
FAIL_RETRY_DAYS = 3    # 抓取失败后隔几天再试
MAX_NEW_PER_RUN = 60   # 单轮最多抓多少条新条目，避免拖长采集
DEADLINE_SEC = 150     # 单轮增强的总时间上限

HOST_KIND = {
    "news.ycombinator.com": "hn",
    "store.steampowered.com": "steam",
    "www.producthunt.com": "ph",
    "producthunt.com": "ph",
    "github.com": "gh",
    "www.github.com": "gh",
}
NAME = {"hn": "Hacker News", "steam": "Steam", "ph": "Product Hunt", "gh": "GitHub"}
SHORT = {"hn": "HN", "steam": "Steam", "ph": "PH", "gh": "GitHub"}
ORDER = ["hn", "gh", "steam", "ph"]


def now():
    return datetime.now().astimezone()


# ---------------------------------------------------------------- HTTP

def _req(url, headers=None, timeout=TIMEOUT):
    hd = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        hd.update(headers)
    req = urllib.request.Request(url, headers=hd)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(2 * 1024 * 1024)


def _json(url, headers=None, timeout=TIMEOUT):
    raw = _req(url, headers, timeout)
    return json.loads(raw.decode("utf-8", "replace"))


def _text(url, headers=None, timeout=TIMEOUT):
    raw = _req(url, headers, timeout)
    return raw.decode("utf-8", "replace")


def strip_tags(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def cjk_ratio(s):
    s = str(s or "")
    if not s:
        return 0.0
    return sum(1 for c in s if "\u4e00" <= c <= "\u9fff") / float(len(s))


# ---------------------------------------------------------------- 抓取

def _steam(url):
    m = re.search(r"/app/(\d+)", url)
    if not m:
        return None
    aid = m.group(1)
    d = _json("https://store.steampowered.com/api/appdetails"
              "?appids=%s&l=schinese&cc=cn" % aid)
    node = (d or {}).get(aid) or {}
    if not node.get("success"):
        return None
    app = node.get("data") or {}
    name = (app.get("name") or "").strip()
    desc = strip_tags(app.get("short_description") or "")
    genres = [g.get("description") for g in (app.get("genres") or []) if g.get("description")]
    price = app.get("price_overview") or {}
    money = price.get("final_formatted") or ("免费" if app.get("is_free") else "")
    rel = (app.get("release_date") or {}).get("date") or ""
    bits = [x for x in (money, "、".join(genres[:2]), rel) if x]
    if not (name or desc):
        return None
    return {"zh": name[:80], "abs": desc[:200], "meta": " · ".join(bits)[:80], "en": ""}


def _hn(url):
    m = re.search(r"[?&]id=(\d+)", url)
    if not m:
        return None
    iid = m.group(1)
    it = _json("https://hacker-news.firebaseio.com/v0/item/%s.json" % iid) or {}
    if not it or it.get("deleted"):
        return None
    title = it.get("title") or ""
    score = it.get("score") or 0
    ncmt = it.get("descendants") or 0
    meta = "▲ %d · 评论 %d" % (score, ncmt)
    body = ""
    # 文章自身没有正文可抓（链接到第三方站点），这里取前两条一级评论当导读
    try:
        tree = _json("https://hn.algolia.com/api/v1/items/%s" % iid, timeout=6)
        picked = []
        for ch in (tree.get("children") or []):
            txt = strip_tags(ch.get("text") or "")
            if len(txt) >= 60:
                picked.append(txt[:230])
            if len(picked) >= 2:
                break
        body = "\n".join(picked)
    except Exception:
        pass
    if not (title or body):
        return None
    return {"zh": "", "abs": body, "meta": meta, "en": title[:160]}


def _github(url):
    m = re.match(r"https?://(?:www\.)?github\.com/([^/?#]+)/([^/?#]+)", url)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    if repo.lower() in ("trending", "explore", "topics", "search", "sponsors"):
        return None
    hd = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        hd["Authorization"] = "Bearer " + token
    d = _json("https://api.github.com/repos/%s/%s" % (owner, repo), hd)
    if not isinstance(d, dict) or d.get("message"):
        return None
    desc = (d.get("description") or "").strip()
    stars = d.get("stargazers_count") or 0
    lang = d.get("language") or ""
    bits = ["★ %s" % _num(stars)]
    if lang:
        bits.append(lang)
    if d.get("archived"):
        bits.append("已归档")
    if not (desc or stars):
        return None
    return {"zh": "", "abs": desc[:200], "meta": " · ".join(bits)[:80], "en": ""}


def _ph(url):
    m = re.search(r"producthunt\.com/(?:products|posts)/([^/?#]+)", url)
    if not m:
        return None
    slug = m.group(1)
    try:
        page = _text("https://www.producthunt.com/products/%s" % slug, timeout=6)
    except Exception:
        return None
    if "producthunt" not in page.lower() and len(page) < 500:
        return None
    desc = ""
    mm = re.search(r'<meta[^>]+property="og:description"[^>]+content="([^"]*)"', page)
    if not mm:
        mm = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]*)"', page)
    if mm:
        desc = html.unescape(mm.group(1)).strip()
    desc = re.sub(r"\s*\|\s*Product Hunt.*$", "", desc)
    if not desc:
        return None
    return {"zh": "", "abs": desc[:200], "meta": "", "en": ""}


FETCH = {"steam": _steam, "hn": _hn, "gh": _github, "ph": _ph}


def _num(n):
    """星数/分值压缩成 1.2k 这样的短写法。"""
    try:
        n = int(n)
    except Exception:
        return "0"
    if n >= 10000:
        return "%.0fk" % (n / 1000.0)
    if n >= 1000:
        return "%.1fk" % (n / 1000.0)
    return str(n)


# ---------------------------------------------------------------- 翻译

def translate(text):
    """英 → 中。免费接口不可用时返回空串，调用方保留英文。"""
    text = (text or "").strip()
    if not text or cjk_ratio(text) >= 0.25:
        return text
    try:
        q = urllib.parse.quote(text[:380])
        d = _json("https://translate.googleapis.com/translate_a/single"
                  "?client=gtx&sl=auto&tl=zh-CN&dt=t&q=" + q, timeout=6)
    except Exception:
        return ""
    try:
        out = "".join(seg[0] for seg in d[0] if seg and seg[0])
    except Exception:
        return ""
    return out.strip()


# ---------------------------------------------------------------- 缓存

def load_cache():
    doc = {"updated": "", "version": 1, "items": {}}
    if CACHE_PATH.exists():
        try:
            doc = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    if not isinstance(doc.get("items"), dict):
        doc["items"] = {}
    return doc


def save_cache(doc):
    cutoff = (now() - timedelta(days=TTL_DAYS)).isoformat()
    items = dict((k, v) for k, v in doc["items"].items()
                 if isinstance(v, dict) and (v.get("t") or "") >= cutoff)
    if len(items) > 6000:
        keep = sorted(items.items(), key=lambda kv: kv[1].get("t") or "")[-6000:]
        items = dict(keep)
    doc["items"] = items
    doc["updated"] = now().isoformat(timespec="seconds")
    DATA.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(doc, ensure_ascii=False,
                                     separators=(",", ":")), encoding="utf-8")
    return doc


def kind_of(url):
    try:
        host = urllib.parse.urlparse(url or "").netloc.lower()
    except Exception:
        return ""
    return HOST_KIND.get(host, "")


def _reachable():
    """先探一次海外接口：本机没外网（或全被墙）就别白跑 60 次超时。"""
    try:
        _json("https://hacker-news.firebaseio.com/v0/maxitem.json", timeout=5)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- 主入口

def enrich(topics, log=print):
    """给 topics 里属于海外源的条目补 ext 字段。

    topics: {title: {"url":..., "best":..., ...}}（就地修改）
    返回统计 dict。
    """
    cands = []
    for title, t in topics.items():
        k = kind_of(t.get("url", ""))
        if k:
            cands.append((t.get("best", 999), k, title, t))
    if not cands:
        return {"kind": "skip", "total": 0}
    cands.sort()

    doc = load_cache()
    items = doc["items"]
    stats = {"cached": 0, "new": 0, "fail": 0, "trans": 0, "skip": 0}
    nowts = now().isoformat(timespec="seconds")
    fresh_cut = (now() - timedelta(days=FAIL_RETRY_DAYS)).isoformat()

    def apply(t, e):
        ex = {"k": e.get("k", "")}
        for key in ("zh", "zt", "abs", "meta", "en"):
            if e.get(key):
                ex[key] = e[key]
        t["ext"] = ex

    # 先吃缓存
    todo = []
    for _, k, title, t in cands:
        url = t["url"]
        e = items.get(url)
        if isinstance(e, dict):
            if e.get("ok"):
                stats["cached"] += 1
                apply(t, e)
                continue
            if (e.get("t") or "") >= fresh_cut:
                stats["skip"] += 1
                continue
        todo.append((k, url, t, title))

    if not todo:
        save_cache(doc)
        log("  ext: 全部命中缓存 %d 条" % stats["cached"])
        return stats

    if not _reachable():
        stats["skip"] += len(todo)
        log("  ext: 海外接口不可达（本地无外网？），跳过 %d 条" % len(todo))
        save_cache(doc)
        return stats

    end_at = time.monotonic() + DEADLINE_SEC
    tried = 0
    for k, url, t, title in todo:
        if tried >= MAX_NEW_PER_RUN or time.monotonic() > end_at:
            break
        tried += 1
        got = None
        try:
            got = FETCH[k](url)
        except Exception as exc:
            got = None
            _ = exc
        if not got:
            items[url] = {"t": nowts, "k": k, "ok": 0}
            stats["fail"] += 1
            continue
        # 英文摘要/标题补一份中文
        if k in ("gh", "ph", "hn"):
            src = got.get("abs") or ""
            if src and cjk_ratio(src) < 0.25:
                zh = translate(src)
                if zh:
                    got["en"] = src[:200]
                    got["abs"] = zh[:230]
                    stats["trans"] += 1
            if k == "hn" and got.get("en") and got.get("abs"):
                got["en"] = re.sub(r"\s+", " ", got["en"])[:160]
        # HN 的标题是英文新闻标题，顺手译一份中文；GitHub 的 owner/repo、
        # Product Hunt 的产品名是专有名词，翻译只会添乱，不动。
        if k == "hn" and title and cjk_ratio(title) < 0.45:
            zt = translate(title)
            if zt:
                got["zt"] = zt[:160]
        got["k"] = k
        got["ok"] = 1
        got["t"] = nowts
        items[url] = got
        apply(t, got)
        stats["new"] += 1
        time.sleep(0.2)

    save_cache(doc)
    log("  ext: 新增 %d / 缓存 %d / 失败 %d / 翻译 %d / 跳过 %d"
        % (stats["new"], stats["cached"], stats["fail"], stats["trans"], stats["skip"]))
    return stats


def lookup(url, cache=None):
    """渲染时按 URL 取已抓内容（页面生成和采集可能不是同一天）。"""
    doc = cache if cache is not None else load_cache()
    e = doc["items"].get(url)
    if isinstance(e, dict) and e.get("ok"):
        return e
    return None


def load():
    return load_cache()
