#!/usr/bin/env python3
"""秀米数据接口辅助脚本（经已登录的浏览器标签页）。

所有请求都在一个停在秀米工作台的 Agent Window 标签页里发出，调用的是秀米页面自己的
showsManager 服务；登录态由浏览器提供，脚本不经手 cookie。只依赖标准库和 bsk。

  info    <图文ID>                     元信息：标题、保存时间、数据版本指针
  copy    <源ID> --title "…"           转存副本并立即改名，可加 --tag
  outline <图文ID>                     组件大纲：路径 | 组件类型 | 各格内容预览
  get     <图文ID> --out 草稿.json      草稿数据存到本地
  apply   <图文ID> --edits 改动.json     读草稿 → 本地改 → 整包写入 → 读回核对
  remove  <图文ID> --confirm <图文ID>   删除到回收站
  open-editor  <图文ID>                 在会话里新开这篇图文的编辑器并保活，等画布渲染完
  close-editor <图文ID>                 关掉会话里开着这篇图文编辑器的标签页（apply 被拦下后用）
  wait-save <图文ID> --after <保存时间>  等服务器保存时间晚于给定值；编辑器点保存后用它确认

每个命令都要带 --session <bsk 会话 ID> --tab <标签页 ID>，标签页必须不是目标图文的编辑器页。

apply 和 remove 只动本机 copy 转存过的副本：copy 会把新副本记进 ~/.cache/xiumi-layout/copies.json，
apply、remove 先查这份台账。数据里的 copyFromShowId 分不出原稿和副本（副本的副本仍指向最早的模板），
所以不拿它做判断。直接改一篇不是本机转存的图文要显式加 --allow-direct；remove 不提供越过开关。
改动文件是一个 JSON 对象，可选顶层 "title"、"desc"，以及 "ops" 列表：

  {"op": "set_text",  "path": "…", "html": "<p>…</p>", "expect_contains": "旧文字"}
  {"op": "set_image", "path": "…", "src": "//img.xiumi.us/…", "style": {"width": "85%"}}
  {"op": "clone",     "path": "…", "count": 2, "texts": ["<p>副本一</p>", "<p>副本二</p>"]}
  {"op": "delete",    "path": "…"}
  {"op": "insert_image", "after": "…", "like": "…", "src": "//img.xiumi.us/…", "style": {…}}

路径用 outline 打印的原样字符串。style 里值为 null 的键表示删除该样式。
clone 和 insert_image 新建的组件会换新的组件 ID；clone 可用 texts 直接给每个副本写文字。
"""
import argparse
import copy
from datetime import datetime
import json
import os
import random
import re
import string
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # 以隔离模式运行时脚本目录不在 import 路径里
from bsk_keepalive import keepalive

# 编辑器标签页的地址特征，用来在写入前发现“有标签页开着这篇图文”。
EDITOR_URL = re.compile(r"xiumi\.us/studio/v5#/paper/for/(\d+)")
# 脚本依赖的事实：这个标签页确实是已加载的秀米工作台（顶栏有“我的秀米”）。
FACT = [{"target": 'a[href="/#/studio"]', "field": "exists", "equals": True}]
CHUNK = 60000  # 每次 evaluate 传多少字符，避开命令行长度限制
RETRIES, RETRY_WAIT = 4, 2  # 取草稿：编辑器保存过程中数据文件会短暂不可读，隔 2 秒重试
LEDGER = os.path.join(os.path.expanduser("~"), ".cache", "xiumi-layout", "copies.json")  # 本机 copy 转存过的副本
WAIT_RENDER, CLOSE_TRIES = 60, 8  # 编辑器渲染的最长等待（秒）；关标签页时页面还在变化要重试的次数
GET_FAILED = re.compile(r"GET (\S+) 返回 (\d+)")
SKIP_KEYS = {"_comp", "_$raHTML", "_provenance", "$appendix", "authorAppendix", "style", "constraint", "pose"}
CELL_KEY = re.compile(r"^(txt|img)\d+$")
TOKEN = re.compile(r"([^.\[\]]+)|\[(\d+)\]")
ALPHABET = string.ascii_letters + string.digits

