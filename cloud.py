# -*- coding: utf-8 -*-
"""社会热点雷达 · GitHub Actions 云端版（零第三方依赖）

    python cloud.py collect   采集一次，合并写入 data/YYYY-MM-DD.json
    python cloud.py report    聚合当天，生成 docs/index.html 与 docs/day-YYYYMMDD.html

数据源：以 newsnow 公共聚合接口为主（47 个频道，覆盖大众热榜与新闻/科技/财经），
现有直连源作为补充，见 config.json。

日报结构分三层：
  1. 今日焦点    事件级（跨平台报道合并后的真实热度）
  2. 事件要闻    按内容分类归档，可展开看同事件的所有原始标题
  3. 全部条目    逐条信息流，支持搜索 / 分类 / 平台 / 排序
另有「按平台浏览」区块，回答“每个源今天都在聊什么”。
"""
import argparse
import json
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import archive
import events as ev
import ext
import hotspot as h
import site_nav

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
DOCS = BASE / "docs"
BJ = timezone(timedelta(hours=8))
# 一天的归并条目低于这个数就算「没采到东西」：正常一轮 47 个源能出上千条，
# 只有采集全挂或文件缺失才会掉到几十条。日报据此回退到上一个有数据的日子。
MIN_TOPICS = 100
MAX_LOOKBACK = 7

# 平台栏目（newsnow 的 column），平台分类按此分组
COLUMN_LABEL = (("china", "中国·社会"), ("tech", "科技"), ("finance", "财经"),
                ("world", "国际"), ("sports", "体育"))


def now():
    return datetime.now(BJ)


def esc(s):
    return h.esc(s)


def link(title, url, cls=""):
    label = esc(title)
    if url and url.startswith(("http://", "https://")):
        c = ' class="%s"' % cls if cls else ""
        return ('<a%s href="%s" target="_blank" rel="noopener noreferrer">%s</a>'
                % (c, esc(url), label))
    return label


def _desc_html(t):
    """条目底下那行补充说明。目前只有 GitHub 仓库有（采集时抓的 ext）。"""
    e = t.get("ext") or {}
    if e.get("k") != "gh":
        return ""
    parts = []
    if e.get("abs"):
        parts.append(esc(e["abs"]))
    if e.get("meta"):
        parts.append('<em>%s</em>' % esc(e["meta"]))
    if not parts:
        return ""
    return '<span class="xd">%s</span>' % " · ".join(parts)


# ---------------------------------------------------------------- 采集

def collect():
    cfg = h.load_config()
    DATA.mkdir(parents=True, exist_ok=True)
    day = now().strftime("%Y-%m-%d")
    ts = now().isoformat(timespec="seconds")
    path = DATA / (day + ".json")

    doc = {"date": day, "runs": 0, "topics": {}}
    if path.exists():
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    topics = doc.setdefault("topics", {})

    total, ok, fail = 0, [], []
    plats = [p for p in cfg["platforms"] if p.get("enabled", True)]
    print("collect: %d 个平台" % len(plats))
    for pl in plats:
        name = pl["name"]
        try:
            items = h.fetch(pl["id"], pl["domain"])
            ok.append(name)
            total += len(items)
            for rank, title, url in items:
                t = topics.get(title)
                if t is None:
                    t = {"count": 0, "platforms": [], "pids": [], "best": rank,
                         "first": ts, "last": ts, "url": url}
                    topics[title] = t
                t["count"] += 1
                if name not in t["platforms"]:
                    t["platforms"].append(name)
                pids = t.setdefault("pids", [])
                if pl["id"] not in pids:
                    pids.append(pl["id"])
                t["best"] = min(t["best"], rank)
                t["last"] = ts
                if url and not t.get("url"):
                    t["url"] = url
        except Exception as e:
            fail.append(name)
            print("  %-16s failed: %s" % (name[:16], str(e)[:90]))
        time.sleep(float(cfg.get("request_interval", 0.15)))

    # 海外源（HN / Steam / Product Hunt / GitHub）在国内打不开，
    # 趁采集跑在海外机器上把结构化内容抓下来存进当天数据。
    ext.enrich(topics, log=print)

    doc["runs"] = doc.get("runs", 0) + 1
    doc["date"] = day
    doc["sources_ok"] = len(ok)
    doc["sources_fail"] = len(fail)
    doc["fail_names"] = fail[:12]
    path.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8")
    keep = int(cfg.get("retention_days", 45))
    cutoff = (now() - timedelta(days=keep)).strftime("%Y-%m-%d")
    for f in DATA.glob("20??-??-??.json"):
        if f.stem < cutoff:
            f.unlink()

    print("collect: %d items / %d ok / %d fail / %d topics / run %d / %.0f KB" % (
        total, len(ok), len(fail), len(topics), doc["runs"],
        path.stat().st_size / 1024.0))

    # 采集完直接重建当天页面：页面由「采集成功」驱动，而不是靠某一班定时
    # 是否准点。调度丢批次时最多少几张快照，不会出现整天空白。
    # 渲染失败不影响已落盘的数据，只记一条日志。
    try:
        build(day)
    except Exception as e:
        print("render after collect failed: %s" % str(e)[:200])


