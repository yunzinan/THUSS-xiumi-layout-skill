#!/usr/bin/env python3
"""秀米图文自检：读正文数据，按 SKILL.md 的自检清单逐项核对并报告。

数据用 `xiumi_api.py get <ID> --out 草稿.json` 存下的 JSON，或用 --show 现取。核对项：
标题别名、模板残留文字、强调色是否唯一、着重是否“加粗＋主题色、不改字号”、字号
（以 16px 为基准把百分比逐层换算成像素）、图注位置、文末署名三行、文末宣传图。
给了 --manuscript 就逐段比对原稿；给了 --editor（编辑器标签页）再到页面里读渲染后的
计算字号复核一遍；--flow 先把全文的段落和图列出来，供核对章节结构。
核对文字和样式只依赖标准库；--show 和 --editor 另需 bsk。

  python3 check_show.py 草稿.json --manuscript 原稿.md
  python3 check_show.py --show <ID> --session <id> --tab <工作台标签页> --editor <编辑器标签页>

退出码：有“必须处理”（✗）的项为 1，否则 0。“需要判断”（!）的项要人拿主意。
"""
import argparse
import difflib
import json
import math
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # 隔离模式下脚本目录不在 import 路径里
from xiumi_api import cell_keys, walk_comps

BASE = 16.0  # 秀米编辑器画布的默认字号；格级样式和 HTML 里的百分比字号都以它为基准
MUST, WARN = "✗", "!"  # 必须处理 / 需要人判断
# 「清软小研」宣传图的两个版本（校徽 + 就在你身边 + 二维码），按图片地址里的哈希认。
PROMO_KEYS = ("c4df84c2c2ada6a", "6f3238ed2ff2f301bc678c12248d8ce9")
LEFTOVERS = ("点击输入", "点击添加", "输入标题", "输入文字", "这里输入", "此处输入", "请输入标题", "请输入文字", "请替换",
             "示例图", "示例文字", "添加标题", "正文内容", "占位", "Lorem", "TODO", "待补充", "XXX")
TITLE_ALIAS = re.compile(r"^[\s(（\[【]*(?:模板|副本|拷贝|测试|草稿|临时)[｜|：:\s】\]）)]|测试副本|可删除|^[\s(（]*(?:无标题|未命名)")
# 署名行：「文案｜张三」。丨（U+4E28）常被当成分隔线用，标签词中间也可能夹空格（「排 版 | 董 超」）。
SIG_LINE = re.compile(r"^\s*(供\s*稿|文\s*案|撰\s*稿|文\s*编|稿\s*件|作\s*者|编\s*辑|排\s*版|审\s*核|校\s*对|摄\s*影|图\s*片|图\s*文)"
                      r"\s*[|｜丨/／:：]\s*(.*?)\s*$")
FIRST_ROLES, SECOND_ROLES = ("供稿", "文案", "撰稿", "文编", "稿件", "作者"), ("编辑", "排版")
# 图注的明确标记：本账号的习惯是「▲ 某某」放在图下方；括号里带「图/照片/摄」的说明也算。
# 「▼ 某某」是指向下方图片或二维码的指引，不是图注。
CAPTION = re.compile(r"^\s*[▲△]|^\s*(?:图\s*\d|图\s*[:：|｜]|摄影\s*[:：|｜]|图片来源|图片源自)"
                     r"|^\s*[（(][^（）()]*(?:图|照片|摄)[^（）()]*[）)]\s*$")
LINK = re.compile(r"https?://|www\.|\.(?:cn|com|org|net)\b", re.I)  # 链接本来就有颜色，不按“着色未加粗”算
BOILERPLATE = ("点击蓝字", "关注我们", "长按识别", "清软小研", "就在你身边")  # 模板自带的引导语，不算原稿缺失
ROOT_PX = {"xx-small": 9, "x-small": 10, "small": 13, "medium": 16, "large": 18, "x-large": 24, "xx-large": 32}
CLEAR = (0, 0, 0, 0)  # color: transparent，模板里用来撑高度的隐形文字
IMG_LINE = re.compile(r"^!\[.*\]\(.*\)$|<img\b", re.I)


# ---- 样式换算 ----

def parse_style(text):
    out = {}
    for part in text.split(";"):
        if ":" in part:
            key, value = part.split(":", 1)
            out[key.strip().lower()] = value.strip()
    return out


