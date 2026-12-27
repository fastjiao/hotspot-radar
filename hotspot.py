# -*- coding: utf-8 -*-
"""
每周社会热点雷达 - 零第三方依赖版

只使用 Python 标准库（urllib / sqlite3 / html），无需 pip 安装任何东西。
用法：
    python hotspot.py collect          抓取一次热榜并写入本地数据库
    python hotspot.py report           生成最近 7 天的 HTML 周报
    python hotspot.py report --days 3  生成最近 3 天的报告
    python hotspot.py status           查看数据量与磁盘占用

数据、日志、报告全部保存在本脚本所在目录，不会写入 C 盘。
兼容 Python 3.8+。
"""
import argparse
import html
import json
import shutil
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = Path(__file__).resolve().parent
DATA_DIR = BASE / "data"
REPORT_DIR = BASE / "reports"
DB_PATH = DATA_DIR / "hotspot.db"
LOG_PATH = DATA_DIR / "run.log"
CONFIG_PATH = BASE / "config.json"

# 数据源：TrendRadar 默认的 newsnow 公共热榜接口
API_BASE = "https://newsnow.busiyi.world/api/s"
RETENTION_DAYS = 120          # 自动清理 120 天前的数据，控制磁盘占用
REQUEST_INTERVAL = 0.6        # 每个平台之间的间隔（秒），礼貌抓取
REQUEST_TIMEOUT = 15
TOP_N = 60                    # 周报展示的热度前 N 个话题
DAILY_NEW_N = 8               # 每天展示的新上榜话题数

PLATFORMS = [
    ("toutiao", "今日头条", "toutiao.com"),
    ("baidu", "百度热搜", "baidu.com"),
    ("wallstreetcn-hot", "华尔街见闻", "wallstreetcn.com"),
    ("thepaper", "澎湃新闻", "thepaper.cn"),
    ("bilibili-hot-search", "B站热搜", "bilibili.com"),
    ("cls-hot", "财联社", "cls.cn"),
    ("ifeng", "凤凰网", "ifeng.com"),
    ("tieba", "贴吧", "baidu.com"),
    ("weibo", "微博", "weibo.com"),
    ("douyin", "抖音", "douyin.com"),
    ("zhihu", "知乎", "zhihu.com"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Cache-Control": "no-cache",
}


def default_config():
    return {
        "collect_times": ["09:00", "13:00", "20:00"],
        "report_time": "20:30",
        "top_n": TOP_N,
        "retention_days": RETENTION_DAYS,
        "request_interval": REQUEST_INTERVAL,
        "platforms": [{"id": p[0], "name": p[1], "domain": p[2], "enabled": True}
                      for p in PLATFORMS],
    }


def load_config():
    """配置来自 config.json（控制台可编辑）；缺失或损坏时回退到内置默认值。"""
    cfg = default_config()
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return cfg
        for k in ("collect_times", "report_time", "top_n",
                  "retention_days", "request_interval"):
            if k in raw:
                cfg[k] = raw[k]
        if isinstance(raw.get("platforms"), list) and raw["platforms"]:
            cfg["platforms"] = raw["platforms"]
    except Exception:
        pass
    return cfg


SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    platform TEXT NOT NULL,
    rank INTEGER NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_snapshots_ts ON snapshots(ts);
CREATE INDEX IF NOT EXISTS idx_snapshots_title ON snapshots(title);
CREATE TABLE IF NOT EXISTS runs (
    ts TEXT PRIMARY KEY,
    items INTEGER NOT NULL,
    ok_platforms INTEGER NOT NULL,
    failed_platforms INTEGER NOT NULL
);
"""

STYLE = """
<style>
:root{
 --paper:#faf8f3;--card:#fffefb;--ink:#1b1a17;--ink-2:#3a3630;--muted:#6f6a60;
 --line:#e6dfd2;--rule:#c9bfab;--accent:#b23a24;--accent-2:#8d2c1a;
 --tint:#f2ece0;--hover:#f4efe4;--ok:#2c6b4c;
 --r-sm:6px;--r-md:10px;--r-lg:14px;
 --sh-sm:0 1px 2px rgba(27,26,23,.05);
 --sh-md:0 4px 14px -6px rgba(27,26,23,.18);
 --sans:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
 --serif:Georgia,"Songti SC","STSong","Noto Serif SC","SimSun",serif;
 --nav-h:52px;--bar-h:0px;
}
*{box-sizing:border-box}
body{margin:0;padding:0 22px 64px;background:var(--paper);color:var(--ink);
 font:14px/1.75 var(--sans);-webkit-font-smoothing:antialiased;
 display:grid;grid-template-columns:minmax(210px,260px) minmax(0,1fr);gap:34px;align-items:start}
body > .wb-nav{grid-column:1 / -1;width:auto;margin-left:0}
body > .wrap{grid-column:2;min-width:0}
body > .wb-sidebar{grid-column:1;grid-row:2;position:sticky;top:76px}
a,a:visited{color:inherit;text-decoration:none}
a:hover{color:var(--accent)}
.pcard li a,.row .t a,.focus h3 a,.ev-title a{text-decoration:none}

/* ---------- 报头 ---------- */
.masthead{display:flex;align-items:flex-end;justify-content:space-between;gap:24px;flex-wrap:wrap;
 margin-top:32px;padding:18px 0 14px;border-top:4px double var(--ink);border-bottom:1px solid var(--rule)}
.kicker{margin:0 0 8px;font-size:10px;letter-spacing:.32em;color:var(--accent);text-transform:uppercase}
.masthead h1{margin:0;font-family:var(--serif);font-size:42px;line-height:1.1;letter-spacing:.02em;font-weight:400}
.issue{text-align:right;font-size:12px;color:var(--muted);line-height:1.9}
.issue b{display:block;font-size:15px;color:var(--ink);font-weight:500;letter-spacing:.02em}
.summary{margin:18px 0 0;max-width:70ch;font-size:15px;line-height:1.85;color:var(--ink-2)}
.summary b{color:var(--accent);font-weight:500}

/* ---------- 概览数字 ---------- */
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));
 margin:22px 0 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