def merge_days(start):
    merged, runs = {}, 0
    day_rows, ok_max, fail_names = [], 0, []
    for p in sorted(DATA.glob("20??-??-??.json")):
        if p.stem < start:
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        topics = doc.get("topics") or {}
        runs += doc.get("runs", 0)
        ok_max = max(ok_max, doc.get("sources_ok", 0))
        if doc.get("fail_names"):
            fail_names = doc["fail_names"]
        day_rows.append((p.stem, doc.get("runs", 0), len(topics)))
        for title, t in topics.items():
            m = merged.get(title)
            if m is None:
                m = {"count": 0, "platforms": [], "pids": [],
                     "best": t["best"], "first": t["first"], "last": t["last"],
                     "url": t.get("url", "")}
                merged[title] = m
            m["count"] += t["count"]
            for pl in t.get("platforms") or []:
                if pl not in m["platforms"]:
                    m["platforms"].append(pl)
            for pid in t.get("pids") or []:
                if pid not in m["pids"]:
                    m["pids"].append(pid)
            m["best"] = min(m["best"], t["best"])
            if t.get("first", "") < m["first"]:
                m["first"] = t["first"]
            if t.get("last", "") > m["last"]:
                m["last"] = t["last"]
            if t.get("url") and not m["url"]:
                m["url"] = t["url"]
            if t.get("ext") and not m.get("ext"):
                m["ext"] = t["ext"]
    return merged, runs, day_rows, ok_max, fail_names


# ---------------------------------------------------------------- 跨天去重（日报）
# data/daily_seen.json：{标题指纹: 首次出现日期}。日报只把「今天首次出现」
# 的内容送进焦点 / 要闻；往期已见条目收进「全部条目」折叠区。
# 首次启用时会从更早的 data/*.json 自动回填，无需手工准备历史。

DAILY_SEEN_PATH = DATA / "daily_seen.json"
DAILY_SEEN_VERSION = 1


def load_daily_seen(day):
    items, scanned = {}, ""
    try:
        doc = json.loads(DAILY_SEEN_PATH.read_text(encoding="utf-8"))
        items = doc.get("items") or {}
        scanned = doc.get("scanned") or ""
    except Exception:
        pass
    if scanned < day:
        for p in sorted(DATA.glob("20??-??-??.json")):
            if p.stem >= day:
                continue
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            for title in (d.get("topics") or {}):
                fp = ev.norm(title)
                if fp and fp not in items:
                    items[fp] = p.stem
        if day > scanned:
            scanned = day
    return items, scanned


def save_daily_seen(items, scanned):
    DATA.mkdir(parents=True, exist_ok=True)
    doc = {"updated": scanned, "version": DAILY_SEEN_VERSION,
           "items": dict(sorted(items.items()))}
    DAILY_SEEN_PATH.write_text(json.dumps(doc, ensure_ascii=False,
                                          separators=(",", ":")),
                               encoding="utf-8")


def split_new_topics(merged, day):
    """拆出今日首次出现的话题：返回 (new_topics, old_first)。

    old_first: {标题: 首次出现日期}，用于折叠区标注；同一话题当天多轮
    采集持续在榜仍算今日新增（首次日期 == day）。
    """
    items, scanned = load_daily_seen(day)
    new_topics, old_first = {}, {}
    for title, t in merged.items():
        fp = ev.norm(title)
        if not fp:
            new_topics[title] = t
            continue
        first = items.get(fp)
        if first is not None and first < day:
            old_first[title] = first
        else:
            new_topics[title] = t
            if first is None:
                items[fp] = day
    save_daily_seen(items, scanned)
    return new_topics, old_first


# ---------------------------------------------------------------- 渲染

def cjk_ratio(s):
    """标题里中文占比。焦点区优先中文标题，避免英文源霸占头条。"""
    s = str(s)
    if not s:
        return 0.0
    cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    return cjk / float(len(s))


