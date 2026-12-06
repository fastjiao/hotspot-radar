# -*- coding: utf-8 -*-
"""事件归并与主题分类。

背景：热榜按「标题字符串」存话题，同一件事被不同媒体写成不同措辞时会被拆成
十几条、各自热度只有 1，最后在排行榜里彻底消失。本模块把话题按事件合并，
让「跨平台报道数」成为真正的热度信号。

只依赖标准库；纯函数，不读写文件，便于单独调试。
"""
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher

# ---------------------------------------------------------------- 分类

# (slug, 显示名, 关键词)。顺序即优先级，先命中者为准。
CATS = (
    ("tech", "科技·AI", (
        "ai", "人工智能", "大模型", "gpt", "openai", "deepseek", "claude", "算力",
        "芯片", "半导体", "光刻", "英伟达", "nvidia", "华为", "苹果", "安卓", "鸿蒙",
        "机器人", "自动驾驶", "量子", "航天", "火箭", "卫星", "6g", "5g", "开源",
        "程序员", "代码", "算法", "显卡", "服务器", "云", "操作系统", "app")),
    ("finance", "财经·市场", (
        "股市", "股票", "a股", "港股", "美股", "纳斯达克", "道指", "基金", "央行",
        "降息", "加息", "汇率", "人民币", "美元", "黄金", "原油", "期货", "楼市",
        "房价", "地产", "财报", "上市公司", "ipo", "债券", "cpi", "通胀", "关税",
        "比特币", "加密", "市值", "营收", "融资", "并购", "裁员", "失业率")),
    ("world", "国际·外交", (
        "特朗普", "拜登", "普京", "泽连斯基", "乌克兰", "俄乌", "以色列", "巴勒斯坦",
        "伊朗", "联合国", "欧盟", "北约", "外交部", "访华", "国事访问", "制裁",
        "峰会", "g20", "apec", "金砖", "白宫", "国会", "参议院", "众议院", "大使")),
    ("sports", "体育", (
        "足球", "篮球", "nba", "cba", "英超", "西甲", "世界杯", "奥运", "亚运",
        "游泳", "田径", "乒乓", "羽毛球", "网球", "电竞", "lpl", "kpl", "夺冠",
        "联赛", "球员", "转会", "赛季")),
    ("ent", "娱乐·文化", (
        "电影", "电视剧", "综艺", "明星", "歌手", "演唱会", "票房", "导演", "演员",
        "热搜", "塌房", "恋情", "官宣", "分手", "结婚", "离婚", "去世", "追星",
        "女团", "男团", "选秀", "动漫", "小说", "游戏", "豆瓣", "盛典", "之夜",
        "红毯", "颁奖", "晚会", "跨年", "尖叫", "星光", "大赏", "巡演", "新歌",
        "专辑", "爱奇艺", "腾讯视频", "优酷", "芒果", "热播", "收官", "开机")),
    ("society", "社会·民生", (
        "教育", "高考", "中考", "职教", "招生", "考试", "学校", "学生", "教师",
        "医疗", "医保", "医院", "养老", "就业", "工资", "社保", "食品安全",
        "交通", "事故", "灾害", "地震", "台风", "天气", "暴雨", "火灾", "警方",
        "诈骗", "判决", "法院", "物业", "快递", "外卖", "招聘", "公积金")),
)
CAT_LABEL = dict((c[0], c[1]) for c in CATS)
CAT_LABEL["other"] = "其他"
CAT_ORDER = ["world", "tech", "finance", "society", "sports", "ent", "other"]

# newsnow 的五个栏目 → 内容分类兜底（比关键词更可靠，来源本身有归类）
COLUMN_CAT = {"china": "society", "tech": "tech", "finance": "finance",
              "world": "world", "sports": "sports"}


def classify(title, columns=()):
    """先按关键词判类，没命中时用来源栏目兜底。

    columns 是该话题所有上榜平台的栏目集合，多数票决定兜底分类；
    这样「华尔街见闻」的财经稿即使不含「股市」也能落到财经。
    """
    t = str(title).lower()
    for slug, _label, kws in CATS:
        for kw in kws:
            if kw in t:
                return slug
    if columns:
        c = Counter(columns).most_common(1)[0][0]
        if c in COLUMN_CAT:
            return COLUMN_CAT[c]
    return "other"


# ---------------------------------------------------------------- 文本规范化

_PUNCT = re.compile(
    r"[\s\u3000-\u303f\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"
    r"!-/:-@\[-`{-~·—…“”‘’]")
_SUFFIX = ("环球市场", "快讯", "直播中", "视频", "组图", "最新消息", "热点",
           "热议", "官方回应", "持续更新", "滚动更新")


def norm(s):
    s = unicodedata.normalize("NFKC", str(s)).lower()
    for w in _SUFFIX:
        s = s.replace(w, "")
    return _PUNCT.sub("", s)


def _is_cjk(ch):
    return "\u4e00" <= ch <= "\u9fff"


def _digest(title):
    """早报/汇总类标题同时讲多件事，参与聚类就会把不相干的事件黏在一起。"""
    t = str(title)
    if "；" in t or ";" in t:
        return True
    if t.count("|") >= 1 and len(t) > 32:
        return True
    return False


# ---------------------------------------------------------------- 事件聚类

MAX_CLUSTER = 40          # 单簇上限，防止链式合并滚雪球
DF_CAP = 90               # 2-gram 出现在超过这么多标题里，视为通用词，不用于配对
WEAK_JAC = 0.12           # 进入候选的最低相似度
STRONG_JAC = 0.45         # 直接判为同一条
LCS_MIN = 4               # 最长公共子串长度阈值（中文 4 字基本是专名或固定搭配）


