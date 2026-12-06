# -*- coding: utf-8 -*-
"""
热点信息差 · GitHub Actions 周报（零第三方依赖，纯标准库）

    python digest.py           生成 docs/digest.html + digest-YYYYMMDD.html 快照
    python digest.py --dry     只抓取并打印统计，不写文件

设计原则：
  1. 每个数据源独立 try/except，单个站点挂掉只标注、不影响整期产出；
  2. digest.html 恒为最新一期，digest-YYYYMMDD.* 是往期快照；
     往期索引与归档页由 archive.py 统一维护。
"""
import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import archive
import site_nav

BASE = Path(__file__).resolve().parent
DOCS = BASE / "docs"
DATA = BASE / "data"
BJ = timezone(timedelta(hours=8))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

SOURCES = [
    ("江苏省教育考试院", "https://www.jseea.cn/",
     "https://www.jseea.cn/webfile/index/index_zkxx/"),
    ("江苏招生考试·职教高考", "https://www.jszs.com/zhijiaogaokao/",
     "https://www.jszs.com/"),
    ("中国江苏网教育频道", "https://edu.jschina.com.cn/",
     "https://edu.jschina.com.cn/"),
    ("江苏省沛县中等专业学校", "http://www.pxzj.com/",
     "http://www.pxzj.com/"),
    ("南京信息职业技术学院", "https://www.njcit.cn/",
     "https://zs.njcit.cn/"),
    ("徐州市中考信息发布平台", "https://www.jsxzeea.cn/",
     "http://www.jsxzeea.cn/"),
]

# 必须至少命中一个强相关词，避免把「教师资格考试」「普通高考」等混进来
STRONG = ("职教高考", "中职", "分段培养", "3+3", "转段", "学业水平", "学考",
          "中专", "五年制", "对口单招", "高职", "征求志愿", "专业技能", "文化统考")
WEAK = ("报名", "考试", "志愿", "录取", "公示", "简章", "计划", "成绩",
        "分数线", "确认", "截止", "名单", "招生")
EXCLUDE = ("教师资格", "普通话", "职称", "工会", "党建", "党史",
           "运动会", "教职工", "招聘教师", "校园安全")
NODE_KEYS = ("报名", "考试", "志愿", "录取", "公示", "简章", "计划",
             "成绩", "分数线", "转段", "确认", "截止")

CSS = """
:root{--paper:#faf8f3;--ink:#1b1a17;--red:#b23a24;--muted:#6b675f;--line:#d8d3c8}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);
font-family:"Songti SC","Noto Serif CJK SC",Georgia,serif;line-height:1.75;
display:grid;grid-template-columns:minmax(220px,280px) minmax(0,1fr);gap:36px;align-items:start}
body > .wb-nav{grid-column:1 / -1;width:auto;margin-left:0}
body > .wrap{grid-column:2;width:100%}
body > .wb-sidebar{grid-column:1;grid-row:2;position:sticky;top:76px}
.wrap{max-width:none;margin:0 auto;width:100%;padding:36px 22px 70px}
@media(max-width:900px){
 body{display:block}
 body > .wb-sidebar{position:static;margin-top:48px}
 .wrap{max-width:900px;margin:0 auto}
}
@media(max-width:600px){h1{font-size:23px}.wrap{padding:22px 15px 50px}}
header{border-top:4px double var(--ink);border-bottom:1px solid var(--ink);padding:14px 0 18px}
h1{font-size:30px;margin:0;letter-spacing:2px}h2{font-size:19px;margin:38px 0 14px;
border-bottom:1px solid var(--line);padding-bottom:7px}h3{font-size:15px;margin:22px 0 8px}
.meta,.note{color:var(--muted);font-size:13px}.dateline{margin-top:8px;font-size:13px;color:var(--muted)}
.status{background:#f1ede3;border-left:3px solid var(--red);padding:10px 14px;margin:20px 0;font-size:13px}
.tag{display:inline-block;background:#eee7d9;color:#6a4b20;font-size:12px;padding:1px 7px;
border-radius:2px;margin-left:6px;white-space:nowrap}
.tag.none{background:#e9e6df;color:var(--muted)}
ul{list-style:none;padding:0;margin:0}li{padding:8px 0;border-bottom:1px dotted var(--line);font-size:14px}
a{color:#2b4d73;text-decoration:none}a:hover{text-decoration:underline}
.date{color:var(--muted);font-size:12px;margin-left:8px}
.empty{color:var(--muted);font-size:13px;padding:6px 0}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:6px 8px;
border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:normal}
details.old{margin:4px 0 6px;font-size:13px;color:var(--muted)}
details.old summary{cursor:pointer;list-style:none;padding:3px 0;color:var(--muted)}
details.old summary::-webkit-details-marker{display:none}
details.old summary::before{content:"▸ ";font-size:11px}
details.old[open] summary::before{content:"▾ "}
details.old ul{margin:2px 0 0;padding:0 0 0 16px}
details.old li{padding:4px 0;border-bottom:1px dotted var(--line);font-size:13px;color:var(--muted)}
details.old a{color:#6b7f95}
footer{margin-top:46px;border-top:1px solid var(--ink);padding-top:12px;color:var(--muted);font-size:12px}
"""