def font_size(value, parent):
    """把一条 font-size 声明换算成像素；百分比、em 都是相对上级。不认识的写法按不变处理。"""
    v = value.strip().lower()
    m = re.fullmatch(r"([\d.]+)\s*(px|pt|%|em|rem|ex)?", v)
    if m:
        n, unit = float(m.group(1)), m.group(2) or "px"
        if unit == "%":
            return parent * n / 100
        if unit in ("em", "rem"):
            return (BASE if unit == "rem" else parent) * n
        if unit == "pt":
            return n * 4 / 3
        if unit == "ex":
            return parent * n * 0.5
        return n
    if v in ROOT_PX:
        return float(ROOT_PX[v])
    if v == "smaller":
        return parent * 0.83
    if v == "larger":
        return parent * 1.2
    m = re.fullmatch(r"calc\(\s*([\d.]+)%\s*([+-])\s*([\d.]+)px\s*\)", v)
    if m:
        return parent * float(m.group(1)) / 100 + (1 if m.group(2) == "+" else -1) * float(m.group(3))
    return parent


def font_weight(value, parent):
    v = value.strip().lower()
    if v == "bold":
        return 700
    if v == "bolder":
        return min(parent + 300, 900)
    if v == "lighter":
        return max(parent - 300, 100)
    if v == "normal":
        return 400
    return int(v) if v.isdigit() else parent


def parse_color(value):
    """颜色写成 (r, g, b)；透明返回 CLEAR；解析不了返回 None（沿用上级）。"""
    v = value.strip().lower()
    if v == "transparent":
        return CLEAR
    if v in ("inherit", "initial", "unset", "currentcolor", ""):
        return None
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", v)
    if m:
        h = m.group(1)
        return tuple(int(h[i:i + 2], 16) for i in range(0, 6, 2)) if len(h) == 6 else tuple(int(c * 2, 16) for c in h)
    m = re.fullmatch(r"rgba?\(([^)]*)\)", v)
    if m:
        parts = re.split(r"[\s,/]+", m.group(1).strip())
        if len(parts) >= 3:
            rgb = tuple(min(255, max(0, round(float(p)))) for p in parts[:3])
            return rgb if len(parts) < 4 or float(parts[3]) >= 0.05 else CLEAR
    names = {"black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0), "gray": (128, 128, 128), "grey": (128, 128, 128),
             "orange": (255, 165, 0), "yellow": (255, 255, 0), "green": (0, 128, 0), "blue": (0, 0, 255), "purple": (128, 0, 128),
             "pink": (255, 192, 203), "gold": (255, 215, 0)}
    return names.get(v)


def chromatic(color):
    """有彩度的颜色；黑、灰、白、透明都算无彩。"""
    return color is not None and len(color) == 3 and max(color) - min(color) >= 30


def plain(color):
    """黑或深灰的普通正文色。"""
    return color is None or (len(color) == 3 and max(color) - min(color) < 30 and max(color) < 200)


def css(color):
    if color is None:
        return "默认黑"
    return "透明" if len(color) == 4 else "rgb(%d, %d, %d)" % color


def dist(a, b):
    return math.dist(a, b)


# ---- 读正文流 ----

class El:
    __slots__ = ("tag", "style", "src", "children", "parent")

    def __init__(self, tag, attrs, parent):
        self.tag, self.style, self.src, self.parent = tag, parse_style(attrs.get("style") or ""), attrs.get("src"), parent
        self.children = []