def pick_focus(evs, n=6):
    """先挑中文事件，数量不够再用英文事件补足。"""
    zh = [e for e in evs if cjk_ratio(e["title"]) >= 0.45]
    en = [e for e in evs if cjk_ratio(e["title"]) < 0.45]
    return (zh + en)[:n]



def render(merged, evs, runs, start, ok_sources, fail_names, cfg, old_first=None):
    end = now()
    # 日期标签跟着「数据所属的那一天」走，而不是生成时刻：调度延迟时页面会
    # 落到昨天，标题若仍写今天就对不上了。
    try:
        day = datetime.strptime(start, "%Y-%m-%d")
    except Exception:
        day = end
    issue = "%s 周%s" % (day.strftime("%Y-%m-%d"), "一二三四五六日"[day.weekday()])
    period = "%s 00:00 ~ 23:59" % start
    plats_cfg = [p for p in cfg["platforms"] if p.get("enabled", True)]
    pid2name = dict((p["id"], p["name"]) for p in plats_cfg)
    pid2col = dict((p["id"], p.get("column", "")) for p in plats_cfg)
    pid2tier = dict((p["id"], p.get("tier", "news")) for p in plats_cfg)
    old_first = old_first or {}
    new_count = len(merged) - len(old_first)

    # 要闻门槛：有核心源（news/social）参与，或至少两个非静态平台交叉报道。
    # 焦点门槛更严：必须有一家权威新闻源 + 跨平台报道（或 4 个核心平台共同
    # 上榜），避免单条娱乐/游戏热榜和财经快讯占据头条。
    def _qualified(e):
        return (e.get("core_platforms", 0) >= 1
                or e.get("non_static_platforms", 0) >= 2)

    def _focus_ok(e):
        news = e.get("news_platforms", 0)
        core = e.get("core_platforms", 0)
        return ((news >= 1 and core >= 2)
                or (core >= 1 and e.get("non_static_platforms", 0) >= 3)
                or core >= 4)

    qualified = [e for e in evs if _qualified(e)]
    pool = [e for e in qualified if _focus_ok(e)]
    if len(pool) < 6:
        have = set(id(e) for e in pool)
        pool += [e for e in qualified if id(e) not in have]
    top_events = pick_focus(pool, 6)
    focus_ids = set(id(e) for e in top_events)
    # 事件列表只铺热度前 200 个：再往后的事件单条报道数已很弱，
    # 由「全部条目」兜底，避免页面被重复内容撑到 1MB 以上。
    rest = [e for e in qualified if id(e) not in focus_ids]
    # 中文标题优先，英文源（Hacker News / Product Hunt）不该占据要闻前排；
    # 同一语言里权威新闻源事件排在纯热榜/纯快讯事件前，避免被八卦与快讯刷屏。
    rest.sort(key=lambda e: (cjk_ratio(e["title"]) < 0.45,
                             e.get("news_platforms", 0) == 0, -e["score"]))
    rest_events = rest[:200]

    used_pids = Counter()
    for t in merged.values():
        for pid in t.get("pids") or []:
            used_pids[pid] += 1
    plat_count = len(used_pids)
    cat_count = Counter(e["cat"] for e in evs)

    # 平台视图：只看今日新增，静态源不再占卡片
    by_pid = {}
    for title, t in merged.items():
        if title in old_first:
            continue
        for pid in t.get("pids") or []:
            if pid2tier.get(pid, "news") == "static":
                continue
            by_pid.setdefault(pid, []).append((t["best"], title, t.get("url", "")))
    for pid in by_pid:
        by_pid[pid].sort()

    cats_present = [c for c in ev.CAT_ORDER if cat_count.get(c)]

    # 一句话摘要：最热事件 + 覆盖总量
    lead_ev = top_events[0] if top_events else (qualified[0] if qualified else None)
    if lead_ev:
        lead = "今日最受关注的是「%s」，%d 个平台共 %d 条报道。" % (
            lead_ev["title"], len(lead_ev["platforms"]), len(lead_ev["items"]))
    else:
        lead = "今日暂无达到要闻门槛的新事件，等待下一轮采集。"

    P = []
    P.append('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">')
    P.append('<meta name="viewport" content="width=device-width,initial-scale=1">')
    P.append('<title>社会热点日报 · %s</title>' % esc(issue))
    P.append(h.STYLE)
    P.append(site_nav.head_css())
    P.append(archive.head_css())
    P.append('</head><body>')
    P.append(site_nav.nav_html("radar"))
    P.append('<div class="wrap">')

    P.append('<header class="masthead">')
    P.append('<div><p class="kicker">DAILY PUBLIC ATTENTION DIGEST</p>')
    P.append('<h1>社会热点日报</h1></div>')
    P.append('<div class="issue"><b>%s</b>统计周期 %s<br>每轮采集后自动刷新</div>'
             % (esc(issue), esc(period)))
    P.append('</header>')

    P.append('<p class="summary">%s</p>' % esc(lead))

    P.append('<div class="stats">')
    for label, val in (("覆盖平台", plat_count), ("采集批次", runs),
                       ("今日新增", new_count), ("要闻事件", len(qualified)),
                       ("原始条目", len(merged))):
        P.append('<div class="stat"><b>%s</b><span>%s</span></div>' % (val, label))
    P.append('</div>')

    if fail_names:
        P.append('<p class="health">本次有 %d 个源未能取到数据（%s）。'
                 '缺失属偶发，下一轮会自动重试。</p>'
                 % (len(fail_names), esc("、".join(fail_names))))

    # ---------------- 工具条 ----------------
    P.append('<div class="toolbar" id="toolbar">')
    P.append('<div class="field"><input type="search" id="q" '
             'placeholder="搜索标题…" autocomplete="off"></div>')
    P.append('<div class="chips" id="cat-chips">')
    P.append('<button class="chip" data-cat="all" aria-pressed="true">全部</button>')
    for c in cats_present:
        P.append('<button class="chip" data-cat="%s" aria-pressed="false">%s'
                 '<span class="n">%d</span></button>'
                 % (c, esc(ev.CAT_LABEL[c]), cat_count[c]))
    P.append('</div>')
    # 平台多选：勾选=显示，不勾=隐藏，双击=只看该平台
    P.append('<div class="field psel" id="psel">')
    P.append('<button type="button" class="ptrig" id="ptr" aria-expanded="false" '
             'aria-controls="ppanel">全部平台</button>')
    P.append('<div class="ppanel" id="ppanel" hidden><div class="phead">'
             '<span class="pt">按平台筛选</span>'
             '<button type="button" class="plnk" id="pall">全选</button>'
             '<button type="button" class="plnk" id="pnone">清空</button></div>'
             '<div class="pbody">')
    for col, col_label in COLUMN_LABEL:
        ids = [p["id"] for p in plats_cfg if p.get("column") == col and used_pids.get(p["id"])]
        if not ids:
            continue
        P.append('<div class="pcol"><div class="pch">%s</div>' % esc(col_label))
        for pid in ids:
            P.append('<label class="pitem" data-pid="%s">'
                     '<input type="checkbox" value="%s" checked>'
                     '<span class="pname">%s</span><span class="pnum">%d</span></label>'
                     % (esc(pid), esc(pid), esc(pid2name[pid]), used_pids[pid]))
        P.append('</div>')
    P.append('</div></div></div>')
    P.append('<div class="field"><select id="sort">'
             '<option value="hot">按热度</option>'
             '<option value="new">按最新</option>'
             '<option value="count">按上榜次数</option>'
             '</select></div>')
    P.append('<span class="count" id="count"></span>')
    P.append('</div>')

    # ---------------- 今日焦点 ----------------
    P.append('<section id="focus-sec">')
    P.append('<div class="sec-head"><h2>今日焦点<span class="en">Lead</span></h2>'
             '<span class="hint">今日首次上榜 · 核心源交叉或跨平台合并后排序</span></div>')
    P.append('<div class="focus" id="focus">')
    if not top_events:
        P.append('<p class="empty">今日暂无达到焦点门槛的新事件。</p>')
    for i, e in enumerate(top_events, 1):
        P.append('<article data-cat="%s" data-pid="%s" data-text="%s">'
                 % (e["cat"], " ".join(e["pids"]), esc(" ".join(e["items"]))))
        P.append('<div class="no">焦点 %02d</div>' % i)
        P.append('<h3>%s</h3>' % link(e["title"], e["url"]))
        P.append('<div class="meta">%s · <b>%d</b> 个平台 · <b>%d</b> 条报道 · 最高第 <b>%d</b> 位</div>'
                 % (esc(ev.CAT_LABEL[e["cat"]]), len(e["platforms"]),
                    len(e["items"]), e["best"]))
        P.append('</article>')
    P.append('</div></section>')

    # ---------------- 事件要闻 ----------------
    P.append('<section id="events-sec">')
    P.append('<div class="sec-head"><h2>事件要闻<span class="en">Events</span></h2>'
             '<span class="hint">今日新增、核心源或跨平台报道的事件；展开可见全部原始标题</span></div>')
    P.append('<div id="events">')
    if not rest_events:
        P.append('<p class="empty">今日暂无其他达到要闻门槛的新事件。</p>')
    for e in rest_events:
        plats = "、".join(e["platforms"][:3]) + ("…" if len(e["platforms"]) > 3 else "")
        P.append('<div class="event" data-cat="%s" data-pid="%s" data-text="%s" '
                 'data-best="%d" data-count="%d" data-time="%s">'
                 % (e["cat"], " ".join(e["pids"]), esc(" ".join(e["items"][:3])),
                    e["best"], len(e["items"]), esc(e["last"] or "")))
        P.append('<div class="ev-main"><div class="ev-title">'
                 '<span class="cat">%s</span>%s</div>' % (esc(ev.CAT_LABEL[e["cat"]]),
                                                          link(e["title"], e["url"])))
        P.append('<div class="ev-meta"><b>%d</b> 平台 · <b>%d</b> 条 · 最高 %d</div></div>'
                 % (len(e["platforms"]), len(e["items"]), e["best"]))
        P.append('<div class="ev-sub">%s</div>' % esc(plats))
        if len(e["items"]) > 1:
            P.append('<details class="more"><summary>其余 %d 条报道</summary><ul>'
                     % (len(e["items"]) - 1))
            for t in e["items"][1:]:
                v = merged.get(t) or {}
                P.append('<li>%s<span class="pl">%s</span></li>'
                         % (link(t, v.get("url", "")),
                            esc("、".join(v.get("platforms") or [])[:40])))
            P.append('</ul></details>')
        P.append('</div>')
    P.append('</div>')
    if len(rest_events) > 20:
        P.append('<button class="more-btn" id="ev-more">展开更多事件</button>')
    P.append('</section>')

    # ---------------- 全部条目 ----------------
    rows = sorted(merged.items(), key=lambda kv: (-kv[1]["count"], kv[1]["best"]))
    P.append('<section id="stream-sec">')
    P.append('<div class="sec-head"><h2>全部条目<span class="en">Everything</span></h2>'
             '<span class="hint">今日新增 %d 条 · 往期已见 %d 条 · 点标题直达原文 '
             '<label class="oldtoggle"><input type="checkbox" id="showold">显示往期</label></span></div>'
             % (new_count, len(old_first)))
    P.append('<div class="stream" id="stream">')
    for title, t in rows:
        pids = t.get("pids") or []
        serious = any(pid2tier.get(p, "news") == "news" for p in pids)
        cat = ev.classify(title, [pid2col.get(p, "") for p in pids], serious)
        is_old = title in old_first
        P.append('<div class="row" data-old="%s" data-cat="%s" data-pid="%s" '
                 'data-count="%d" data-best="%d" data-time="%s">'
                 % ("1" if is_old else "0", cat, " ".join(pids), t["count"],
                    t["best"], esc(t.get("last", ""))))
        # GitHub 仓库的说明补在标题下面一行，省得逐条点开看
        # （国内直连也常打不开，采集时已抓好存在 ext 里）。
        tag = ('<span class="oldtag" title="首次上榜 %s">往期</span>'
               % esc(old_first[title])) if is_old else ""
        P.append('<div class="t">%s<span class="cat-dot"></span>%s%s</div>'
                 % (tag, link(title, t.get("url", "")), _desc_html(t)))
        shown = t["platforms"][:2]
        extra = len(t["platforms"]) - len(shown)
        badges = "".join('<span class="badge">%s</span>' % esc(x) for x in shown)
        if extra > 0:
            badges += '<span class="badge">+%d</span>' % extra
        P.append('<div class="plats" title="%s">%s</div>'
                 % (esc("、".join(t["platforms"])), badges))
        P.append('<div class="c">%d 次</div>' % t["count"])
        P.append('<div class="b">%d</div>' % t["best"])
        P.append('</div>')
    P.append('</div>')
    P.append('<button class="more-btn" id="st-more">显示更多</button>')
    P.append('</section>')

    # ---------------- 按平台 ----------------
    P.append('<section id="plats-sec">')
    P.append('<div class="sec-head"><h2>按平台浏览<span class="en">By source</span></h2>'
             '<span class="hint">核心 / 财经源今日新增条目，按栏目分组</span></div>')
    for col, col_label in COLUMN_LABEL:
        ids = [p["id"] for p in plats_cfg
               if p.get("column") == col and p.get("tier", "news") != "static"
               and by_pid.get(p["id"])]
        if not ids:
            continue
        P.append('<p class="lede">%s</p>' % esc(col_label))
        P.append('<div class="pgrid">')
        for pid in ids:
            items = by_pid[pid][:5]
            P.append('<div class="pcard" data-pid="%s"><h4>%s<span class="nm">%d</span></h4>'
                     '<div class="col">%s</div><ol>'
                     % (esc(pid), esc(pid2name[pid]), len(by_pid[pid]), esc(col_label)))
            for best, title, url in items:
                P.append('<li>%s%s</li>'
                         % (link(title, url), _desc_html(merged.get(title) or {})))
            P.append('</ol></div>')
        P.append('</div>')
    P.append('</section>')

    P.append('<div class="foot"><span>社会热点日报 · GitHub Actions 每日生成 · '
             '数据源 newsnow 公共聚合接口（%d 个频道）</span>'
             '<span>仅汇总公开标题与链接，不含账号与密钥 · %s</span></div>'
             % (plat_count, end.strftime("%Y")))
    P.append('</div>')
    P.append(archive.widget("daily", start))
    P.append(_SCRIPT)
    P.append('</body></html>')
    return "".join(P)