def now():
    return datetime.now(BJ)


def get(url, timeout=12, retry=1):
    """抓一个 URL，自动处理编码，失败重试一次。"""
    last = None
    for _ in range(retry + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/json,*/*",
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(500000)
                ctype = (resp.headers.get("Content-Type") or "").lower()
            if "charset=gb" in ctype or "charset=gbk" in ctype:
                return raw.decode("gb18030", "replace")
            for enc in ("utf-8", "gb18030"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "replace")
        except Exception as e:
            last = e
    raise last


class LinkParser(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.links = []
        self._href = None
        self._buf = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._buf = []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if len(text) >= 6:
                self.links.append((text, self._href))
            self._href = None
            self._buf = []


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def find_date(text):
    m = re.search(r"(20\d{2})[-/年.]?(\d{1,2})[-/月.]?(\d{1,2})", text)
    if m:
        return "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3)))
    m = re.search(r"(20\d{2})[-/年.]?(\d{1,2})月?", text)
    if m:
        return "%s-%02d" % (m.group(1), int(m.group(2)))
    return ""


def audience(title):
    """按「职教高考年份 = 中职毕业年份」推断届别；推断结果一律标注为预计。

    标题里常同时出现学考年份与职教高考年份
    （如「2026年学考和2027年中职职教高考报名」），
    此时优先取紧跟「职教高考」的年份，其次取最大年份。
    """
    years = [int(y) for y in re.findall(r"20\d{2}", title) if 2025 <= int(y) <= 2035]
    if not years:
        return "适用于：各届备考参考（以官方原文为准）"
    m = re.search(r"(20\d{2})年(?:中职)?职教高考", title)
    y = int(m.group(1)) if m else max(years)
    return "适用于：%d年6月毕业的中职生（%d届，预计）" % (y, y % 100)


def collect_sites():
    out = []
    for name, primary, fallback in SOURCES:
        item = {"name": name, "url": primary, "items": [], "error": ""}
        page, used, last_err = None, primary, ""
        for candidate in (primary, fallback):
            try:
                page = get(candidate)
                used = candidate
                break
            except Exception as e:
                last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
        if page is None:
            item["error"] = last_err or "未知错误"
            out.append(item)
            continue
        try:
            parser = LinkParser()
            parser.feed(page)
            seen = set()
            scored = []
            for text, href in parser.links:
                strong = sum(1 for k in STRONG if k in text)
                if strong == 0 or len(text) > 90 or any(x in text for x in EXCLUDE):
                    continue
                hits = strong * 3 + sum(1 for k in WEAK if k in text)
                link = urljoin(used, href or "")
                if not link.startswith("http") or link in seen:
                    continue
                seen.add(link)
                scored.append((hits, text, link))
            scored.sort(key=lambda x: -x[0])
            for _, text, link in scored[:12]:
                item["items"].append({
                    "title": text, "url": link,
                    "date": find_date(text + " " + link),
                    "tag": audience(text),
                })
            if not item["items"]:
                item["error"] = "页面可访问，但未匹配到职教高考相关条目"
        except Exception as e:
            item["error"] = "%s: %s" % (type(e).__name__, str(e)[:90])
        out.append(item)
    return out


def collect_xwlb(days=7):
    """央视《新闻联播》每日分条目标题，页面里的 title 属性就是条目名。"""
    out = []
    today = now().date()
    for i in range(days, 0, -1):
        d = today - timedelta(days=i)
        stamp = d.strftime("%Y%m%d")
        label = d.strftime("%Y-%m-%d")
        url = "https://tv.cctv.com/lm/xwlb/day/%s.shtml" % stamp
        row = {"date": label, "url": url, "items": [], "error": ""}
        try:
            page = get(url, timeout=7)
            titles = re.findall(r'title="(\[视频\][^"]{4,})"', page)
            uniq = []
            for t in titles:
                t = re.sub(r"^\[视频\]", "", t).strip()
                if t and t not in uniq:
                    uniq.append(t)
            row["items"] = uniq[:25]
            if not row["items"]:
                row["error"] = "当日页面暂无条目"
        except Exception as e:
            row["error"] = "%s（可能尚未更新或被网络拦截）" % type(e).__name__
        out.append(row)
    return out


def collect_github(days=7):
    since = (now().date() - timedelta(days=days)).isoformat()
    url = ("https://api.github.com/search/repositories?q=created:>%s"
           "&sort=stars&order=desc&per_page=10" % since)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": UA}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [{"title": x["full_name"], "url": x["html_url"],
             "stars": x["stargazers_count"],
             "desc": (x.get("description") or "")[:110]}
            for x in data.get("items", [])]


def collect_radar(days=7):
    """复用本仓库 collect workflow 产出的 data/*.json，不额外联网。"""
    if not DATA.exists():
        return []
    cutoff = (now().date() - timedelta(days=days)).isoformat()
    merged = {}
    for path in sorted(DATA.glob("*.json")):
        if path.stem < cutoff:
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for title, t in (doc.get("topics") or {}).items():
            cur = merged.setdefault(title, {"count": 0, "url": t.get("url", ""),
                                            "platforms": []})
            cur["count"] += t.get("count", 0)
            for p in t.get("platforms", []):
                if p not in cur["platforms"]:
                    cur["platforms"].append(p)
    rows = [{"title": k, "count": v["count"], "url": v["url"],
             "platforms": len(v["platforms"])} for k, v in merged.items()]
    rows.sort(key=lambda x: -x["count"])
    return rows[:20]


# ---------------------------------------------------------------- 往期去重
# 已发布条目索引：data/digest_seen.json，随 docs/ 一起提交。
# 每期生成时把往期已出现过的条目剔出正文，收进可展开的折叠区，
# 只保留首次发布那一期，避免同一批旧通知每周重复出现。

SEEN_PATH = DATA / "digest_seen.json"
SEEN_VERSION = 1

_PUNCT = re.compile(
    r"[\s\u3000，。、；：！？“”‘’（）《》〈〉【】「」『』·—…\-_,.;:!?()\[\]<>\"'/\\|+=*&%$#@~`^]+")


def norm_url(url):
    """URL 指纹：去协议、锚点、查询串、末尾斜杠，统一小写与 www。"""
    u = (url or "").strip()
    if not u:
        return ""
    u = re.split(r"[#?]", u)[0]
    u = re.sub(r"^https?://", "", u, flags=re.I).rstrip("/").lower()
    return re.sub(r"^www\.", "", u)


def norm_title(title):
    """标题指纹：去空白与标点，便于跨站转载的同一标题也能对上。"""
    return _PUNCT.sub("", title or "").lower()


def item_keys(it):
    """条目指纹列表。URL 有路径时以 URL 为准；只指向站点首页的链接不稳定，
    改用归一化标题；标题过短（如「招生简章」）不参与标题比对，避免误杀。"""
    keys = []
    u = norm_url(it.get("url"))
    if u and "/" in u:
        keys.append("u:" + u)
    t = norm_title(it.get("title"))
    if len(t) >= 8 and not t.isdigit():
        keys.append("t:" + t)
    return keys


def load_seen():
    try:
        doc = json.loads(SEEN_PATH.read_text(encoding="utf-8"))
        return doc.get("items") or {}
    except Exception:
        return {}


def save_seen(seen, today):
    DATA.mkdir(parents=True, exist_ok=True)
    doc = {"updated": today, "version": SEEN_VERSION,
           "items": dict(sorted(seen.items()))}
    SEEN_PATH.write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                         encoding="utf-8")


def _remember(seen, title, url, date):
    n = 0
    for k in item_keys({"title": title, "url": url}):
        if k not in seen:
            seen[k] = {"t": (title or "").strip()[:140], "d": date, "u": url or ""}
            n += 1
    return n


def backfill_seen(seen, before):
    """首次启用去重时，从 docs/digest-YYYYMMDD.md 往期快照补录已发布条目，
    这样不必手工准备历史数据。before 为本期日期，当天及以后的快照跳过。"""
    added = 0
    for path in sorted(DOCS.glob("digest-*.md")):
        m = re.search(r"(\d{8})", path.stem)
        if not m:
            continue
        s = m.group(1)
        d = "%s-%s-%s" % (s[:4], s[4:6], s[6:])
        if d >= before:
            continue
        text = path.read_text(encoding="utf-8")
        for title, url in re.findall(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", text):
            added += _remember(seen, title, url, d)
        # 「四、社会热点」是纯文本行，没有链接，单独补录标题
        tail = text.split("## 四、", 1)
        if len(tail) == 2:
            for title in re.findall(r"^- (.+?) ｜ 上榜 \d+ 次", tail[1], re.M):
                added += _remember(seen, title, "", d)
    return added


def drop_known(items, seen, used):
    """把往期已发布、或本期已收录过的条目分出来。

    返回 (kept, dropped)；dropped 的副本带 _first（首次发布期号日期）。
    used 是本期已收录指纹集合，用来顺手做当期内部去重。
    """
    kept, dropped = [], []
    for it in items:
        ks = item_keys(it)
        hit = next((k for k in ks if k in seen), None)
        if hit is None:
            hit = next((k for k in ks if k in used), None)
        if hit:
            it = dict(it)
            it["_first"] = (seen.get(hit) or {}).get("d", "")
            dropped.append(it)
        else:
            kept.append(it)
            used.update(ks)
    return kept, dropped


def apply_dedup(ctx, seen):
    """按板块过滤往期条目，新条目登记进 seen；统计写进 ctx['dedup']。"""
    used = set()
    stat = {"dropped": 0, "new": 0}
    today = ctx["date"]

    # 一、中职 · 职教高考（时间节点提醒由过滤后的条目派生，天然同步）
    for s in ctx["sites"]:
        s["items"], s["old"] = drop_known(s["items"], seen, used)
        stat["dropped"] += len(s["old"])
        for it in s["items"]:
            stat["new"] += _remember(seen, it["title"], it["url"], today)

    # 二、新闻联播：按「日期页」整节去重（时间窗与上期重叠时不再重复列出）
    for d in ctx["xwlb"]:
        k = "u:" + norm_url(d["url"])
        if k in seen:
            d["old"] = True
            stat["dropped"] += len(d["items"])
        elif d["items"]:
            seen[k] = {"t": d["date"], "d": today, "u": d["url"]}
            stat["new"] += 1

    # 三、GitHub：同一仓库再次上榜不再出现
    ctx["github"], ctx["github_old"] = drop_known(ctx["github"], seen, used)
    stat["dropped"] += len(ctx["github_old"])
    for g in ctx["github"]:
        stat["new"] += _remember(seen, g["title"], g["url"], today)

    # 四、社会热点：按标题去重（雷达数据本身无稳定链接）
    ctx["radar"], ctx["radar_old"] = drop_known(ctx["radar"], seen, used)
    stat["dropped"] += len(ctx["radar_old"])
    for r in ctx["radar"]:
        stat["new"] += _remember(seen, r["title"], r.get("url", ""), today)

    ctx["dedup"] = stat
    return seen


def fold(rows, label):
    """折叠区：rows 为 (标题, 链接, 首次发布日期) 三元组。"""
    p = ['<details class="old"><summary>%s</summary><ul>' % esc(label)]
    for t, u, d in rows:
        title = ('<a href="%s" target="_blank" rel="noopener">%s</a>'
                 % (esc(u), esc(t))) if u else esc(t)
        p.append('<li>%s<span class="date">首次 %s</span></li>'
                 % (title, esc(d or "未记录")))
    p.append('</ul></details>')
    return "".join(p)


def render_html(ctx):
    p = []
    p.append('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">')
    p.append('<meta name="viewport" content="width=device-width,initial-scale=1">')
    p.append('<title>热点信息差 · %s</title><style>%s</style>%s%s</head><body>%s<div class="wrap">'
             % (esc(ctx["date"]), CSS, site_nav.head_css(), archive.head_css(),
                site_nav.nav_html("digest")))
    p.append('<header><h1>热点信息差</h1><div class="dateline">第 %s 期 · %s — %s · 每周五更新</div></header>'
             % (esc(ctx["issue"]), esc(ctx["start"]), esc(ctx["date"])))

    ok = sum(1 for s in ctx["sites"] if not s["error"])
    dd = ctx.get("dedup") or {"dropped": 0, "new": 0}
    p.append('<div class="status"><strong>本期采集状态</strong>：政务/招生站点 %d/%d 可用；'
             '新闻联播 %d/%d 天取到。%s失败源只标注、不影响其余内容。</div>'
             % (ok, len(ctx["sites"]),
                sum(1 for d in ctx["xwlb"] if d["items"]), len(ctx["xwlb"]),
                ("往期已发布 %d 条已折叠，本期新增 %d 条。" % (dd["dropped"], dd["new"]))
                if dd["dropped"] else ""))

    p.append('<h2>本周时间节点提醒</h2>')
    if ctx["nodes"]:
        p.append('<ul>')
        for n in ctx["nodes"]:
            p.append('<li><a href="%s" target="_blank" rel="noopener">%s</a>'
                     '<span class="tag">%s</span></li>'
                     % (esc(n["url"]), esc(n["title"]), esc(n["tag"])))
        p.append('</ul>')
    else:
        p.append('<div class="empty">本期各站点未检出带报名 / 考试 / 录取等节点词的条目。</div>')

    p.append('<h2>一、中职 · 职教高考信息</h2>')
    for s in ctx["sites"]:
        p.append('<h3><a href="%s" target="_blank" rel="noopener">%s</a></h3>'
                 % (esc(s["url"]), esc(s["name"])))
        if s["error"]:
            p.append('<div class="empty">未取到：%s</div>' % esc(s["error"]))
        elif not s["items"] and not s["old"]:
            p.append('<div class="empty">本周无中职相关新信息。</div>')
        elif not s["items"]:
            p.append('<div class="empty">本期无新增（往期已发布 %d 条，已折叠在下方）。</div>'
                     % len(s["old"]))
        else:
            p.append('<ul>')
            for it in s["items"]:
                p.append('<li><a href="%s" target="_blank" rel="noopener">%s</a>'
                         '<span class="date">%s</span><span class="tag">%s</span></li>'
                         % (esc(it["url"]), esc(it["title"]),
                            esc(it["date"] or "日期未标注"), esc(it["tag"])))
            p.append('</ul>')
        if s["old"]:
            p.append(fold([(it["title"], it["url"], it.get("_first", ""))
                           for it in s["old"]],
                          "往期已发布 %d 条（已折叠）" % len(s["old"])))

    p.append('<h2>二、新闻联播（本周逐日）</h2>')
    old_days = [d for d in ctx["xwlb"] if d.get("old")]
    for d in ctx["xwlb"]:
        if d.get("old"):
            continue
        p.append('<h3><a href="%s" target="_blank" rel="noopener">%s</a></h3>'
                 % (esc(d["url"]), esc(d["date"])))
        if d["items"]:
            p.append('<ul>' + ''.join('<li>%s</li>' % esc(t) for t in d["items"]) + '</ul>')
        else:
            p.append('<div class="empty">%s</div>' % esc(d["error"] or "无条目"))
    if old_days:
        p.append('<details class="old"><summary>往期已发布 %d 天（已折叠）</summary><ul>%s</ul></details>'
                 % (len(old_days), ''.join(
                     '<li><a href="%s" target="_blank" rel="noopener">%s</a></li>'
                     % (esc(d["url"]), esc(d["date"])) for d in old_days)))

    p.append('<h2>三、GitHub 本周新建高星项目</h2>')
    if ctx["github"]:
        p.append('<table><tr><th>项目</th><th>星标</th><th>简介</th></tr>')
        for g in ctx["github"]:
            p.append('<tr><td><a href="%s" target="_blank" rel="noopener">%s</a></td>'
                     '<td>%s</td><td>%s</td></tr>'
                     % (esc(g["url"]), esc(g["title"]), g["stars"], esc(g["desc"])))
        p.append('</table>')
    elif ctx.get("github_old"):
        p.append('<div class="empty">本期无新上榜项目。</div>')
    else:
        p.append('<div class="empty">GitHub API 本次未取到（网络或限流），不影响其余内容。</div>')
    if ctx.get("github_old"):
        p.append(fold([(g["title"], g["url"], g.get("_first", ""))
                       for g in ctx["github_old"]],
                      "往期已上榜 %d 个（已折叠）" % len(ctx["github_old"])))

    p.append('<h2>四、社会热点（来自热点雷达）</h2>')
    if ctx["radar"]:
        p.append('<table><tr><th>话题</th><th>上榜次数</th><th>平台数</th></tr>')
        for r in ctx["radar"]:
            title = ('<a href="%s" target="_blank" rel="noopener">%s</a>'
                     % (esc(r["url"]), esc(r["title"]))) if r["url"] else esc(r["title"])
            p.append('<tr><td>%s</td><td>%d</td><td>%d</td></tr>'
                     % (title, r["count"], r["platforms"]))
        p.append('</table>')
    elif ctx.get("radar_old"):
        p.append('<div class="empty">本期无新上榜话题。</div>')
    else:
        p.append('<div class="empty">暂无近 7 天采集数据（需先运行 Hotspot collect workflow）。</div>')
    if ctx.get("radar_old"):
        p.append(fold([(r["title"], r.get("url", ""), r.get("_first", ""))
                       for r in ctx["radar_old"]],
                      "往期已上榜 %d 条（已折叠）" % len(ctx["radar_old"])))

    p.append('<footer>适用对象标签按「职教高考年份 = 中职毕业年份」自动推断，'
             '凡推断结果均标注「预计」，请以官方原文为准。数据源见各节链接。'
             '由 GitHub Actions 于 %s 生成。</footer>' % esc(ctx["generated"]))
    p.append('</div>')
    p.append(archive.widget("digest", ctx["date"]))
    p.append('</body></html>')
    return "\n".join(p)


def render_md(ctx):
    p = ["# 热点信息差 · %s" % ctx["date"], "",
         "> 周期 %s — %s ｜ 采集状态：站点 %d/%d 可用"
         % (ctx["start"], ctx["date"],
            sum(1 for s in ctx["sites"] if not s["error"]),
            len(ctx["sites"])), "",
         "## 本周时间节点提醒", ""]
    if ctx["nodes"]:
        for n in ctx["nodes"]:
            p.append("- [%s](%s) ｜ %s" % (n["title"], n["url"], n["tag"]))
    else:
        p.append("本期未检出带节点词的条目。")
    p += ["", "## 一、中职 · 职教高考信息", ""]
    for s in ctx["sites"]:
        p += ["### [%s](%s)" % (s["name"], s["url"]), ""]
        if s["error"]:
            p.append("未取到：%s" % s["error"])
        elif not s["items"] and not s["old"]:
            p.append("本周无中职相关新信息。")
        elif not s["items"]:
            p.append("本期无新增（往期已发布 %d 条，已折叠在下方）。" % len(s["old"]))
        else:
            for it in s["items"]:
                p.append("- [%s](%s) ｜ %s ｜ %s"
                         % (it["title"], it["url"], it["date"] or "日期未标注", it["tag"]))
        if s["old"]:
            p += ["", "<details><summary>往期已发布 %d 条（已折叠）</summary>" % len(s["old"]), ""]
            p += ["- [%s](%s) ｜ 首次 %s" % (it["title"], it["url"], it.get("_first") or "未记录")
                  for it in s["old"]]
            p += ["", "</details>"]
        p.append("")
    p += ["## 二、新闻联播（本周逐日）", ""]
    old_days = [d for d in ctx["xwlb"] if d.get("old")]
    for d in ctx["xwlb"]:
        if d.get("old"):
            continue
        p += ["### [%s](%s)" % (d["date"], d["url"]), ""]
        p += ["- %s" % t for t in d["items"]] or ["未取到：%s" % (d["error"] or "无条目")]
        p.append("")
    if old_days:
        p += ["<details><summary>往期已发布 %d 天（已折叠）</summary>" % len(old_days), ""]
        p += ["- [%s](%s)" % (d["date"], d["url"]) for d in old_days]
        p += ["", "</details>", ""]
    p += ["## 三、GitHub 本周新建高星项目", ""]
    p += ["- [%s](%s) ｜ %s ★ ｜ %s" % (g["title"], g["url"], g["stars"], g["desc"])
          for g in ctx["github"]] or (
        ["本期无新上榜项目。"] if ctx.get("github_old") else ["GitHub API 本次未取到。"])
    if ctx.get("github_old"):
        p += ["", "<details><summary>往期已上榜 %d 个（已折叠）</summary>" % len(ctx["github_old"]), ""]
        p += ["- [%s](%s) ｜ 首次 %s" % (g["title"], g["url"], g.get("_first") or "未记录")
              for g in ctx["github_old"]]
        p += ["", "</details>"]
    p += ["", "## 四、社会热点", ""]
    p += ["- %s ｜ 上榜 %d 次 ｜ %d 平台" % (r["title"], r["count"], r["platforms"])
          for r in ctx["radar"]] or (
        ["本期无新上榜话题。"] if ctx.get("radar_old") else ["暂无近 7 天采集数据。"])
    if ctx.get("radar_old"):
        p += ["", "<details><summary>往期已上榜 %d 条（已折叠）</summary>" % len(ctx["radar_old"]), ""]
        p += ["- %s ｜ 首次 %s" % (r["title"], r.get("_first") or "未记录")
              for r in ctx["radar_old"]]
        p += ["", "</details>"]
    p += ["", "---", "", "往期归档：archive.html", "",
          "适用对象为按年份自动推断，标注「预计」者请以官方原文为准。", ""]
    return "\n".join(p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只打印统计，不写文件")
    args = ap.parse_args()

    today = now()
    start = (today.date() - timedelta(days=7)).isoformat()
    ctx = {
        "date": today.date().isoformat(),
        "start": start,
        "issue": today.strftime("%Y%U"),
        "generated": today.strftime("%Y-%m-%d %H:%M") + " (UTC+8)",
    }

    print("[1/5] 抓取政务 / 招生站点 ...")
    ctx["sites"] = collect_sites()
    for s in ctx["sites"]:
        print("      %-22s %2d 条 %s" % (s["name"], len(s["items"]), s["error"] or "OK"))

    print("[2/5] 抓取新闻联播 ...")
    ctx["xwlb"] = collect_xwlb()
    print("      %d/%d 天有条目" % (sum(1 for d in ctx["xwlb"] if d["items"]), len(ctx["xwlb"])))

    print("[3/5] GitHub 本周高星项目 ...")
    try:
        ctx["github"] = collect_github()
    except Exception as e:
        print("      跳过：%s" % type(e).__name__)
        ctx["github"] = []
    print("      %d 条" % len(ctx["github"]))

    print("[4/5] 读取热点雷达数据 ...")
    ctx["radar"] = collect_radar()
    print("      %d 条" % len(ctx["radar"]))

    print("[5/5] 按往期去重 ...")
    seen = load_seen()
    if not seen:
        n = backfill_seen(seen, ctx["date"])
        print("      首次启用：从往期快照补录 %d 条已发布记录" % n)
    apply_dedup(ctx, seen)
    print("      往期已发布 %d 条已折叠，本期新增 %d 条"
          % (ctx["dedup"]["dropped"], ctx["dedup"]["new"]))

    nodes = []
    seen_titles = set()
    for s in ctx["sites"]:
        for it in s["items"]:
            if any(k in it["title"] for k in NODE_KEYS) and it["title"] not in seen_titles:
                seen_titles.add(it["title"])
                nodes.append(it)
    ctx["nodes"] = nodes[:12]

    if args.dry:
        print("\n--dry：未写文件。")
        return 0

    DOCS.mkdir(parents=True, exist_ok=True)
    stamp = today.strftime("%Y%m%d")
    snap_html = "digest-%s.html" % stamp
    snap_md = "digest-%s.md" % stamp
    # 把本期快照提前登记进索引，页面内嵌的往期列表才不会缺当期
    archive.refresh(extra=[("digest", snap_html, stamp)])
    html, md = render_html(ctx), render_md(ctx)
    (DOCS / "digest.html").write_text(html, encoding="utf-8")
    (DOCS / "digest.md").write_text(md, encoding="utf-8")
    (DOCS / snap_html).write_text(html, encoding="utf-8")
    (DOCS / snap_md).write_text(md, encoding="utf-8")
    save_seen(seen, ctx["date"])
    print("已生成 docs/digest.html + %s (%.1f KB)，已发布索引 %d 条"
          % (snap_html, len(html.encode("utf-8")) / 1024.0, len(seen)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