.stat{padding:12px 16px;border-right:1px solid var(--line)}
.stat:last-child{border-right:none}
.stat b{display:block;font-family:var(--serif);font-size:28px;font-weight:400;line-height:1.2}
.stat span{font-size:11px;letter-spacing:.1em;color:var(--muted)}

/* ---------- 吸顶工具条 ---------- */
.toolbar{position:sticky;top:calc(var(--nav-h) + 1px);z-index:30;display:flex;align-items:center;gap:10px;
 flex-wrap:wrap;margin:20px -22px 0;padding:10px 22px;background:rgba(250,248,243,.94);
 backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.toolbar .field{display:flex;align-items:center;gap:8px}
.toolbar input[type=search]{width:190px;padding:7px 11px;font:13px var(--sans);color:var(--ink);
 background:var(--card);border:1px solid var(--line);border-radius:var(--r-sm);outline:none}
.toolbar input[type=search]:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(178,58,36,.08)}
.toolbar select{max-width:190px;padding:7px 9px;font:13px var(--sans);color:var(--ink);
 background:var(--card);border:1px solid var(--line);border-radius:var(--r-sm);outline:none}
.chips{display:flex;gap:6px;flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;
 padding-bottom:2px;flex:1 1 160px;min-width:90px}
.chips::-webkit-scrollbar{display:none}
.chip{padding:5px 11px;font-size:12.5px;color:var(--ink-2);background:transparent;
 border:1px solid var(--line);border-radius:999px;cursor:pointer;transition:.15s ease;white-space:nowrap}
.chip:hover{background:var(--hover);border-color:var(--rule)}
.chip[aria-pressed=true]{background:var(--ink);color:var(--paper);border-color:var(--ink)}
.chip .n{opacity:.55;margin-left:5px;font-size:11px}
.count{margin-left:auto;font-size:12px;color:var(--muted);white-space:nowrap}
.count b{color:var(--ink);font-weight:500}

/* ---------- 区块标题 ---------- */
section{margin-top:34px;scroll-margin-top:calc(var(--nav-h) + 152px)}
body > .wb-sidebar{max-height:calc(100vh - 96px);overflow:auto;padding-right:4px;scrollbar-width:thin}
.sec-head{display:flex;align-items:baseline;justify-content:space-between;gap:16px;
 padding-bottom:8px;border-bottom:1px solid var(--ink)}