_SCRIPT = """<script>
(function(){
  var nav=document.querySelector('.wb-nav');
  if(nav){document.documentElement.style.setProperty('--nav-h',nav.offsetHeight+'px');}
  var bar=document.getElementById('toolbar');
  if(bar){document.documentElement.style.setProperty('--bar-h',bar.offsetHeight+'px');}

  var state={q:'',cat:'all',sort:'hot'};
  var boxes=Array.prototype.slice.call(document.querySelectorAll('#ppanel input[type=checkbox]'));
  var NAMES={};
  boxes.forEach(function(b){
    var it=b.parentNode; var n=it.querySelector('.pname');
    NAMES[b.value]=n?n.textContent:b.value;
  });
  // sel===null 表示“全选、不过滤”，比逐个判断快
  var sel=null;
  var evList=Array.prototype.slice.call(document.querySelectorAll('#events .event'));
  var cards=Array.prototype.slice.call(document.querySelectorAll('#focus article'));
  var rows=Array.prototype.slice.call(document.querySelectorAll('#stream .row'));
  var pcards=Array.prototype.slice.call(document.querySelectorAll('#plats-sec .pcard'));
  var evShown=20, stShown=60, showOld=false;
  var evMore=document.getElementById('ev-more');
  var stMore=document.getElementById('st-more');
  var countEl=document.getElementById('count');
  var ptr=document.getElementById('ptr');
  var ppanel=document.getElementById('ppanel');
  var showOldBox=document.getElementById('showold');

  function syncSel(){
    var on=boxes.filter(function(b){return b.checked;});
    sel=(on.length===boxes.length)?null:on.map(function(b){return b.value;});
    if(ptr){
      var txt;
      if(sel===null){txt='全部平台';}
      else if(sel.length===0){txt='未选平台';}
      else if(sel.length===1){txt='只看 '+NAMES[sel[0]];}
      else {txt=sel.length+' 个平台';}
      ptr.firstChild.nodeValue=txt;
      ptr.classList.toggle('on',sel!==null);
    }
  }
  // ---- 平台勾选记在浏览器 localStorage：下次打开沿用上次的勾选 ----
  // 全选不存（视为默认，以后新增的平台自动算勾选）；部分勾选存所选 pid 数组；全不选存 []
  var LS_KEY='hr_platforms';
  function saveSel(){
    try{
      if(sel===null){localStorage.removeItem(LS_KEY);}
      else{localStorage.setItem(LS_KEY,JSON.stringify(sel));}
    }catch(e){}
  }
  function loadSel(){
    var raw=null;
    try{raw=localStorage.getItem(LS_KEY);}catch(e){return;}
    if(!raw) return;
    var saved=null;
    try{saved=JSON.parse(raw);}catch(e){return;}
    if(!Array.isArray(saved)) return;
    var hit=[];
    saved.forEach(function(v){
      for(var i=0;i<boxes.length;i++){if(boxes[i].value===v){hit.push(v);break;}}
    });
    if(saved.length && !hit.length) return; // 记住的平台今天一个都没出现 → 按默认全选
    boxes.forEach(function(b){b.checked=hit.indexOf(b.value)>=0;});
  }
  function pidHit(el){
    if(sel===null) return true;
    var pids=(el.getAttribute('data-pid')||'').split(' ');
    for(var i=0;i<pids.length;i++){if(sel.indexOf(pids[i])>=0) return true;}
    return false;
  }

  function textOf(el){
    var d=el.getAttribute('data-text');
    return (d!==null?d:el.textContent||'').toLowerCase();
  }
  function match(el){
    if(!showOld && el.getAttribute('data-old')==='1') return false;
    if(state.cat!=='all' && el.getAttribute('data-cat')!==state.cat) return false;
    if(!pidHit(el)) return false;
    if(state.q && textOf(el).indexOf(state.q)<0) return false;
    return true;
  }
  function sortRows(list){
    if(state.sort==='hot') return;
    list.sort(function(a,b){
      if(state.sort==='new'){
        return String(b.getAttribute('data-time')||'').localeCompare(String(a.getAttribute('data-time')||''));
      }
      return (parseFloat(b.getAttribute('data-count'))||0)-(parseFloat(a.getAttribute('data-count'))||0);
    });
  }
  function apply(){
    var shown=0;
    cards.forEach(function(c){var ok=match(c); c.classList.toggle('hidden',!ok); if(ok) shown++;});
    var evVisible=0;
    evList.forEach(function(e){
      var ok=match(e);
      e._ok=ok;
      if(!ok){e.classList.add('hidden');return;}
      evVisible++;
      var vis=evVisible<=evShown;
      e.classList.toggle('hidden',!vis);
    });
    if(evMore){evMore.classList.toggle('hidden',evVisible<=evShown);}
    var stVisible=0;
    rows.forEach(function(r){
      var ok=match(r); r._ok=ok;
      if(!ok){r.classList.add('hidden');return;}
      stVisible++;
      r.classList.toggle('hidden',stVisible>stShown);
    });
    if(stMore){stMore.classList.toggle('hidden',stVisible<=stShown);}
    // 按平台浏览：没勾的源整卡收起来；某栏全收时连栏目标题一起收
    pcards.forEach(function(c){c.classList.toggle('hidden',!pidHit(c));});
    document.querySelectorAll('#plats-sec .pgrid').forEach(function(g){
      var any=Array.prototype.some.call(g.querySelectorAll('.pcard'),function(c){
        return !c.classList.contains('hidden');});
      var lede=g.previousElementSibling;
      if(lede&&lede.classList.contains('lede')){lede.classList.toggle('hidden',!any);}
      g.classList.toggle('hidden',!any);
    });
    if(countEl){countEl.innerHTML='事件 <b>'+evVisible+'</b> · 条目 <b>'+stVisible+'</b>';}
  }
  document.querySelectorAll('#cat-chips .chip').forEach(function(chip){
    chip.addEventListener('click',function(){
      document.querySelectorAll('#cat-chips .chip').forEach(function(o){o.setAttribute('aria-pressed','false');});
      chip.setAttribute('aria-pressed','true');
      state.cat=chip.getAttribute('data-cat');
      evShown=20; stShown=60; apply();
    });
  });
  var q=document.getElementById('q');
  if(q){var t; q.addEventListener('input',function(){clearTimeout(t);t=setTimeout(function(){
    state.q=q.value.trim().toLowerCase(); evShown=20; stShown=60; apply();},140);});}
  if(showOldBox){showOldBox.addEventListener('change',function(){
    showOld=showOldBox.checked; stShown=60; apply();});}

  // ---- 平台复选框：勾选=显示、取消=隐藏、双击=只看该平台 ----
  function reset(){evShown=20; stShown=60;}
  boxes.forEach(function(b){
    b.addEventListener('change',function(){syncSel(); saveSel(); reset(); apply();});
    var it=b.parentNode;
    it.addEventListener('dblclick',function(ev){
      ev.preventDefault();
      boxes.forEach(function(o){o.checked=(o===b);});
      syncSel(); saveSel(); reset(); apply();
    });
  });
  if(ptr&&ppanel){
    function placePanel(){
      ppanel.style.left='0';
      var r=ptr.getBoundingClientRect(), w=ppanel.offsetWidth;
      var maxRight=document.documentElement.clientWidth-12;
      if(r.left+w>maxRight){
        var l=r.right-w-r.left;
        if(l<12-r.left){l=12-r.left;}
        ppanel.style.left=l+'px';
      }
    }
    ptr.addEventListener('click',function(ev){
      ev.stopPropagation();
      var open=!ppanel.hasAttribute('hidden');
      if(open){ppanel.setAttribute('hidden','');}
      else{ppanel.removeAttribute('hidden');placePanel();}
      ptr.setAttribute('aria-expanded',open?'false':'true');
    });
    document.addEventListener('click',function(ev){
      if(ppanel.hasAttribute('hidden')) return;
      if(ppanel.contains(ev.target)||ptr.contains(ev.target)) return;
      ppanel.setAttribute('hidden','');
      ptr.setAttribute('aria-expanded','false');
    });
    document.addEventListener('keydown',function(ev){
      if(ev.key==='Escape'&&!ppanel.hasAttribute('hidden')){
        ppanel.setAttribute('hidden','');
        ptr.setAttribute('aria-expanded','false');
      }
    });
  }
  var pall=document.getElementById('pall');
  if(pall){pall.addEventListener('click',function(){
    boxes.forEach(function(b){b.checked=true;}); syncSel(); saveSel(); reset(); apply();});}
  var pnone=document.getElementById('pnone');
  if(pnone){pnone.addEventListener('click',function(){
    boxes.forEach(function(b){b.checked=false;}); syncSel(); saveSel(); reset(); apply();});}
  loadSel();
  syncSel();
  var so=document.getElementById('sort');
  if(so){so.addEventListener('change',function(){
    state.sort=so.value;
    var box=document.getElementById('stream');
    var shown=[],hidden=[];
    rows.forEach(function(r){ (r._ok===false?hidden:shown).push(r); });
    sortRows(shown);
    shown.concat(hidden).forEach(function(r){box.appendChild(r);});
  });}
  if(evMore){evMore.addEventListener('click',function(){evShown+=30; apply();});}
  if(stMore){stMore.addEventListener('click',function(){stShown+=120; apply();});}
  document.querySelectorAll('#stream .row').forEach(function(row){
    row.addEventListener('dblclick',function(){
      var a=row.querySelector('a'); if(a) window.open(a.href,'_blank','noopener');
    });
  });
  apply();
})();
</script>"""