PRELUDE = r"""
// 页面保活：被完全遮住的 Agent Window 里，页面会被浏览器冻结，之后所有操作都报
// “A page frame is not responding”；持有 Web Lock 的页面不会被冻结。
if (!window.__bskKeepalive) {
  window.__bskKeepalive = true;
  navigator.locks.request('bsk-keepalive', () => new Promise(() => {})).catch(() => {});
}
const __X = (() => {
  if (location.origin !== 'https://xiumi.us') throw new Error('当前标签页不在秀米站点：' + location.href);
  if (typeof angular !== 'object' || !angular.element(document.body).injector()) throw new Error('当前标签页没有加载秀米工作台：' + location.href);
  const sm = angular.element(document.body).injector().get('showsManager');
  const H = { 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json, text/plain, */*' };
  const getJson = async (url) => {
    const r = await fetch(url, { credentials: 'include', headers: H });
    if (!r.ok) throw new Error('GET ' + url + ' 返回 ' + r.status);
    return r.json();
  };
  const post = async (url, body) => {
    const r = await fetch(url, { method: 'POST', credentials: 'include', headers: Object.assign({ 'Content-Type': 'application/json' }, H), body: JSON.stringify(body) });
    let j = null;
    try { j = await r.json(); } catch (e) {}
    if (!r.ok || (j && j.code !== undefined && j.code > 3)) throw new Error('POST ' + url + ' 返回 ' + r.status + ' ' + JSON.stringify(j).slice(0, 200));
    return j;
  };
  const pick = (m) => m && ({ show_id: m.show_id, title: m.title, type_text: m.type_text, saved_at: m.saved_at, show_data_name: m.show_data_name, release_at: m.release_at, edit_url: m.edit_url });
  // 页面服务被拒绝时给的是响应对象，不是 Error；整理成一行可读文字。
  const why = (e) => e && e.status
    ? 'HTTP ' + e.status + ((e.data && e.data.message) ? ' ' + e.data.message : (e.statusText ? ' ' + e.statusText : ''))
    : String((e && e.message) || e);
  const fail = (e) => ({ failed: true, status: e && e.status, data: e && e.data, message: why(e) });
  // 读取元信息：图文不存在、已删除或不属于当前账号时给出可读原因。
  const show = async (id) => {
    try { return await sm.show(id); }
    catch (e) { throw new Error('读取图文 ' + id + ' 失败：' + why(e) + '（可能已被删除，或不属于当前登录的账号）'); }
  };
  return { sm, show, fail, getJson, post, pick, draft: (m) => getJson(m.editing_show_data_url) };
})();
"""


class XiumiError(Exception):
    """操作失败；message 里已经写明失败在哪一步。"""


class BskError(XiumiError):
    def __init__(self, args, payload):
        # 出错时 bsk 会把整段页面脚本放进命令名，所以 evaluate 只记命令本身
        cmd = " ".join(a[:24] for a in args[:2] if not a.startswith("(async"))
        err = payload.get("error") or {}
        text = str(err.get("text") or payload.get("message") or json.dumps(payload, ensure_ascii=False))
        # text 是「脚本原文 + 出错信息 + 调用栈」：去掉栈帧行，出错信息就是最后一行
        lines = [l for l in text.split("\n") if l.strip() and not l.lstrip().startswith("at ")]
        message = (lines[-1] if lines else text)[:300]
        error = re.search(r"\b[A-Za-z]*Error: ", message)
        if error:  # 出错信息和脚本原文挤在同一行时，只留从 “XXError:” 开始的出错信息
            message = message[error.start():]
        hint = payload.get("hint") or ""
        super().__init__(f"bsk {cmd} 失败：{message}" + (f"\n  提示：{hint}" if hint else ""))


def bsk(args):
    p = subprocess.run(["bsk"] + args, capture_output=True, text=True)
    try:
        payload = json.loads(p.stdout)
    except ValueError:
        payload = {"message": (p.stdout + p.stderr).strip()[:500]}
    if p.returncode != 0 or payload.get("ok") is False:
        raise BskError(args, payload)
    return payload


def lit(value):
    """把 Python 值写成页面脚本里的字面量。"""
    return json.dumps(value, ensure_ascii=False)


def ledger_read():
    try:
        with open(LEDGER, encoding="utf-8") as f:
            entries = json.load(f)
        return entries if isinstance(entries, dict) else {}
    except (OSError, ValueError):
        return {}


def ledger_write(entries):
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    with open(LEDGER, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=1)


def require_copy(show_id, allow_direct=False, deleting=False):
    """apply / remove 只动本机 copy 转存的副本。2026-12-13 有过一次事故：调用方从输出里取错了 ID，
    把一篇真实推送当成副本改了又删。数据里没有可靠的“这是副本”标记，所以用本机台账来认。
    apply 可以用 allow_direct 越过（确认过目标之后）；remove 不给越过。"""
    if str(show_id) in ledger_read():
        return
    where = f"图文 {show_id} 不是本机 copy 转存的副本（台账 {LEDGER} 里没有它）。"
    if deleting:
        raise XiumiError(where + "脚本不删它：删错原稿后，从回收站恢复也回不到原样（创建时间会被重置）。"
                                "确需删除，请人确认后在回收站或图文列表里手动操作。")
    if allow_direct:
        return
    raise XiumiError(where + "排版只在副本上做。确认上面的标题和 ID 就是当次任务指定的那篇后，加 --allow-direct 再写。")