.sec-head h2{margin:0;font-family:var(--serif);font-size:23px;font-weight:400;letter-spacing:.04em}
.sec-head .en{font-style:italic;font-size:11px;letter-spacing:.16em;color:var(--muted);margin-left:10px}
.sec-head .hint{font-size:11.5px;color:var(--muted);text-align:right}
.sec-head .hint .oldtoggle{display:inline-flex;align-items:center;gap:4px;margin-left:8px;
 cursor:pointer;user-select:none;color:var(--ink-2)}
.oldtoggle input{margin:0;accent-color:var(--accent);cursor:pointer;vertical-align:-1px}
.lede{margin:12px 0 16px;font-size:12.5px;color:var(--muted);line-height:1.8}

/* ---------- 焦点卡片 ---------- */
.focus{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0;
 border-top:1px solid var(--line);border-left:1px solid var(--line)}
.focus article{display:flex;flex-direction:column;padding:18px 20px 20px;
 border-right:1px solid var(--line);border-bottom:1px solid var(--line);min-width:0}
.focus h3{flex:1 0 auto}
.focus .no{font-size:10.5px;letter-spacing:.2em;color:var(--accent);margin-bottom:8px}
.focus h3{margin:0 0 8px;font-family:var(--serif);font-size:19px;line-height:1.45;font-weight:400}
.focus h3 a:hover{color:var(--accent)}
.focus .meta{font-size:11.5px;color:var(--muted);line-height:1.7}
.focus .meta b{color:var(--ink);font-weight:500}

/* ---------- 事件列表 ---------- */
.event{border-bottom:1px solid var(--line);padding:11px 2px}
.event:first-child{border-top:none}
.ev-main{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 14px;align-items:baseline}
.ev-title{font-family:var(--serif);font-size:17px;line-height:1.5;font-weight:400}
.ev-title .cat{margin-right:8px;font-family:var(--sans);font-size:10.5px;letter-spacing:.08em;
 color:var(--accent);vertical-align:.12em}
.ev-meta{font-size:11.5px;color:var(--muted);white-space:nowrap}
.ev-meta b{color:var(--ink);font-weight:500}
.ev-sub{margin-top:5px;font-size:11.5px;color:var(--muted)}
details.more{margin-top:6px}
details.more summary{font-size:11.5px;color:var(--muted);cursor:pointer;list-style:none;display:inline-flex;gap:5px}
details.more summary::-webkit-details-marker{display:none}
details.more summary:before{content:"+";color:var(--accent);font-weight:500}
details.more[open] summary:before{content:"−"}
details.more ul{margin:8px 0 0;padding:0 0 0 16px;list-style:none;border-left:1px solid var(--line)}
details.more li{font-size:12.5px;line-height:1.9;color:var(--ink-2)}
details.more li .pl{font-size:10.5px;color:var(--muted);margin-left:6px}
.more-btn{display:block;margin:18px auto 0;padding:8px 22px;font:12.5px var(--sans);color:var(--ink);
 background:var(--card);border:1px solid var(--rule);border-radius:999px;cursor:pointer}
.more-btn:hover{background:var(--hover)}

/* ---------- 信息流 ---------- */
.stream{border-top:1px solid var(--ink)}
.row{display:grid;grid-template-columns:minmax(0,1fr) 132px 54px 44px;gap:12px;
 align-items:center;padding:6px 4px;border-bottom:1px solid var(--line);transition:background .12s}