class Tree(HTMLParser):
    """把文本格的 HTML 解析成简单的元素树；没配对的结束标签直接忽略。"""
    VOID = {"br", "img", "hr", "input", "meta", "link", "source", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = El("root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        el = El(tag, dict(attrs), self.cur)
        self.cur.children.append(el)
        if tag not in self.VOID:
            self.cur = el

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(El(tag, dict(attrs), self.cur))

    def handle_endtag(self, tag):
        el, hops = self.cur, 0
        while el is not self.root and el.tag != tag:
            el, hops = el.parent, hops + 1
        if el is not self.root and hops <= 3:
            self.cur = el.parent

    def handle_data(self, data):
        self.cur.children.append(data)


class Run:
    """一段同样式的文字：size 是换算后的像素字号，color 是 (r, g, b)。"""
    __slots__ = ("text", "size", "weight", "color")

    def __init__(self, text, size, weight, color):
        self.text, self.size, self.weight, self.color = text, size, weight, color

    @property
    def bold(self):
        return self.weight >= 600


class Block:
    """正文流里的一段文字（一个 <p>）或一张图，按出现顺序排列。"""
    kind = "text"

    def __init__(self, path, align=None, src=None):
        self.path, self.align, self.src, self.runs = path, align, src, []
        if src:
            self.kind = "image"
        self.rendered = None  # 渲染复核时页面上对应的计算字号
        self.page = None  # 渲染复核时页面上这一段的 {fs, col, em}

    @property
    def text(self):
        return "".join(r.text for r in self.runs)

    @property
    def norm(self):
        return norm(self.text)

    @property
    def size(self):
        """这段的主体字号：按字数取众数。"""
        return mode([(len(r.text.strip()), r.size) for r in self.runs if r.text.strip()])


def norm(text):
    return re.sub(r"[\s\u200b\u200c\u200d\ufeff]+", "", text)


def meaningful(text):
    """去掉空白后还有字母、数字或汉字；表情、标点单独成段时不算文字。"""
    return bool(re.search(r"\w", text))


def squish(text, limit=40):
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit] + "…"


def mode(pairs):
    """[(字数, 值)] 按字数加权取众数；并列时取较大的值。"""
    if not pairs:
        return None
    weight = Counter()
    for n, value in pairs:
        weight[value] += n
    return max(weight, key=lambda v: (weight[v], v))


def styled(el, state):
    size, weight, color, align = state
    s = el.style
    if "font-size" in s:
        size = font_size(s["font-size"], size)
    if "font-weight" in s:
        weight = font_weight(s["font-weight"], weight)
    if el.tag in ("strong", "b"):
        weight = max(weight, 700)
    if "color" in s:
        color = parse_color(s["color"]) or color
    if "text-align" in s:
        align = s["text-align"]
    return size, weight, color, align


def read_cell(html, start, path, out):
    """把一个文本格拆成段落（<p>）和图，按出现顺序追加到 out。"""
    parser = Tree()
    parser.feed(html)
    parser.close()
    paras = []

    def visit(el, state, para):
        state = styled(el, state)
        if el.tag == "p":
            para = Block(path, align=state[3])
            paras.append(para)
        for child in el.children:
            if isinstance(child, str):
                if child.strip():
                    if para is None:  # 不在 <p> 里的文字单独成段
                        para = Block(path, align=state[3])
                        paras.append(para)
                    para.runs.append(Run(child, *state[:3]))
            elif child.tag == "img":
                paras.append(Block(path, src=child.src or ""))
            else:
                visit(child, state, para)

    visit(parser.root, start, None)
    out.extend(b for b in paras if b.kind == "image" or b.norm)


def build_flow(data):
    """全文的段落和图，按阅读顺序排成正文流。"""
    flow = []
    for node, path, _ in walk_comps(data):
        comp_align = ((node.get("_comp") or {}).get("style") or {}).get("textAlign")
        for key in cell_keys(node):
            cell = node[key] or {}
            if cell.get("type") == "image" and cell.get("src"):
                flow.append(Block(f"{path}.{key}", src=cell["src"]))
            elif cell.get("type") == "text" and cell.get("text"):
                st = cell.get("style") or {}
                start = (font_size(st["fontSize"], BASE) if st.get("fontSize") else BASE,
                         font_weight(st["fontWeight"], 400) if st.get("fontWeight") else 400,
                         parse_color(st["color"]) if st.get("color") else None,
                         st.get("textAlign") or comp_align)
                read_cell(cell["text"], start, f"{path}.{key}", flow)
    return flow


# ---- 核对 ----

class Checker:
    def __init__(self, data, flow):
        self.title = str(data.get("title") or "")
        self.flow = flow
        self.texts = [b for b in flow if b.kind == "text"]
        self.items = []  # (级别, 结论, 细节行)
        self.theme = None
        self.page_notes = []  # 渲染复核的结论，排在最后
        common = os.path.commonprefix([b.path for b in flow] or [""])
        self.prefix = common[: common.rfind(".") + 1]  # 位置只显示各段路径不同的后半截

    def add(self, level, summary, details=()):
        self.items.append((level, summary, list(details)))

    def where(self, block):
        return block.path[len(self.prefix):].lstrip(".") or block.path

    def samples(self, blocks, limit=6):
        return [f"    {self.where(b)}  {self.hint(b)}" for b in blocks[:limit]]

    def hint(self, block):
        size = f"{block.size:g}px" if block.size else ""
        return f"{size}  「{squish(block.text, 32)}」".strip()

    def run(self, leftovers):
        self.check_title()
        self.check_body()
        self.check_leftovers(leftovers)
        self.check_colors()
        self.check_emphasis()
        self.check_sizes()
        self.check_captions()
        self.check_signature()
        self.check_promo()
        self.items.extend(self.page_notes)
        return self

    def attach(self, items):
        """把页面上读到的段落（[{n, fs, col, em}]）按文字对回数据里的段落，字号以页面为准。"""
        def note(level, summary, details=()):
            self.page_notes.append((level, summary, list(details)))

        by_norm = {}
        for item in items:
            by_norm.setdefault(item["n"], item)
        matched = 0
        for b in self.texts:
            item = by_norm.get(b.norm[:60])
            if item:
                b.page, b.rendered = item, item["fs"]
                matched += 1
        total = len(self.texts)
        if matched * 2 < total:
            note(WARN, f"渲染复核不可靠：正文 {total} 段里只有 {matched} 段在页面上按文字对上了")
            return
        off = [b for b in self.texts if b.rendered and b.size is not None and abs(b.rendered - b.size) >= 0.25]
        if off:
            note(WARN, f"按 16px 基准换算的字号与页面计算字号不一致 {len(off)} 段（以页面为准；模板样式表里设了字号）",
                 [f"    {self.where(b)}  换算 {b.size:.1f}px，页面 {b.rendered:g}px  「{squish(b.text, 28)}」" for b in off[:6]])
        else:
            note("✓", f"渲染复核：{matched} 段在页面上的计算字号与按 16px 基准换算的一致")
        # 模板样式表可能给文字设了数据里看不到的颜色。只有“有没有彩色”或彩色本身变了才值得报，
        # 黑与深灰的差别不影响着色核对。
        tinted = []
        for b in self.texts:
            first = next((r for r in b.runs if meaningful(r.text)), None)
            page_color = tuple(b.page["col"]) if b.page and b.page.get("col") else None
            if first is None or page_color is None:
                continue
            mine = first.color if first.color is not None and len(first.color) == 3 else None
            if chromatic(page_color) != chromatic(mine) or (chromatic(page_color) and chromatic(mine) and dist(page_color, mine) >= 60):
                tinted.append(f"    {self.where(b)}  数据里是 {css(first.color)}，页面上是 {css(page_color)}  「{squish(b.text, 24)}」")
        if tinted:
            note(WARN, f"模板样式表改了文字颜色，数据里看不出来 {len(tinted)} 段（这些段的着色核对以页面为准）", tinted[:6])

        changed = []
        for b in self.texts:
            if not b.page:
                continue
            changed += [f"    {self.where(b)}  段落 {b.rendered:g}px，着重 {e['fs']:g}px：「{e['t'][:20]}」"
                        for e in b.page["em"] if abs(e["fs"] - b.rendered) >= 0.25]
        note(MUST if changed else "✓", f"页面上的着重字号：{len(changed)} 处与所在段落不一致", changed[:8])

    def check_title(self):
        if not self.title.strip():
            self.add(MUST, "标题是空的")
        elif TITLE_ALIAS.search(self.title):
            self.add(MUST, f"标题还是别名或测试名：「{self.title}」")
        else:
            self.add("✓", f"标题：{self.title}")

    def check_body(self):
        chars = sum(len(b.norm) for b in self.texts)
        images = sum(1 for b in self.flow if b.kind == "image")
        self.add("·", f"正文 {len(self.texts)} 段、{chars} 字、{images} 张图；加粗短段（标题候选）{self.heading_count()} 段")
        if chars < 20:
            self.add(MUST, "正文几乎是空的")

    def heading_count(self):
        return sum(1 for b in self.texts if 0 < len(b.norm) <= 30 and all(r.bold for r in b.runs if r.text.strip()))

    def check_leftovers(self, extra):
        hits = []
        for b in self.texts:
            for word in LEFTOVERS + tuple(extra):
                if word in b.text:
                    hits.append(f"    {self.where(b)}  「{squish(b.text, 40)}」  含“{word}”")
                    break
        if hits:
            self.add(MUST, f"疑似模板残留文字 {len(hits)} 处", hits)
        else:
            self.add("✓", "模板残留文字：未发现")

    def check_colors(self):
        weight = Counter()
        for b in self.texts:
            for r in b.runs:
                if chromatic(r.color):
                    weight[r.color] += len(r.text.strip())
        if not weight:
            self.add("✓", "强调色：全篇没有彩色文字")
            return
        self.theme = max(weight, key=lambda v: (weight[v], -sum(v)))
        near, other = [], []
        for color, n in weight.most_common():
            if color == self.theme:
                continue
            line = f"    {css(color)}  {n} 字"
            (near if dist(color, self.theme) < 60 else other).append(line)
        self.add("✓" if not near else MUST,
                 f"强调色：主题色 {css(self.theme)}（{weight[self.theme]} 字）" + ("，没有并存的其他彩色文字" if not near and not other else ""),
                 near and ["  与主题色并存的近似色："] + near)
        if other:
            self.add(WARN, "主题色之外的其他彩色文字（判断是组件原生配色还是该统一的强调色）", ["  其他彩色："] + other)

    def body_cells(self):
        """正文格：整格可见文字不少于 60 字，着重规则只在这里核对。"""
        chars = Counter()
        for b in self.texts:
            chars[b.path] += len(b.norm)
        return {p for p, n in chars.items() if n >= 60}

    def check_emphasis(self):
        """着重规则只管正文格：必须是“加粗＋彩色”。整行加粗的短段是文内小标题，另算。"""
        cells = self.body_cells()
        chars, bold_chars, color_chars = Counter(), Counter(), Counter()
        for b in self.texts:
            for r in b.runs:
                n = len(r.text.strip()) if meaningful(r.text) else 0
                chars[b.path] += n
                bold_chars[b.path] += n if r.bold else 0
                color_chars[b.path] += n if chromatic(r.color) else 0
        # 整格都着色（或都加粗）的文字块是版式，不按短语规则逐处核对
        colored = {p for p in cells if chars[p] and color_chars[p] * 10 >= chars[p] * 9}
        bolded = {p for p in cells if chars[p] and bold_chars[p] * 10 >= chars[p] * 9}
        for title, group in (("整格着色、没有加粗的正文格", colored - bolded), ("整格加粗的正文格", bolded - colored)):
            picked = [b for b in self.texts if b.path in group]
            if picked:
                self.add(WARN, f"{title} {len(group)} 格（版式选择，不按“加粗＋主题色”逐处核对）", self.samples(picked, 3))
        no_color, no_bold, whole_color, whole_bold = [], [], [], []
        for b in self.texts:
            if b.path not in cells or b.path in colored or b.path in bolded or not b.norm:
                continue
            runs = [(len(r.text.strip()), r) for r in b.runs if meaningful(r.text)]
            n = sum(k for k, _ in runs)
            if not n:
                continue
            bold_n = sum(k for k, r in runs if r.bold)
            color_n = sum(k for k, r in runs if chromatic(r.color))
            if bold_n * 10 >= n * 9 and not color_n:
                if n > 30:
                    whole_bold.append(b)
                continue
            if color_n * 10 >= n * 9 and n >= 20:
                whole_color.append(b)
                continue
            for k, r in runs:
                if LINK.search(r.text):
                    continue
                if r.bold and plain(r.color):
                    no_color.append(f"    {self.where(b)}  「{squish(b.text, 36)}」  加粗未着色：{squish(r.text, 16)}")
                elif chromatic(r.color) and not r.bold:
                    no_bold.append(f"    {self.where(b)}  「{squish(b.text, 36)}」  着色未加粗：{squish(r.text, 16)}")
        if no_color:
            self.add(MUST, f"加粗但没有用主题色 {len(no_color)} 处", no_color[:8])
        if no_bold:
            self.add(MUST, f"用了主题色但没有加粗 {len(no_bold)} 处", no_bold[:8])
        if whole_color:
            self.add(WARN, f"整段着色、没有加粗 {len(whole_color)} 段（着色即着重，应加粗并收窄到短语）", self.samples(whole_color))
        if whole_bold:
            self.add(WARN, f"整段加粗的长段 {len(whole_bold)} 段", self.samples(whole_bold))
        if not (no_color or no_bold or whole_color or whole_bold):
            self.add("✓", "着重：正文格里都是“加粗＋彩色”，没有整段着重")
        # 着重不能改变字号：同一段里加粗的部分要与不加粗的部分同字号
        changed = []
        for b in self.texts:
            base = mode([(len(r.text.strip()), round(r.size, 1)) for r in b.runs if r.text.strip() and not r.bold])
            bold_sizes = {(round(r.size, 1), squish(r.text, 16)) for r in b.runs
                          if r.text.strip() and r.bold and base is not None and abs(r.size - base) >= 0.25}
            changed += [f"    {self.where(b)}  段落 {base:g}px，着重 {s:g}px：「{t}」" for s, t in sorted(bold_sizes)]
        if changed:
            self.add(MUST, f"着重改变了字号 {len(changed)} 处", changed[:8])
        else:
            self.add("✓", "着重字号：与所在段落一致")

    def check_sizes(self):
        """正文基准字号，以及与它不一致的长段落。渲染复核后以页面上的计算字号为准。"""
        def size_of(b):
            return b.rendered if b.rendered else b.size

        long_blocks = [b for b in self.texts if len(b.norm) >= 30]
        if not long_blocks:
            self.add("·", "字号：没有 30 字以上的段落，不设正文基准")
            return
        body = mode([(len(b.norm), round(size_of(b), 1)) for b in long_blocks])
        odd = [b for b in long_blocks if abs(size_of(b) - body) >= 0.25]
        basis = "页面计算字号" if any(b.rendered for b in long_blocks) else "按 16px 基准换算"
        summary = f"正文基准字号 {body:g}px（{basis}，{len(long_blocks) - len(odd)}/{len(long_blocks)} 个长段落一致）"
        if odd:
            self.add(MUST, summary + "；这些长段落与基准不一致（模板残留的相对字号，或导语与正文不统一）：", self.samples(odd, 8))
        else:
            self.add("✓", summary)
        if not any(b.rendered for b in long_blocks):
            fractions = Counter()
            for b in self.texts:
                for r in b.runs:
                    n = len(r.text.strip())
                    if n and abs(r.size - round(r.size)) > 0.05:
                        fractions[(round(r.size, 2), squish(r.text, 18))] += n
            if fractions:
                self.add(WARN, "换算后不是整数像素的字号（相对字号层层叠加的迹象，到页面上读计算字号确认）",
                         [f"    {s}px  「{t}」  {n} 字" for (s, t), n in fractions.most_common(6)])

    def is_caption(self, block):
        return not SIG_LINE.match(block.text) and bool(CAPTION.search(block.text))

    def check_captions(self):
        """图注必须紧贴所属图片的下方。上一段是图注不一定是“在上方”：它紧跟在另一张图后面时，是那张图的图注。"""
        flow = self.flow
        above, below = [], 0
        for i, b in enumerate(flow):
            if b.kind != "image":
                continue
            before = next((k for k in range(i - 1, -1, -1) if flow[k].kind == "text"), None)
            after = next((k for k in range(i + 1, len(flow)) if flow[k].kind == "text"), None)
            if before is not None and self.is_caption(flow[before]) and not (before > 0 and flow[before - 1].kind == "image"):
                above.append(f"    第 {i + 1} 块是图，紧挨着的上一段「{squish(flow[before].text, 36)}」是图注")
            elif after is not None and self.is_caption(flow[after]):
                below += 1
        if above:
            self.add(MUST, f"图注在图上方 {len(above)} 处（应移到对应图片下方）", above)
        self.add("✓" if not above else WARN,
                 f"图注：{below} 处紧贴图片下方" if below else "图注：没有带标记的图注段落（▲、图 1、摄影 等；多数推送不单独写图注）")

    def check_signature(self):
        lines = [(i, b) for i, b in enumerate(self.flow) if b.kind == "text" and SIG_LINE.match(b.text)]
        if not lines:
            self.add(MUST, "没找到署名（应有 供稿｜/编辑｜/审核｜ 三行）")
            return
        last = lines[-1][0]
        group = [b for i, b in lines if i >= last - 6]
        roles = [re.sub(r"\s+", "", SIG_LINE.match(b.text).group(1)) for b in group]
        ok = len(group) == 3 and roles[0] in FIRST_ROLES and roles[1] in SECOND_ROLES and roles[2] == "审核"
        shown = "、".join(roles)
        self.add("✓" if ok else MUST, f"署名三行：{shown}" + ("" if ok else "（应为 供稿类、编辑类、审核 各一行，按此顺序）"),
                 [] if ok else [f"    「{squish(b.text, 40)}」" for b in group])
        off = [b for b in group if b.align != "right"]
        if off:
            self.add(MUST, f"署名没有右对齐 {len(off)} 行（现在是 {off[0].align or '默认左对齐'}）", self.samples(off))
        else:
            self.add("✓", "署名右对齐")
        bad_label, bad_name = [], []
        for b in group:
            # 标签词只指「文案」「编辑」「审核」这些角色名；分隔线和姓名的样式随签名组件，不在此限。
            cut = b.text.index(next(c for c in b.text if c in "|｜丨/／:："))
            pos, label, name = 0, [], []
            for r in b.runs:
                (label if pos < cut else name).append(r)
                pos += len(r.text)
            label = [r for r in label if r.text.strip()]
            # 模板样式表可能给标签词设了数据里看不到的颜色：做过渲染复核时以页面为准
            page_color = tuple(b.page["col"]) if b.page and b.page.get("col") else None
            if not all(r.bold for r in label) or not all(chromatic(page_color if r.color is None and page_color else r.color) for r in label):
                bad_label.append(f"    「{squish(b.text, 36)}」  标签词没有同时加粗＋主题色")
            if any(r.bold or chromatic(r.color) for r in name if r.text.strip()):
                bad_name.append(f"    「{squish(b.text, 36)}」  姓名加粗或着色了")
        if bad_label:
            self.add(MUST, f"署名标签词样式不对 {len(bad_label)} 行", bad_label)
        if bad_name:
            self.add(WARN, f"署名姓名应是黑色不加粗，有 {len(bad_name)} 行不符", bad_name)
        if not bad_label and not bad_name:
            self.add("✓", "署名样式：标签词加粗＋主题色，姓名未加粗未着色")

    def check_promo(self):
        tail = self.flow[-1] if self.flow else None
        if tail is not None and tail.kind == "image" and any(k in tail.src for k in PROMO_KEYS):
            self.add("✓", "文末宣传图：在署名之后")
        else:
            what = "正文是空的" if tail is None else f"最后一块是{('图 ' + tail.src[-30:]) if tail.kind == 'image' else '文字「' + squish(tail.text, 30) + '」'}"
            self.add(MUST, f"文末缺「清软小研」宣传图（{what}）")

    def compare(self, paragraphs, image_refs):
        """逐段比对原稿。原稿里的编辑说明、图位提示不是正文，所以“找不到”只列出来，由人逐条判断。"""
        show = self.texts
        joined = "".join(b.norm for b in show)
        title = norm(self.title)
        sigs = {(re.sub(r"\s+", "", m.group(1)), re.sub(r"[\s、]", "", m.group(2)))
                for b in show for m in [SIG_LINE.match(b.text)] if m}

        def key_of(line):
            m = SIG_LINE.match(line)
            return None if not m else (re.sub(r"\s+", "", m.group(1)), re.sub(r"[\s、]", "", m.group(2)))

        same, in_title, differ, missing = 0, 0, [], []
        for p in paragraphs:
            n = norm(p)
            key = key_of(p)
            if n == title:
                in_title += 1
            elif n in joined or (key and key in sigs):
                same += 1
                continue
            else:
                ratio, hit = 0.0, None
                for b in show:
                    if abs(len(b.norm) - len(n)) <= max(24, len(n) // 2):
                        r = difflib.SequenceMatcher(None, n, b.norm, autojunk=False).ratio()
                        if r > ratio:
                            ratio, hit = r, b
                (differ if ratio >= 0.8 else missing).append((p, hit))
        found = f"原稿 {len(paragraphs)} 段：{same} 段与正文逐字一致" + (f"，{in_title} 段是标题" if in_title else "")
        long_missing = [p for p, _ in missing if len(norm(p)) >= 15]
        if long_missing:
            self.add(MUST, found + f"；这些较长的段落正文里没有，是漏段还是编辑说明要逐条确认", [f"    「{squish(p, 50)}」" for p in long_missing[:12]])
        if len(missing) > len(long_missing):
            self.add(WARN, f"原稿里另有 {len(missing) - len(long_missing)} 个短行正文里没有（多为小标题、字段名或编辑说明）",
                     [f"    「{squish(p, 40)}」" for p, _ in missing if len(norm(p)) < 15][:12])
        if differ:
            details = []
            for p, hit in differ[:12]:
                details.append(f"    原稿「{squish(p, 34)}」")
                details.append(f"      正文「{squish(hit.text, 34)}」  {self.where(hit)}")
            self.add(MUST, found + f"；{len(differ)} 段与正文有出入", details)
        if not missing and not differ:
            self.add("✓", found)
        # 反向：正文里有、原稿里没有的句子（旧模板残留会在这里露出来）。上面已按“有出入”列过的段不再重复。
        source = "".join(norm(p) for p in paragraphs)
        shown = {id(hit) for _, hit in differ}
        extra = []
        for b in show:
            if len(b.norm) < 4 or id(b) in shown or SIG_LINE.match(b.text) or any(w in b.text for w in BOILERPLATE):
                continue
            if b.norm in source:
                continue
            rest = [s for s in re.split(r"(?<=[。！？!?；;])", b.text) if len(norm(s)) >= 4 and norm(s) not in source]
            if rest:
                extra.append(f"    {self.where(b)}  「{squish(''.join(rest), 50)}」")
        if extra:
            self.add(WARN, f"正文里有、原稿里没有的句子 {len(extra)} 段（旧模板残留或后加的内容，逐条核对）", extra[:12])
        else:
            self.add("✓", "正文里没有原稿之外的句子")
        if image_refs:
            images = sum(1 for b in self.flow if b.kind == "image")
            self.add(WARN if images < image_refs else "✓", f"配图：原稿提到 {image_refs} 处，正文里有 {images} 张图")


# ---- 渲染复核 ----

RENDER_JS = r"""
(() => {
  const own = (p) => {
    const walker = document.createTreeWalker(p, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = walker.nextNode())) { if (n.textContent.trim()) return n.parentElement; }
    return p;
  };
  const rgb = (c) => { const m = c.match(/[\d.]+/g) || []; return m.length >= 3 ? [Math.round(+m[0]), Math.round(+m[1]), Math.round(+m[2])] : null; };
  const out = [];
  for (const p of document.querySelectorAll('.tn-cell-inst p')) {
    const t = p.textContent.replace(/\s+/g, ' ').trim();
    if (!t) continue;
    const cs = getComputedStyle(own(p));
    const em = [];
    for (const e of p.querySelectorAll('strong, b')) {
      const et = e.textContent.replace(/\s+/g, ' ').trim();
      if (et) { const ecs = getComputedStyle(e); em.push({ t: et.slice(0, 40), fs: parseFloat(ecs.fontSize), fw: parseInt(ecs.fontWeight) || 400 }); }
    }
    out.push({ n: t.replace(/\s+/g, '').slice(0, 60), fs: parseFloat(cs.fontSize), fw: parseInt(cs.fontWeight) || 400, col: rgb(cs.color), em });
  }
  return out;
})()
"""


def fetch_rendered(session, editor):
    """到编辑器标签页里读每个段落和其中着重部分的计算字号、颜色。需要 bsk。"""
    from xiumi_api import Xiumi, XiumiError, bsk  # 需要 bsk，用到时才导入
    # 编辑器页没有工作台顶栏，改用顶栏「保存」按钮当每次 evaluate 都要成立的页面事实
    payload = bsk(["cooperate", "sync", "--session", session, "--tab-id", editor, "--json", "--max-tokens", "1500"])
    button = re.search(r'(@e\d+) button "\s*保存\s*"', (payload.get("observation") or {}).get("text") or "")
    if not button:
        raise XiumiError(f"标签页 {editor} 不是秀米图文编辑器（页面上没有顶栏「保存」按钮）")
    page = Xiumi(session, editor, context=payload.get("context_id"), fact=[{"target": button.group(1), "field": "exists", "equals": True}])
    return page.eval("return " + RENDER_JS.strip()) or []  # return 后面不能换行，否则会被当成空的 return


# ---- 原稿 ----

def load_manuscript(path):
    """读原稿（txt / md / docx），返回 (段落列表, 图片引用数)。"""
    if path.lower().endswith(".docx"):
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        tag = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        lines = ["".join(t.text or "" for t in p.iter(tag + "t")) for p in root.iter(tag + "p")]
    else:
        with open(path, "rb") as f:
            raw = f.read()
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("原稿不是 UTF-8 也不是 GB18030 编码")
        lines = text.splitlines()
    paragraphs, images = [], 0
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if IMG_LINE.search(s):
            images += 1
            continue
        s = re.sub(r"^#{1,6}\s+|^>\s?|^(?:[-*+]|\d+[.、)])\s+", "", s)  # Markdown 的标题、引用、列表标记
        s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s).replace("**", "").replace("__", "").replace("`", "")
        s = re.sub(r"(?<!\w)\*([^*]+)\*", r"\1", s)
        if s.strip():
            paragraphs.append(s.strip())
    return paragraphs, images


# ---- 输出 ----

def print_flow(checker):
    print("正文流（块号 | 字号 粗 彩 对齐 | 文字 | 位置）：")
    for i, b in enumerate(checker.flow, 1):
        if b.kind == "image":
            print(f"  #{i:<3} 图  {b.src[-40:]}  {checker.where(b)}")
        else:
            size = f"{b.size:g}px" if b.size else "  ?  "
            mark = ("粗" if all(r.bold for r in b.runs if r.text.strip()) and any(r.bold for r in b.runs) else "  ") + \
                   ("彩" if any(chromatic(r.color) for r in b.runs) else "  ")
            print(f"  #{i:<3} {size} {mark} {b.align or '':<6}  {squish(b.text, 60)}  {checker.where(b)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="秀米图文自检")
    parser.add_argument("data", nargs="?", help="xiumi_api.py get 存下的草稿 JSON")
    parser.add_argument("--show", type=int, help="图文 ID：现取草稿（需 --session --tab）")
    parser.add_argument("--session", help="bsk 会话 ID")
    parser.add_argument("--tab", help="停在秀米工作台的标签页 ID（--show 用）")
    parser.add_argument("--editor", help="编辑器标签页 ID：到页面里读渲染后的计算字号复核（需 --session）")
    parser.add_argument("--manuscript", help="原稿文件（txt / md / docx），逐段比对")
    parser.add_argument("--leftover", action="append", default=[], help="额外要查的残留文字，可重复")
    parser.add_argument("--flow", action="store_true", help="先打印全文的段落和图")
    args = parser.parse_args(argv)
    try:
        if args.show:
            if not (args.session and args.tab):
                parser.error("--show 需要 --session 和 --tab")
            from xiumi_api import Xiumi
            _, data = Xiumi(args.session, args.tab).draft(args.show)
        elif args.data:
            with open(args.data, encoding="utf-8") as f:
                data = json.load(f)
        else:
            parser.error("给一个草稿 JSON，或用 --show <图文ID>")
        if args.editor and not args.session:
            parser.error("--editor 需要 --session")
        checker = Checker(data, build_flow(data))
        if args.flow:
            print_flow(checker)
        if args.editor:
            checker.attach(fetch_rendered(args.session, args.editor))
        checker.run([w for w in args.leftover if w.strip()])
        if args.manuscript:
            paragraphs, images = load_manuscript(args.manuscript)
            checker.compare(paragraphs, images)
    except Exception as e:  # 数据形状不合预期、文件读不了、bsk 出错：给出定位信息，不打印整段调用栈
        print(f"失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(f"图文：{checker.title or '（无标题）'}")
    for level, summary, details in checker.items:
        print(f"{level} {summary}")
        for line in details:
            print(line)
    must = sum(1 for level, _, _ in checker.items if level == MUST)
    warn = sum(1 for level, _, _ in checker.items if level == WARN)
    print(f"结论：必须处理 {must} 项，需要判断 {warn} 项。")
    return 1 if must else 0


if __name__ == "__main__":
    sys.exit(main())