class Xiumi:
    def __init__(self, session, tab, context=None, fact=None):
        """fact 是 evaluate 每次都要成立的事实（默认：工作台顶栏有「我的秀米」）；编辑器页要换成页面里有的控件。"""
        self.session, self.tab, self.ctx = session, tab, context
        self.fact = json.dumps(fact if fact is not None else FACT)

    def context(self):
        # 切换过标签页后旧 context 会失效，所以每次运行都重新拿一次（工作台页很轻）。
        if self.ctx is None:
            payload = bsk(["cooperate", "sync", "--session", self.session, "--tab-id", self.tab, "--json", "--max-tokens", "200"])
            self.ctx = payload.get("context_id")
            if not self.ctx:
                raise BskError(["cooperate", "sync"], payload)
        return self.ctx

    def eval(self, body):
        # 整段包在函数里：页面会保留上次脚本的全局声明，顶层 const 第二次会报重复声明。
        js = "(async () => {\n" + PRELUDE + "\n" + body + "\n})();"
        payload = bsk(["evaluate", js, "--session", self.session, "--tab-id", self.tab, "--context", self.context(),
                       "--expect", self.fact, "--json"])
        value = payload.get("value")
        if isinstance(value, dict) and value.get("failed"):
            raise XiumiError("页面内请求失败：" + json.dumps(value, ensure_ascii=False)[:600])
        return value

    def tabs(self):
        return bsk(["tab", "list", "--session", self.session, "--scope", "all", "--json"]).get("tabs", [])

    def draft(self, show_id):
        """分块取回草稿 JSON，返回 (元信息, 数据对象)。"""
        show = int(show_id)
        for attempt in range(RETRIES):
            try:
                head = self.eval("const info = await __X.show(" + str(show) + ");\n"
                                 "if (!info || !info.show_id) throw new Error('图文不存在: " + str(show) + "');\n"
                                 "window.__xiumiDraft = JSON.stringify(await __X.draft(info));\n"
                                 "return { len: window.__xiumiDraft.length, meta: __X.pick(info) };")
                break
            except XiumiError as e:
                # 编辑器保存进行时（包括自动保存），数据文件接口会返回 400，一两秒后恢复。
                m = GET_FAILED.search(str(e))
                if not m:
                    raise
                if attempt == RETRIES - 1:
                    raise XiumiError(f"读取图文 {show} 的草稿失败：GET {m.group(1)} 返回 {m.group(2)}"
                                     f"（已重试 {RETRIES} 次；若刚在编辑器点了保存，等几秒再运行）") from None
                time.sleep(RETRY_WAIT)
        parts = []
        for off in range(0, head["len"], CHUNK):
            parts.append(self.eval(f"return window.__xiumiDraft.slice({off}, {off + CHUNK});"))
        return head["meta"], json.loads("".join(parts))

    def put(self, show_id, data, base_saved_at):
        """分块把整份数据送进页面，再用页面的 update 整包保存（服务器按保存时间做乐观锁）。
        base_saved_at 是取回这份草稿时的保存时间：期间若有人保存过（例如别的编辑器标签页自动保存），
        在这里就拒绝，不去覆盖对方的内容。"""
        show = int(show_id)
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        self.eval("window.__xiumiPut = '';\nreturn true;")
        for off in range(0, len(raw), CHUNK):
            self.eval("window.__xiumiPut += " + lit(raw[off:off + CHUNK]) + ";\nreturn window.__xiumiPut.length;")
        return self.eval("const data = JSON.parse(window.__xiumiPut);\n"
                         "window.__xiumiPut = '';\n"
                         "const info = await __X.show(" + str(show) + ");\n"
                         "const before = __X.pick(info);\n"
                         "if (String(info.saved_at) !== " + lit(str(base_saved_at)) + ") {\n"
                         "  return { before, failed: true, stage: 'stale', message: '取回草稿后这篇图文被保存过（现在 ' + info.saved_at + '），未写入。确认没有其他标签页开着它，然后重新运行。' };\n"
                         "}\n"
                         "try {\n"
                         "  await __X.sm.update(info, data);\n"
                         "  return { before, after: __X.pick(await __X.show(info.show_id)) };\n"
                         "} catch (e) { return { before, failed: true, error: __X.fail(e) }; }")