def build_events(topics, platform_column=None):
    """topics: {标题: {count, platforms, best, first, last, url}}

    返回事件列表，每个事件：
        title    主标题（取最佳榜位那条）
        items    展开后的全部原始标题
        count    总上榜次数
        platforms 覆盖平台名列表
        best     最好榜位
        cat      内容分类 slug
        score    综合热度
    """
    platform_column = platform_column or {}
    titles = [t for t in topics if not _digest(t)]
    digests = [t for t in topics if _digest(t)]
    n = len(titles)
    normed = [norm(t) for t in titles]
    grams = []
    for s in normed:
        grams.append(set(s[i:i + 2] for i in range(len(s) - 1)) if len(s) > 1 else set(s))

    # 倒排索引找候选对，避免 O(n^2) 全量比对
    idx = defaultdict(list)
    for i, gs in enumerate(grams):
        for g in gs:
            idx[g].append(i)
    shared = Counter()
    for g, ids in idx.items():
        if 2 <= len(ids) <= DF_CAP:
            for a in range(len(ids)):
                for b in range(a + 1, len(ids)):
                    shared[(ids[a], ids[b])] += 1

    parent = list(range(n))
    size = [1] * n

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra == rb or size[ra] + size[rb] > MAX_CLUSTER:
            return
        if size[ra] < size[rb]:
            ra, rb = rb, ra
        parent[rb] = ra
        size[ra] += size[rb]

    cats = [classify(t, _cols(t, topics, platform_column)) for t in titles]
    for (a, b), k in shared.items():
        uni = len(grams[a]) + len(grams[b]) - k
        jac = k / float(uni) if uni else 0.0
        if jac < WEAK_JAC:
            continue
        if jac >= STRONG_JAC:
            union(a, b)
            continue
        # 最长公共子串：专名/固定搭配通常指向同一件事。
        # 但「2026」「500亿」这类数字片段、「申遗成功」这类通用短语会误伤，
        # 所以要求：不含数字、且至少占较短标题 35% 的长度、且两条同属一个分类。
        m = SequenceMatcher(None, normed[a], normed[b]).find_longest_match(
            0, len(normed[a]), 0, len(normed[b]))
        piece = normed[a][m.a:m.a + m.size]
        shortest = min(len(normed[a]), len(normed[b]))
        ratio = m.size / float(shortest) if shortest else 0.0
        has_digit = any(ch.isdigit() for ch in piece)
        same_cat = cats[a] == cats[b]
        # 中文标题习惯把主体放在最前面：两条都以同一个 3 字以上中文短语开头，
        # 基本是同一个人/机构/事件，即使分到不同分类也应合并
        # （「黄仁勋…」可能一条被判财经、一条被判国际）。
        leads_both = (m.size >= 3 and all(_is_cjk(ch) for ch in piece)
                      and m.a <= 3 and m.b <= 3)
        if leads_both:
            union(a, b)
            continue
        if m.size >= LCS_MIN and not has_digit and ratio >= 0.35 and same_cat:
            union(a, b)
            continue
        if k >= 2 and m.size >= 3 and jac >= 0.22 and same_cat:
            union(a, b)
            continue
        if jac >= 0.4:
            union(a, b)

    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    # 早报类单独成事件，不与任何东西合并
    for t in digests:
        groups[("digest", t)].append(t)

    events = []
    for key, members in groups.items():
        if key and isinstance(key, tuple):
            member_titles = members
        else:
            member_titles = [titles[i] for i in members]
        rows = []
        for t in member_titles:
            v = topics[t]
            rows.append((t, v))
        rows.sort(key=lambda kv: (kv[1]["best"], -kv[1]["count"]))
        platforms, pids, cols = [], set(), []
        total = 0
        best = 99
        first, last = None, None
        url = ""
        for t, v in rows:
            total += v["count"]
            best = min(best, v["best"])
            for p in v["platforms"]:
                if p not in platforms:
                    platforms.append(p)
            for pid in v.get("pids") or []:
                pids.add(pid)
                if platform_column.get(pid):
                    cols.append(platform_column[pid])
            first = v["first"] if not first or v["first"] < first else first
            last = v["last"] if not last or v["last"] > last else last
            if not url and v.get("url", "").startswith("http"):
                url = v["url"]
        cat = classify(rows[0][0], cols)
        ev = {"title": rows[0][0], "items": [t for t, _ in rows],
              "count": total, "platforms": platforms, "pids": sorted(pids),
              "best": best, "first": first, "last": last, "url": url, "cat": cat}
        ev["score"] = event_score(ev)
        events.append(ev)

    events.sort(key=lambda e: -e["score"])
    return events


def _cols(title, topics, platform_column):
    """取某条话题所有上榜平台的栏目，用于分类兜底。"""
    if not platform_column:
        return ()
    out = []
    for pid in (topics.get(title) or {}).get("pids") or []:
        col = platform_column.get(pid)
        if col:
            out.append(col)
    return out


def event_score(ev):
    """综合热度：跨平台数最重要，其次是持续上榜次数与最好榜位。

    单平台刷屏（同一标题在多个频道反复出现）不该压过真正的多源事件，
    所以 platform 维度权重最高；榜位用 40-best 线性折算。
    """
    np_ = len(ev["platforms"])
    rank_bonus = max(0, 40 - ev["best"])
    return np_ * 6.0 + min(ev["count"], 60) * 1.5 + rank_bonus * 0.6