.row:hover{background:var(--hover)}
.row .t{font-size:13.5px;line-height:1.5;min-width:0}
.row .t a{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row .plats{display:flex;gap:4px;flex-wrap:nowrap;overflow:hidden;justify-content:flex-end}
.badge{font-size:10px;padding:1px 6px;color:var(--ink-2);background:var(--tint);
 border:1px solid var(--line);border-radius:999px;white-space:nowrap}
.row .c{font-size:11.5px;color:var(--muted);text-align:right;font-variant-numeric:tabular-nums}
.row .b{font-size:11.5px;color:var(--muted);text-align:right;font-variant-numeric:tabular-nums}
.row[data-old="1"]{opacity:.72}
.oldtag{display:inline-block;margin-right:6px;padding:0 5px;font-size:10px;line-height:1.5;
 color:var(--muted);background:var(--tint);border:1px solid var(--line);border-radius:3px;
 vertical-align:.08em;white-space:nowrap}
.row .cat-dot{display:inline-block;width:5px;height:5px;border-radius:50%;margin-right:7px;
 vertical-align:.22em;background:var(--rule)}
.row[data-cat=tech] .cat-dot{background:#4a6fa5}
.row[data-cat=finance] .cat-dot{background:#8a6d3b}
.row[data-cat=world] .cat-dot{background:#8d4b3f}
.row[data-cat=society] .cat-dot{background:#4f6b52}
.row[data-cat=sports] .cat-dot{background:#5b5f8a}
.row[data-cat=ent] .cat-dot{background:#a8577a}

/* ---------- 平台视图 ---------- */
.pgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(248px,1fr));gap:14px}
.pcard{background:var(--card);border:1px solid var(--line);border-radius:var(--r-md);
 padding:14px 15px;box-shadow:var(--sh-sm);transition:.18s ease}
.pcard:hover{box-shadow:var(--sh-md);transform:translateY(-2px)}
.pcard h4{margin:0 0 2px;font-family:var(--serif);font-size:15px;font-weight:400;letter-spacing:.02em}
.pcard .col{font-size:10.5px;letter-spacing:.08em;color:var(--muted)}
.pcard ol{margin:9px 0 0;padding-left:16px;font-size:12px;line-height:1.75;color:var(--ink-2)}
.pcard li{margin-bottom:3px}
.pcard li a{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pcard .nm{float:right;font-size:11px;color:var(--muted);font-variant-numeric:tabular-nums}

/* ---------- 平台复选框面板 ---------- */
.psel{position:relative}
.ptrig{padding:7px 10px;font:13px var(--sans);color:var(--ink);background:var(--card);
 border:1px solid var(--line);border-radius:var(--r-sm);cursor:pointer;white-space:nowrap;
 transition:.15s ease}
.ptrig:hover{border-color:var(--rule)}
.ptrig.on{border-color:var(--accent);color:var(--accent)}
.ppanel{position:absolute;top:calc(100% + 6px);left:0;z-index:40;width:min(560px,84vw);
 background:var(--card);border:1px solid var(--rule);border-radius:var(--r-md);
 box-shadow:0 14px 30px -14px rgba(27,26,23,.32);padding:10px 12px 12px}
.ppanel[hidden]{display:none}
.phead{display:flex;align-items:center;gap:10px;padding-bottom:8px;margin-bottom:4px;
 border-bottom:1px solid var(--line)}
.phead .pt{font-size:11px;letter-spacing:.1em;color:var(--muted);margin-right:auto}
.plnk{font:11.5px var(--sans);color:var(--ink-2);background:none;border:none;cursor:pointer;
 padding:2px 3px;text-decoration:underline;text-underline-offset:3px}
.plnk:hover{color:var(--accent)}
.pbody{display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:0 16px;
 max-height:min(58vh,420px);overflow:auto;overscroll-behavior:contain}
.pcol{min-width:0}
.pch{font-size:10.5px;letter-spacing:.08em;color:var(--accent);margin:9px 0 3px}
.pitem{display:flex;align-items:center;gap:7px;padding:3px 4px;font-size:12.5px;
 color:var(--ink-2);border-radius:4px;cursor:pointer;user-select:none}
.pitem:hover{background:var(--hover)}
.pitem input{margin:0;accent-color:var(--accent);cursor:pointer}
.pname{flex:1 1 auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pnum{font-size:10.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.pitem:has(input:not(:checked)){color:var(--muted);opacity:.55}

/* ---------- 条目补充说明（GitHub 仓库说明） ---------- */
.row .xd,.pcard li .xd{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;
 overflow:hidden;font-size:11px;line-height:1.55;color:var(--muted)}
.row .xd{margin-top:1px}
.row .xd em,.pcard li .xd em{font-style:normal;color:var(--ink-2);white-space:nowrap}
.pcard li .xd{margin:-1px 0 4px}

/* ---------- 页脚 / 空态 ---------- */
.empty{padding:22px 0;color:var(--muted);font-size:13px}
.foot{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-top:52px;
 padding-top:14px;border-top:3px double var(--ink);font-size:11px;letter-spacing:.04em;color:var(--muted)}
.health{margin:14px 0 0;padding:9px 13px;font-size:12px;color:#7a3b16;
 background:#fbeee6;border:1px solid #f0d3c4;border-radius:var(--r-sm)}
.hidden{display:none!important}

@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.masthead,.stats,.summary{animation:rise .5s ease both}
.summary{animation-delay:.07s}.stats{animation-delay:.14s}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}

@media(max-width:1120px){
 .row{grid-template-columns:1fr 104px 46px}
 .row .c{display:none}
}
@media(max-width:900px){
 body{display:block;padding:0 18px 52px}
 .toolbar .field:first-child{flex:1 1 100%}
 .toolbar input[type=search]{width:100%}
 .toolbar{row-gap:8px}
 body > .wrap{width:100%}
 body > .wb-sidebar{position:static;margin-top:44px}
 .toolbar{margin:0 -18px;padding:10px 18px}
 .masthead h1{font-size:34px}
 .issue{text-align:left}
}
@media(max-width:1020px){
 .focus{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:760px){
 .focus{grid-template-columns:1fr}
 .chip{padding:4px 9px;font-size:12px}
 .chip .n{display:none}
 .toolbar{gap:8px}
 .pcard{min-width:0}
}
@media(max-width:640px){
 .masthead h1{font-size:28px}
 .focus article{border-right:none}
 .row{grid-template-columns:1fr auto;row-gap:2px}
 .row .plats{grid-column:1/-1;justify-content:flex-start}
 .row .b{display:none}
 .toolbar input[type=search]{width:100%}
}
@media print{body{background:#fff}.toolbar,.more-btn{display:none}}
</style>
"""


def log(msg):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 512 * 1024:
            lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-1500:]
            LOG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH))
    con.executescript(SCHEMA)
    con.commit()
    return con


def safe_url(url, domain=""):
    """链接白名单校验。

    早先只接受「平台主域及其子域」，是因为那时只对接了 11 个热榜；
    现在源扩展到 47 个，很多源给的是自家短链或第三方转载地址，
    按白名单一律丢弃会让大半条目失去链接。改为：
      · 协议必须是 http/https；
      · 主机名必须像正常公网域名（含点、非 localhost、非内网地址）；
      · 命中平台主域时优先（在 fetch 里体现）。
    """
    if not url:
        return False
    try:
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("http", "https"):
            return False
        host = (p.hostname or "").lower()
        if not host or "." not in host:
            return False
        if host in ("localhost",) or host.startswith(("127.", "10.", "192.168.", "169.254.")):
            return False
        if host.startswith("172."):
            second = host.split(".")[1]
            if second.isdigit() and 16 <= int(second) <= 31:
                return False
        if domain:
            d = domain.lower().lstrip("www.")
            if host == d or host.endswith("." + d):
                return True
        return True
    except Exception:
        return False


def fetch(platform_id, domain):
    url = "%s?id=%s&latest" % (API_BASE, urllib.parse.quote(platform_id))
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        raw = resp.read(2 * 1024 * 1024)
    data = json.loads(raw.decode("utf-8", "replace"))
    if data.get("status") not in ("success", "cache"):
        raise ValueError("status=%s" % data.get("status"))
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError("items 字段不是列表")
    out = []
    for idx, it in enumerate(items[:50], 1):
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or it.get("id") or "").strip()
        if not title:
            continue
        link = str(it.get("url") or it.get("mobileUrl") or "").strip()
        if not safe_url(link, domain):
            link = ""
        out.append((idx, title[:300], link[:1000]))
    return out


def collect():
    cfg = load_config()
    con = connect()
    now = datetime.now().astimezone()
    ts = now.isoformat(timespec="seconds")
    day = now.strftime("%Y-%m-%d")
    rows = []
    ok = 0
    failed = []
    active = [p for p in cfg["platforms"] if p.get("enabled", True)]
    log("开始采集 %s（启用 %d 个平台）" % (ts, len(active)))
    for p in active:
        pid, name, domain = p["id"], p["name"], p["domain"]
        try:
            items = fetch(pid, domain)
            rows.extend((ts, day, name, rank, title, url)
                        for rank, title, url in items)
            ok += 1
            log("  %s: %d 条" % (name, len(items)))
        except Exception as e:
            failed.append(name)
            log("  %s: 失败 %s" % (name, str(e)[:120]))
        time.sleep(float(cfg["request_interval"]))

    if rows:
        con.executemany(
            "INSERT INTO snapshots(ts,day,platform,rank,title,url) VALUES(?,?,?,?,?,?)",
            rows,
        )
    con.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?)",
                (ts, len(rows), ok, len(failed)))
    con.commit()

    cutoff = (now - timedelta(days=int(cfg["retention_days"]))).strftime("%Y-%m-%d")
    cur = con.execute("DELETE FROM snapshots WHERE day < ?", (cutoff,))
    con.execute("DELETE FROM runs WHERE ts < ?", (cutoff,))
    con.commit()
    log("采集完成: %d 条 / 成功 %d 平台 / 失败 %d / 清理旧数据 %d 行" %
        (len(rows), ok, len(failed), cur.rowcount))
    con.close()
    return 0 if ok else 1


def esc(s):
    return html.escape(str(s), quote=True)


def make_link(title, url):
    label = esc(title)
    if url and url.startswith(("http://", "https://")):
        return '<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>' % (esc(url), label)
    return label


def topic_score(t):
    return t["count"] + 3 * (len(t["platforms"]) - 1) + max(0, 11 - t["best"]) * 0.3


def build_report(days=7):
    con = connect()
    now = datetime.now().astimezone()
    start = now - timedelta(days=days)
    since = start.isoformat(timespec="seconds")
    rows = con.execute(
        "SELECT ts,day,platform,rank,title,url FROM snapshots WHERE ts>=? ORDER BY ts,id",
        (since,),
    ).fetchall()
    runs = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(items),0) FROM runs WHERE ts>=?", (since,)
    ).fetchone()
    con.close()

    topics = {}
    for ts, day, platform, rank, title, url in rows:
        t = topics.get(title)
        if t is None:
            t = {"count": 0, "platforms": set(), "best": rank,
                 "first": ts, "last": ts, "url": url, "first_day": day}
            topics[title] = t
        t["count"] += 1
        t["platforms"].add(platform)
        if rank < t["best"]:
            t["best"] = rank
        if ts < t["first"]:
            t["first"] = ts
            t["first_day"] = day
        if ts > t["last"]:
            t["last"] = ts
        if url and not t["url"]:
            t["url"] = url

    ranked = sorted(topics.items(),
                    key=lambda kv: (-topic_score(kv[1]), -kv[1]["count"], kv[0]))
    top_n = max(1, min(200, int(load_config()["top_n"])))
    top = ranked[:top_n]
    plat_counter = Counter(r[2] for r in rows)
    period = "%s ~ %s" % (start.strftime("%Y-%m-%d %H:%M"),
                          now.strftime("%Y-%m-%d %H:%M"))

    parts = [
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>一周社会热点周报</title>', STYLE,
        '</head><body><div class="wrap">',
        '<h1>一周社会热点周报</h1>',
        '<div class="sub">统计周期：%s ｜ 覆盖 %d 个平台 ｜ 生成本地文件，不上传</div>' %
        (esc(period), len(PLATFORMS)),
    ]

    stats = [("采集次数", runs[0]), ("原始条目", len(rows)),
             ("去重话题", len(topics)), ("覆盖平台", len(plat_counter))]
    parts.append('<div class="cards">' + "".join(
        '<div class="card"><b>%s</b><span>%s</span></div>' % (v, k)
        for k, v in stats) + '</div>')

    parts.append('<h2>热度 Top %d</h2>' % min(top_n, len(top)))
    if not top:
        parts.append('<div class="empty">暂无数据。请先运行一次 '
                     '<code>python hotspot.py collect</code>，或等定时任务积累几天数据。</div>')
    else:
        parts.append('<table><thead><tr><th>#</th><th>话题</th><th>出现次数</th>'
                     '<th>上榜平台</th><th>最佳排名</th><th class="hide">首次出现</th>'
                     '</tr></thead><tbody>')
        for i, (title, t) in enumerate(top, 1):
            tags = "".join('<span class="tag">%s</span>' % esc(p)
                           for p in sorted(t["platforms"]))
            parts.append(
                "<tr><td class='num'>%d</td><td>%s</td><td class='num'>%d</td>"
                "<td>%s</td><td class='num'>%d</td><td class='num hide'>%s</td></tr>" %
                (i, make_link(title, t["url"]), t["count"], tags, t["best"],
                 esc(t["first"][:16].replace("T", " "))))
        parts.append('</tbody></table>')

    by_day = defaultdict(list)
    for title, t in topics.items():
        by_day[t["first_day"]].append((title, t))
    if by_day:
        parts.append('<h2>每日新上榜话题</h2>')
        for day in sorted(by_day.keys(), reverse=True):
            parts.append('<div class="day">%s</div><table><tbody>' % esc(day))
            daily = sorted(by_day[day], key=lambda kv: -topic_score(kv[1]))[:DAILY_NEW_N]
            for title, t in daily:
                parts.append(
                    "<tr><td>%s</td><td class='num'>%d 次 / %d 个平台</td></tr>" %
                    (make_link(title, t["url"]), t["count"], len(t["platforms"])))
            parts.append('</tbody></table>')

    if plat_counter:
        parts.append('<h2>平台覆盖</h2><table><thead><tr><th>平台</th>'
                     '<th>采集条目</th><th>占比</th></tr></thead><tbody>')
        total = sum(plat_counter.values())
        for name, cnt in plat_counter.most_common():
            parts.append("<tr><td>%s</td><td class='num'>%d</td>"
                         "<td class='num'>%.1f%%</td></tr>" %
                         (esc(name), cnt, 100.0 * cnt / total))
        parts.append('</tbody></table>')

    parts.append('<div class="foot">数据来源：newsnow 公共热榜接口（与 TrendRadar 同源）'
                 '｜ 全部数据仅保存在本机 D:\\hotspot-radar，不会上传或外发'
                 '｜ 链接已做域名校验，不合规的链接会被隐藏。</div>')
    parts.append('</div></body></html>')

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / ("week-%s.html" % now.strftime("%Y%m%d"))
    out.write_text("".join(parts), encoding="utf-8")
    shutil.copyfile(str(out), str(REPORT_DIR / "latest.html"))
    log("周报已生成: %s（%d 个话题 / %d 条原始记录）" % (out.name, len(topics), len(rows)))
    print("报告路径: %s" % out)
    return out


def status():
    if not DB_PATH.exists():
        print("数据库尚未创建，请先运行: python hotspot.py collect")
        return 0
    con = connect()
    n = con.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
    rng = con.execute("SELECT MIN(ts),MAX(ts) FROM snapshots").fetchone()
    runs = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    con.close()
    print("数据库: %s (%.2f MB)" % (DB_PATH, DB_PATH.stat().st_size / 1048576.0))
    print("快照记录: %d 条 / 采集批次: %d" % (n, runs))
    print("时间范围: %s ~ %s" % (rng[0] or "-", rng[1] or "-"))
    reports = sorted(REPORT_DIR.glob("week-*.html")) if REPORT_DIR.exists() else []
    print("周报文件: %d 份" % len(reports))
    for p in reports[-5:]:
        print("   %s  %.0f KB" % (p.name, p.stat().st_size / 1024.0))
    total = sum(f.stat().st_size for f in BASE.rglob("*") if f.is_file())
    print("程序 + 数据总占用: %.2f MB" % (total / 1048576.0))
    return 0


def main():
    ap = argparse.ArgumentParser(description="每周社会热点雷达（零第三方依赖）")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("collect", help="抓取一次热榜并入库")
    pr = sub.add_parser("report", help="生成周报")
    pr.add_argument("--days", type=int, default=7, help="统计最近 N 天（默认 7）")
    sub.add_parser("status", help="查看数据量与磁盘占用")
    a = ap.parse_args()
    if a.cmd == "collect":
        return collect()
    if a.cmd == "report":
        build_report(a.days)
        return 0
    if a.cmd == "status":
        return status()
    ap.print_help()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("运行异常: %s: %s" % (type(e).__name__, e))
        sys.exit(1)