# ---- 数据侧：遍历、定位、改动 ----

def walk_comps(node, path="", parent=None, out=None):
    """按固定顺序列出所有组件：(节点, 路径, 所在列表)。顺序与 outline 打印的一致。"""
    if out is None:
        out = []
    if isinstance(node, list):
        for i, x in enumerate(node):
            walk_comps(x, f"{path}[{i}]", node, out)
    elif isinstance(node, dict):
        if isinstance(node.get("_comp"), dict) and node["_comp"].get("tplId"):
            out.append((node, path, parent))
        for k, v in node.items():
            if k not in SKIP_KEYS:
                walk_comps(v, f"{path}.{k}" if path else k, None, out)
    return out


def cell_keys(node):
    return [k for k in node if CELL_KEY.match(k)]


def strip(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(html or ""))).strip()


def describe(node):
    parts = []
    for k in cell_keys(node):
        c = node[k] or {}
        if c.get("type") == "text":
            parts.append(f"{k}:text({strip(c.get('text'))[:46]})")
        elif c.get("type") == "image":
            parts.append(f"{k}:image(…{str(c.get('src'))[-22:]})")
        else:
            parts.append(f"{k}:{c.get('type')}")
    return " ; ".join(parts)


def fingerprint(data):
    """所有组件的位置、类型、各格内容与样式，用来比对本地改动和服务器读回。"""
    rows = []
    for node, path, _ in walk_comps(data):
        cells = []
        for k in cell_keys(node):
            c = node[k] or {}
            if c.get("type") == "text":
                value = c.get("text")
            elif c.get("type") == "image":
                value = c.get("src")
            else:
                value = c
            cells.append((k, c.get("type"), value, json.dumps(c.get("style"), sort_keys=True, ensure_ascii=False)))
        rows.append((path, node["_comp"].get("tplId"), cells))
    return rows


def resolve(root, path):
    """按 outline 打印的路径取到节点。"""
    cur = root
    for m in TOKEN.finditer(path):
        key = m.group(1) if m.group(1) is not None else int(m.group(2))
        if isinstance(cur, list):
            ok = isinstance(key, int) and 0 <= key < len(cur)
        else:
            ok = isinstance(cur, dict) and key in cur
        if not ok:
            raise XiumiError(f"路径不存在：{path}（在 {key} 处中断）")
        cur = cur[key]
    return cur


def merge_style(cell, style):
    target = cell.setdefault("style", {})
    for k, v in (style or {}).items():
        if v is None:
            target.pop(k, None)
        else:
            target[k] = v


def image_cell(node):
    keys = [k for k in cell_keys(node) if (node[k] or {}).get("type") == "image"]
    if not keys:
        raise XiumiError(f"组件 {node['_comp'].get('tplId')} 没有图片格")
    return node[keys[0]]