def day_topics(day):
    p = DATA / (day + ".json")
    if not p.exists():
        return 0
    try:
        return len(json.loads(p.read_text(encoding="utf-8")).get("topics") or {})
    except Exception:
        return 0


def pick_day():
    """挑一个「值得出页面」的日子：优先今天，数据不够就往前找。

    GitHub 的定时任务会漏批次、也会迟到，旧逻辑只认今天，一旦日报跑在
    当天第一次采集之前，就会渲染出一张 0 条目的空白页且永不自动修复。
    这里宁可展示昨天完整的日报，也不输出空白页。
    """
    today = now().date()
    days = [(today - timedelta(days=i)).strftime("%Y-%m-%d")
            for i in range(MAX_LOOKBACK)]
    for d in days:
        if day_topics(d) >= MIN_TOPICS:
            return d
    for d in days:                      # 实在都很薄，也比空白页强
        if day_topics(d) > 0:
            return d
    return days[0]


def build(day):
    """按某一天的数据生成 index.html 与 day-YYYYMMDD.html。"""
    cfg = h.load_config()
    DATA.mkdir(parents=True, exist_ok=True)
    DOCS.mkdir(parents=True, exist_ok=True)
    merged, runs, _day_rows, ok_sources, fail_names = merge_days(day)
    pid2name, pid2col, pid2tier = {}, {}, {}
    for p in cfg["platforms"]:
        if p.get("enabled", True):
            pid2name[p["id"]] = p["name"]
            pid2col[p["id"]] = p.get("column", "")
            pid2tier[p["id"]] = p.get("tier", "news")
    new_topics, old_first = split_new_topics(merged, day)
    evs = ev.build_events(new_topics, pid2col, pid2tier, pid2name)
    stamp = day.replace("-", "")
    day_file = "day-%s.html" % stamp
    archive.refresh(extra=[("daily", day_file, stamp)])
    html = render(merged, evs, runs, day, ok_sources, fail_names, cfg, old_first)
    (DOCS / "index.html").write_text(html, encoding="utf-8")
    (DOCS / day_file).write_text(html, encoding="utf-8")
    print("report: %s / %d topics (%d new) / %d events / %d runs / day-%s.html %.1f KB" % (
        day, len(merged), len(new_topics), len(evs), runs, stamp,
        len(html.encode("utf-8")) / 1024.0))
    return day


def report():
    return build(pick_day())


def main():
    ap = argparse.ArgumentParser(description="社会热点雷达云端版")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("collect")
    sub.add_parser("report")
    a = ap.parse_args()
    if a.cmd == "collect":
        collect()
    elif a.cmd == "report":
        report()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
