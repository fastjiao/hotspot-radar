# -*- coding: utf-8 -*-
"""GitHub 仓库说明抓取。

GitHub 在国内常常打得开一半、点进去还要再跳一次；日报里每个仓库条目
后面直接跟一句说明，就不用逐条点开了。

采集跑在 GitHub Actions 的海外机器上，所以在这里抓 api.github.com 的
repos 接口（描述 + star + 语言），英文描述过一次机器翻译，结果按 URL
缓存到 data/ext_cache.json，页面生成时直接读，不再联网。

工作流里给 GITHUB_TOKEN，避免未认证的 60 次/小时限额。
"""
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

UA = "hotspot-radar/1.0 (+https://github.com/fastjiao/hotspot-radar)"
TIMEOUT = 8
TTL_DAYS = 45          # 缓存保留天数
FAIL_RETRY_DAYS = 3    # 抓取失败后隔几天再试
MAX_NEW_PER_RUN = 40   # 单轮最多抓多少条，避免拖长采集
DEADLINE_SEC = 60      # 单轮总时间上限

SKIP_OWNERS = ("trending", "explore", "topics", "search", "sponsors", "settings")


def now():
    return datetime.now().astimezone()


def _get_json(url, headers=None, timeout=TIMEOUT):
    hd = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    if headers:
        hd.update(headers)
    req = urllib.request.Request(url, headers=hd)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(512 * 1024).decode("utf-8", "replace"))


def cjk_ratio(s):
    s = str(s or "")
    if not s:
        return 0.0
    return sum(1 for c in s if "\u4e00" <= c <= "\u9fff") / float(len(s))


def _num(n):
    try:
        n = int(n)
    except Exception:
        return "0"
    if n >= 1000:
        return "%.1fk" % (n / 1000.0)
    return str(n)


def repo_of(url):
    """从仓库链接里取 owner/repo；不是仓库页（trending/topics…）返回空。"""
    m = re.match(r"https?://(?:www\.)?github\.com/([^/?#]+)/([^/?#]+)", url or "")
    if not m:
        return ""
    owner, repo = m.group(1), m.group(2)
    repo = re.sub(r"\.git$", "", repo)
    if owner.lower() in SKIP_OWNERS or repo.lower() in SKIP_OWNERS:
        return ""
    return "%s/%s" % (owner, repo)


def translate(text):
    """英 → 中。免费接口不可用时返回空串，调用方保留英文。"""
    text = (text or "").strip()
    if not text or cjk_ratio(text) >= 0.25:
        return text
    try:
        q = urllib.parse.quote(text[:380])
        d = _get_json("https://translate.googleapis.com/translate_a/single"
                      "?client=gtx&sl=auto&tl=zh-CN&dt=t&q=" + q, timeout=6)
        return "".join(seg[0] for seg in d[0] if seg and seg[0]).strip()
    except Exception:
        return ""


def fetch_repo(full):
    token = os.environ.get("GITHUB_TOKEN")
    hd = {"Authorization": "Bearer " + token} if token else {}
    d = _get_json("https://api.github.com/repos/%s" % full, hd)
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
    got = {"k": "gh", "abs": desc[:200], "meta": " · ".join(bits)[:60]}
    if desc and cjk_ratio(desc) < 0.25:
        zh = translate(desc)
        if zh:
            got["abs"] = zh[:220]
            got["en"] = desc[:200]
    return got


# ---------------------------------------------------------------- 缓存

def load_cache():
    doc = {"updated": "", "version": 2, "items": {}}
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
    if len(items) > 4000:
        keep = sorted(items.items(), key=lambda kv: kv[1].get("t") or "")[-4000:]
        items = dict(keep)
    doc["items"] = items
    doc["updated"] = now().isoformat(timespec="seconds")
    DATA.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(doc, ensure_ascii=False,
                                     separators=(",", ":")), encoding="utf-8")


def _reachable():
    """先探一次：本机没外网就别白跑几十次超时。"""
    try:
        _get_json("https://api.github.com/rate_limit", timeout=5)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- 主入口

def enrich(topics, log=print):
    """给 topics 里指向 GitHub 仓库的条目补 ext（就地修改）。"""
    cands = []
    for title, t in topics.items():
        full = repo_of(t.get("url", ""))
        if full and not (t.get("ext") or {}).get("abs"):
            cands.append((t.get("best", 999), full, t))
    cands.sort(key=lambda x: x[0])
    if not cands:
        return {"new": 0, "cached": 0, "fail": 0, "skip": 0}

    doc = load_cache()
    items = doc["items"]
    stats = {"new": 0, "cached": 0, "fail": 0, "skip": 0}
    nowts = now().isoformat(timespec="seconds")
    fresh_cut = (now() - timedelta(days=FAIL_RETRY_DAYS)).isoformat()

    todo = []
    for _, full, t in cands:
        key = "gh:" + full.lower()
        e = items.get(key)
        if isinstance(e, dict):
            if e.get("ok"):
                stats["cached"] += 1
                t["ext"] = dict((k, v) for k, v in e.items()
                                if k in ("k", "abs", "meta", "en"))
                continue
            if (e.get("t") or "") >= fresh_cut:
                stats["skip"] += 1
                continue
        todo.append((full, key, t))

    if not todo:
        save_cache(doc)
        log("  ext: 全部命中缓存 %d 条" % stats["cached"])
        return stats

    if not _reachable():
        stats["skip"] += len(todo)
        log("  ext: GitHub API 不可达（本地无外网？），跳过 %d 条" % len(todo))
        save_cache(doc)
        return stats

    end_at = time.monotonic() + DEADLINE_SEC
    for full, key, t in todo[:MAX_NEW_PER_RUN]:
        if time.monotonic() > end_at:
            break
        try:
            got = fetch_repo(full)
        except Exception:
            got = None
        if not got:
            items[key] = {"t": nowts, "k": "gh", "ok": 0}
            stats["fail"] += 1
            continue
        got["ok"] = 1
        got["t"] = nowts
        items[key] = got
        t["ext"] = dict((k, v) for k, v in got.items()
                        if k in ("k", "abs", "meta", "en"))
        stats["new"] += 1
        time.sleep(0.15)

    save_cache(doc)
    log("  ext: 新增 %d / 缓存 %d / 失败 %d / 跳过 %d"
        % (stats["new"], stats["cached"], stats["fail"], stats["skip"]))
    return stats