def apply_edits(data, edits):
    """在本地数据上执行改动，返回 (改动说明, 新建的组件)。
    先把所有路径解析成对象再改动，所以插入、删除引起的序号变化不影响后面的条目。"""
    index = {id(node): (node, path, parent) for node, path, parent in walk_comps(data)}
    used = {node["_comp"].get("_$uuid") for node, _, _ in walk_comps(data)}

    def fresh_uuid():
        while True:
            uid = "comp-" + "".join(random.choices(ALPHABET, k=16))
            if uid not in used:
                used.add(uid)
                return uid

    def clone(node):
        node = copy.deepcopy(node)
        for inner, _, _ in walk_comps(node, ""):
            inner["_comp"]["_$uuid"] = fresh_uuid()
        return node

    def comp(path):
        node = resolve(data, path)
        if id(node) not in index:
            raise XiumiError(f"路径不是组件：{path}")
        return index[id(node)]

    # 第一步：只解析和校验，任何一条不成立都在改动之前报错。
    prepared = []
    for op in edits.get("ops", []):
        kind = op.get("op")
        if kind == "set_text":
            node, path, _ = comp(op["path"])
            key = op.get("cell", "txt1")
            if key not in node or (node[key] or {}).get("type") != "text":
                raise XiumiError(f"set_text：{path} 没有 {key} 文本格")
            if op.get("expect_contains") and op["expect_contains"] not in str(node[key].get("text")):
                raise XiumiError(f"set_text：{path} 现有内容不含预期文字 {op['expect_contains'][:30]!r}，未写入")
            prepared.append((kind, path, node, key, (str(node[key].get("text")), op["html"])))
        elif kind == "set_image":
            node, path, _ = comp(op["path"])
            prepared.append((kind, path, image_cell(node), op["src"], op.get("style")))
        elif kind == "clone":
            node, path, parent = comp(op["path"])
            key = op.get("cell", "txt1")
            texts = op.get("texts") or []
            if texts and (key not in node or (node[key] or {}).get("type") != "text"):
                raise XiumiError(f"clone：{path} 没有 {key} 文本格，无法设置 texts")
            prepared.append((kind, path, node, parent, (int(op.get("count", len(texts) or 1)), key, texts)))
        elif kind == "delete":
            node, path, parent = comp(op["path"])
            if not isinstance(parent, list):
                raise XiumiError(f"delete：{path} 不在组件列表里")
            prepared.append((kind, path, node, parent, None))
        elif kind == "insert_image":
            like, like_path, _ = comp(op["like"])
            image_cell(like)
            anchor, anchor_path, parent = comp(op["after"])
            if not isinstance(parent, list):
                raise XiumiError(f"insert_image：{anchor_path} 不在组件列表里")
            prepared.append((kind, anchor_path, anchor, parent, (like, like_path, op)))
        else:
            raise XiumiError(f"不认识的改动类型：{kind}")

    # 第二步：执行。
    plan, created = [], []
    if edits.get("title") is not None:
        plan.append(f"标题：{data.get('title')!r} → {edits['title']!r}")
        data["title"] = edits["title"]
    if edits.get("desc") is not None:
        data["desc"] = edits["desc"]
        plan.append(f"摘要：{edits['desc'][:40]!r}")
    for kind, path, target, extra, payload in prepared:
        if kind == "set_text":
            old_html, html = payload
            target[extra]["text"] = html
            plan.append(f"set_text      {path}.{extra}  {strip(old_html)[:28]!r} → {strip(html)[:40]!r}")
        elif kind == "set_image":
            plan.append(f"set_image     {path}  …{str(target.get('src'))[-30:]} → …{extra[-30:]}")
            target["src"] = extra
            merge_style(target, payload)
        elif kind == "clone":
            count, key, texts = payload
            if len(texts) > count:
                raise XiumiError(f"clone：texts 有 {len(texts)} 条，多于 count={count}")
            copies = [clone(target) for _ in range(count)]
            for i, html in enumerate(texts):
                copies[i][key]["text"] = html
            extra[extra.index(target) + 1:extra.index(target) + 1] = copies
            created.extend(copies)
            plan.append(f"clone         {path}  ×{count}" + "".join(f"\n                ↳ {strip(html)[:40]!r}" for html in texts))
        elif kind == "delete":
            extra.remove(target)
            plan.append(f"delete        {path}  ({target['_comp'].get('tplId')})")
        elif kind == "insert_image":
            like, like_path, op = payload
            node = clone(like)
            cell = image_cell(node)
            cell["src"] = op["src"]
            merge_style(cell, op.get("style"))
            extra.insert(extra.index(target) + 1, node)
            created.append(node)
            plan.append(f"insert_image  after {path}  (组件样式取自 {like_path})  …{op['src'][-30:]}")
    return plan, created


def new_paths(data, created):
    where = {id(node): path for node, path, _ in walk_comps(data)}
    return [(where.get(id(node), "?"), node) for node in created]


# ---- 命令 ----

def print_meta(meta):
    print(f"图文 {meta['show_id']}  {meta['title']}")
    print(f"  保存时间 {meta['saved_at']}  数据版本 {meta['show_data_name']}  编辑地址 https://xiumi.us{meta['edit_url']}")


def cmd_info(x, args):
    print_meta(x.eval("const info = await __X.show(" + str(args.id) + ");\n"
                      "if (!info || !info.show_id) throw new Error('图文不存在: " + str(args.id) + "');\n"
                      "return __X.pick(info);"))


def cmd_copy(x, args):
    result = x.eval("const SRC = " + str(args.id) + ", TITLE = " + lit(args.title) + ", TAG = " + lit(args.tag) + ";\n"
                    "const src = await __X.show(SRC);\n"
                    "if (!src || !src.show_id) throw new Error('源图文不存在: ' + SRC);\n"
                    "const created = await __X.sm.copy(src);\n"
                    "if (!created || !created.show_id) throw new Error('转存没有返回新图文 ID：' + JSON.stringify(created).slice(0, 200));\n"
                    "const info = await __X.show(created.show_id);\n"
                    "const data = await __X.draft(info);\n"
                    "data.title = TITLE;\n"
                    "await __X.sm.update(info, data);\n"
                    "if (TAG !== null) await __X.post('/api/shows/' + created.show_id + '/tags', { tag: encodeURIComponent(TAG) });\n"
                    "const srcAfter = await __X.show(SRC);\n"
                    "return { src: __X.pick(src), srcUnchanged: srcAfter.title === src.title && srcAfter.saved_at === src.saved_at,\n"
                    "         created: __X.pick(await __X.show(created.show_id)), tagged: TAG !== null };")
    if not result["srcUnchanged"]:
        raise XiumiError(f"转存后源图文 {args.id} 的标题或保存时间变了，请立即检查：{result['src']['title']}")
    created = result["created"]
    try:
        entries = ledger_read()
        entries[str(created["show_id"])] = {"source": str(args.id), "title": created["title"],
                                            "copied_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        ledger_write(entries)
    except OSError as e:
        print(f"  警告：副本台账没写成（{e}），之后 apply、remove 会不认这篇副本", file=sys.stderr)
    if args.json:
        print(json.dumps({"new_id": created["show_id"], "title": created["title"], "source": args.id,
                          "saved_at": created["saved_at"], "tag": args.tag if result["tagged"] else None}, ensure_ascii=False))
        return
    print(f"源图文未改动（已回读核对）：{result['src']['show_id']}  {result['src']['title']}")
    print_meta(created)
    print(f"  标签：{args.tag if result['tagged'] else '未设置'}")
    print(f"  之后对它 apply、remove 都可以；调用方取新副本的 ID 请用 copy --json 的 new_id。")


def cmd_outline(x, args):
    meta, data = x.draft(args.id)
    rows = [{"path": path, "tplId": node["_comp"].get("tplId"), "cells": describe(node)} for node, path, _ in walk_comps(data)]
    if args.json:
        print(json.dumps({"meta": meta, "comps": rows}, ensure_ascii=False, indent=1))
        return
    print_meta(meta)
    for row in rows:
        print(f"{row['path']} | {row['tplId']} | {row['cells']}")


def cmd_get(x, args):
    meta, data = x.draft(args.id)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print_meta(meta)
    print(f"  草稿已存到 {args.out}（{len(walk_comps(data))} 个组件）")


def cmd_apply(x, args):
    with open(args.edits, encoding="utf-8") as f:
        edits = json.load(f)
    meta, data = x.draft(args.id)
    plan, created = apply_edits(data, edits)
    print_meta(meta)
    print("改动：")
    for line in plan:
        print("  " + line)
    if not plan:
        print("  （没有改动）")
        return
    if args.dry_run:
        print("试运行：未写入服务器。")
        for path, node in new_paths(data, created):
            print(f"  新建组件将在 {path} | {node['_comp'].get('tplId')}")
        return
    open_tabs = editor_tabs(x, args.id)
    if open_tabs and not args.force:
        listing = "\n".join(f"  标签页 {t['tab_id']}（{t.get('scope')}）：{t.get('title')}" for t in open_tabs)
        raise XiumiError("有标签页开着这篇图文的编辑器，它会定时自动保存并覆盖本次写入。先关掉再写：\n" + listing + "\n"
                         f"  关掉它：python3 scripts/xiumi_api.py --session {x.session} --tab {x.tab} close-editor {args.id}\n"
                         "  （只关本会话 Agent Window 里的；标签页里若有未保存的修改，先保存再关。）")
    require_copy(args.id, args.allow_direct)
    result = x.put(args.id, data, meta["saved_at"])
    print(f"写入：保存时间 {result['before']['saved_at']} → {result['after']['saved_at']}")
    print(f"      数据版本 …{result['before']['show_data_name'][-13:]} → …{result['after']['show_data_name'][-13:]}")
    for path, node in new_paths(data, created):
        print(f"  新建组件在 {path} | {node['_comp'].get('tplId')}")
    # 读回核对以服务器为准：整份重新取回，与本地改动逐格比对。
    rb_meta, rb_data = x.draft(args.id)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(rb_data, f, ensure_ascii=False, indent=1)
        print(f"  读回的数据已存到 {args.out}")
    mine, theirs = fingerprint(data), fingerprint(rb_data)
    if mine != theirs:
        diff = [(a, b) for a, b in zip(mine, theirs) if a != b]
        print(f"读回核对：不一致！本地 {len(mine)} 个组件，服务器 {len(theirs)} 个组件，{len(diff)} 处不同。")
        for a, b in diff[:5]:
            print(f"  本地   {a[0]} | {a[1]} | {str(a[2])[:200]}")
            print(f"  服务器 {b[0]} | {b[1]} | {str(b[2])[:200]}")
        raise XiumiError("读回核对未通过，不要当作已保存成功")
    # 组件之外，改动文件能碰到的顶层字段（标题、摘要）也要和写进去的一致
    wrong = [k for k in ("title", "desc") if rb_data.get(k) != data.get(k)]
    if wrong:
        for k in wrong:
            print(f"  本地   {k} = {str(data.get(k))[:60]!r}")
            print(f"  服务器 {k} = {str(rb_data.get(k))[:60]!r}")
        raise XiumiError(f"读回核对未通过：{'、'.join(wrong)}与写进去的不一致，不要当作已保存成功")
    n_text = sum(1 for _, _, cells in theirs for _, kind, _, _ in cells if kind == "text")
    n_img = sum(1 for _, _, cells in theirs for _, kind, _, _ in cells if kind == "image")
    print(f"读回核对：{len(theirs)} 个组件、{n_text} 个文本格、{n_img} 个图片格全部一致，标题与摘要也一致。")


def cmd_remove(x, args):
    if args.confirm != args.id:
        raise XiumiError("--confirm 必须与要删除的图文 ID 完全相同")
    require_copy(args.id, deleting=True)
    result = x.eval("const info = await __X.show(" + str(args.id) + ");\n"
                    "if (!info || !info.show_id || String(info.show_id) !== " + lit(str(args.confirm)) + ") throw new Error('图文不存在或 ID 不一致: " + str(args.id) + "');\n"
                    "try { const res = await __X.sm.remove(info.show_id); return { title: info.title }; }\n"
                    "catch (e) { return { failed: true, error: __X.fail(e) }; }")
    try:
        entries = ledger_read()
        entries.pop(str(args.id), None)
        ledger_write(entries)
    except OSError:
        pass
    print(f"已删除到回收站：{args.id} {result['title']}")


def when(stamp):
    """服务器保存时间（如 2026-12-13T22:10:18.000Z）转成可比较的值；格式不认识时按字符串比。"""
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return str(stamp)


def cmd_wait_save(x, args):
    """等服务器上的保存时间晚于 --after。编辑器点保存后的一两秒内读到的还是旧版本，以时间为准。"""
    deadline = time.monotonic() + args.timeout
    while True:
        meta = x.eval("return __X.pick(await __X.show(" + str(args.id) + "));")
        if when(meta.get("saved_at")) > when(args.after):
            print_meta(meta)
            print("  服务器上已有比 " + str(args.after) + " 更晚的保存。")
            return
        if time.monotonic() > deadline:
            raise XiumiError(f"等了 {args.timeout} 秒，图文 {args.id} 的保存时间仍是 {meta.get('saved_at')}：保存未确认，不要当作已保存")
        time.sleep(1)


def editor_tabs(x, show_id):
    """所有开着这篇图文编辑器的标签页（含用户窗口里的）。"""
    return [t for t in x.tabs() if (m := EDITOR_URL.search(t.get("url") or "")) and m.group(1) == str(show_id)]


def cmd_open_editor(x, args):
    """在会话的 Agent Window 里新开这篇图文的编辑器：开完立刻保活，等到画布渲染出来。"""
    show = x.eval("const info = await __X.show(" + str(args.id) + ");\n"
                  "if (!info || !info.show_id) throw new Error('图文不存在: ' + " + str(args.id) + ");\n"
                  "return { url: 'https://xiumi.us' + info.edit_url, title: info.title || '' };")
    tab = str(bsk(["tab", "create", "--session", x.session, "--url", show["url"], "--json"]).get("tab_id") or "")
    if not tab:
        raise XiumiError("新开编辑器标签页后没有返回标签页 ID")
    print(f"编辑器标签页 {tab}：{show['url']}")
    code, text = keepalive(x.session, tab)
    print("  " + text.replace("\n", "\n  "))
    if code != 0:
        raise XiumiError(f"编辑器已打开但没能保活（见上面的原因）；处理后运行 python3 scripts/bsk_keepalive.py --session {x.session} --tab {tab}")
    # 顶栏出现「保存」、标题框里出现本篇标题，才算画布渲染完；大图文要十多秒。
    mark = show["title"][:12]
    deadline = time.monotonic() + WAIT_RENDER
    while True:
        try:  # 页面还在加载时快照会被拒，等下一轮
            payload = bsk(["cooperate", "sync", "--session", x.session, "--tab-id", tab, "--json", "--max-tokens", "1500"])
        except BskError:
            payload = {}
        text = (payload.get("observation") or {}).get("text") or ""
        button = re.search(r'(@e\d+) button "\s*保存\s*"', text)
        if button and mark in text:
            break
        if time.monotonic() > deadline:
            raise XiumiError(f"编辑器标签页 {tab} 开了 {WAIT_RENDER} 秒还没渲染完；稍后用 bsk cooperate sync --session {x.session} --tab-id {tab} --json 再看")
        time.sleep(2)
    print(f"  已渲染并保活。保存：bsk press \"Meta+s\" --ref {button.group(1)} --session {x.session} --tab-id {tab} --context {payload.get('context_id')}")
    print(f"  截图：bsk screenshot --session {x.session} --tab-id {tab} --out <路径> --json")


def cmd_close_editor(x, args):
    """关掉本会话 Agent Window 里开着这篇图文编辑器的标签页。"""
    mine = next((t for t in x.tabs() if str(t.get("tab_id")) == x.tab), None)
    window = mine.get("window_id") if mine else None
    targets = editor_tabs(x, args.id)
    if not targets:
        print(f"没有标签页开着图文 {args.id} 的编辑器。")
        return
    for t in targets:
        if t.get("scope") != "agent" or (window is not None and t.get("window_id") != window):
            print(f"关不了，需要用户手动关闭：标签页 {t['tab_id']}（{t.get('scope')}）{t.get('title')}")
            continue
        # 关标签页要带刚拍的页面快照；页面还在变化会被拒（The strict observation changed），重拍再关。
        last = ""
        for attempt in range(CLOSE_TRIES):
            try:
                obs = bsk(["cooperate", "sync", "--session", x.session, "--tab-id", str(t["tab_id"]), "--json", "--max-tokens", "200"])["observation_id"]
                bsk(["tab", "close", str(t["tab_id"]), "--session", x.session, "--observation", obs, "--json"])
            except (BskError, KeyError) as e:
                last = str(e).split("\n")[0][:200]
                time.sleep(1)
                continue
            print(f"已关闭标签页 {t['tab_id']}：{t.get('title')}")
            break
        else:
            raise XiumiError(f"标签页 {t['tab_id']} 没关掉：{last}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="秀米数据接口辅助脚本")
    parser.add_argument("--session", required=True, help="bsk 会话 ID")
    parser.add_argument("--tab", required=True, help="停在秀米工作台（非目标图文编辑器）的标签页 ID")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info"); p.add_argument("id", type=int); p.set_defaults(fn=cmd_info)
    p = sub.add_parser("copy"); p.add_argument("id", type=int); p.add_argument("--title", required=True); p.add_argument("--tag")
    p.add_argument("--json", action="store_true", help="只输出一行 JSON（含 new_id），供调用方取新副本 ID"); p.set_defaults(fn=cmd_copy)
    p = sub.add_parser("outline"); p.add_argument("id", type=int); p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_outline)
    p = sub.add_parser("get"); p.add_argument("id", type=int); p.add_argument("--out", required=True); p.set_defaults(fn=cmd_get)
    p = sub.add_parser("apply"); p.add_argument("id", type=int); p.add_argument("--edits", required=True)
    p.add_argument("--out"); p.add_argument("--dry-run", action="store_true"); p.add_argument("--force", action="store_true")
    p.add_argument("--allow-direct", action="store_true", help="目标不是本机 copy 转存的副本时也写（确认过标题和 ID 之后）")
    p.set_defaults(fn=cmd_apply)
    p = sub.add_parser("remove"); p.add_argument("id", type=int); p.add_argument("--confirm", required=True, type=int); p.set_defaults(fn=cmd_remove)
    p = sub.add_parser("open-editor"); p.add_argument("id", type=int); p.set_defaults(fn=cmd_open_editor)
    p = sub.add_parser("close-editor"); p.add_argument("id", type=int); p.set_defaults(fn=cmd_close_editor)
    p = sub.add_parser("wait-save"); p.add_argument("id", type=int); p.add_argument("--after", required=True, help="之前读到的保存时间")
    p.add_argument("--timeout", type=float, default=30, help="最长等几秒，默认 30"); p.set_defaults(fn=cmd_wait_save)
    args = parser.parse_args(argv)
    try:
        args.fn(Xiumi(args.session, args.tab), args)
    except XiumiError as e:
        sys.stdout.flush()  # 管道里 stdout 是整块输出的，不先冲掉的话“失败”会排到正常输出前面
        print(f"失败：{e}", file=sys.stderr)
        return 1
    except Exception as e:  # 数据形状不合预期、文件读不了等：给出定位信息，不打印整段调用栈
        sys.stdout.flush()
        print(f"失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
