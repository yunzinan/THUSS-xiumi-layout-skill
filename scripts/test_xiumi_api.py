#!/usr/bin/env python3
"""xiumi_api.py 里不发网络请求的那部分逻辑的回归测试：apply 的改动执行、读回比对的指纹、副本台账与防删错原稿的守卫。

  python3 scripts/test_xiumi_api.py

只依赖标准库，不连浏览器。
"""
import argparse
import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import xiumi_api


def comp(uuid, text="<p>旧文字</p>", **cells):
    return dict({"_comp": {"tplId": "paper-cp:header/1-txt-normal", "_$uuid": uuid}, "txt1": {"type": "text", "text": text}}, **cells)


def show(title="副本"):
    """一篇两段文字、一张图的小样稿。"""
    items = [comp("comp-aaaaaaaaaaaaaaaa", "<p>第一段旧文字</p>"), comp("comp-bbbbbbbbbbbbbbbb", "<p>第二段旧文字</p>"),
             {"_comp": {"tplId": "paper-cp:image/img-autowidth", "_$uuid": "comp-cccccccccccccccc"},
              "img1": {"type": "image", "src": "//img.xiumi.us/a.png", "style": {"width": "80%"}}}]
    return {"title": title, "cubes": [{"pages": [{"layers": [{"comps": {"items": items}}]}]}]}


PATH = "cubes[0].pages[0].layers[0].comps.items"


class FakePage:
    """假的页面通道：记下调用，不连浏览器。"""

    def __init__(self, session, tab, context=None, fact=None):
        self.session, self.tab = session, tab
        self.puts, self.data = [], show()
        self.tamper = False  # True 时模拟“写进去之后服务器上的和写进去的不一样”

    def draft(self, show_id):
        data = copy.deepcopy(self.data)
        return {"show_id": show_id, "title": "副本", "saved_at": "2026-12-13T10:00:00.000Z", "show_data_name": "v1",
                "edit_url": "/studio/v5#/paper/for/%d" % show_id}, data

    def put(self, show_id, data, base_saved_at):
        self.puts.append((show_id, base_saved_at))
        self.data = copy.deepcopy(data)  # 写进去之后，服务器读回的就是写进去的
        if self.tamper:
            self.data["title"] = "被别人改过的标题"
        return {"before": {"saved_at": base_saved_at, "show_data_name": "v1"}, "after": {"saved_at": "2026-12-13T10:01:00.000Z", "show_data_name": "v2"}}

    def tabs(self):
        return []

    def eval(self, body):
        raise AssertionError("不应该调用页面通道：" + body[:40])


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = os.path.join(self.tmp.name, "copies.json")
        self.original, xiumi_api.LEDGER = xiumi_api.LEDGER, self.ledger
        self.addCleanup(setattr, xiumi_api, "LEDGER", self.original)
        xiumi_api.Xiumi = lambda *a, **k: FakePage(*a, **k)
        out = io.StringIO()
        self.ctx = contextlib.redirect_stdout(out)
        self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)
        self.out = out

    def run_cmd(self, fn, **args):
        return fn(FakePage("s", "t"), argparse.Namespace(id=745152877, **args))

    def edits(self, ops):
        path = os.path.join(self.tmp.name, "edits.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ops": ops}, f, ensure_ascii=False)
        return path

    def test_refuses_articles_not_copied_here(self):
        with self.assertRaises(xiumi_api.XiumiError) as caught:
            self.run_cmd(xiumi_api.cmd_apply, edits=self.edits([{"op": "set_text", "path": PATH + "[0]", "html": "<p>新</p>"}]),
                         out=None, dry_run=False, force=False, allow_direct=False)
        self.assertIn("不是本机 copy 转存的副本", str(caught.exception))
        self.assertIn("--allow-direct", str(caught.exception))
        self.assertEqual(FakePage("s", "t").puts, [])  # 没写到服务器

    def test_dry_run_needs_no_guard(self):
        self.run_cmd(xiumi_api.cmd_apply, edits=self.edits([{"op": "set_text", "path": PATH + "[0]", "html": "<p>新</p>"}]),
                     out=None, dry_run=True, force=False, allow_direct=False)
        self.assertIn("试运行：未写入服务器。", self.out.getvalue())

    def test_allow_direct_writes_once_confirmed(self):
        self.run_cmd(xiumi_api.cmd_apply, edits=self.edits([{"op": "set_text", "path": PATH + "[0]", "html": "<p>新文字</p>"}]),
                     out=None, dry_run=False, force=False, allow_direct=True)
        self.assertIn("读回核对：3 个组件、2 个文本格、1 个图片格全部一致，标题与摘要也一致。", self.out.getvalue())

    def test_copied_here_is_allowed(self):
        xiumi_api.ledger_write({"745152877": {"source": "1", "title": "副本"}})
        self.run_cmd(xiumi_api.cmd_apply, edits=self.edits([{"op": "set_text", "path": PATH + "[0]", "html": "<p>新文字</p>"}]),
                     out=None, dry_run=False, force=False, allow_direct=False)
        self.assertIn("全部一致", self.out.getvalue())

    def test_read_back_mismatch_is_reported_as_failure(self):
        page = FakePage("s", "t")
        page.tamper = True
        with self.assertRaises(xiumi_api.XiumiError) as caught:
            xiumi_api.cmd_apply(page, argparse.Namespace(id=745152877, edits=self.edits([{"op": "set_text", "path": PATH + "[0]", "html": "<p>新文字</p>"}]),
                                                        out=None, dry_run=False, force=False, allow_direct=True))
        self.assertIn("读回核对未通过：title与写进去的不一致", str(caught.exception))
        self.assertIn("服务器 title = '被别人改过的标题'", self.out.getvalue())

    def test_remove_never_bypasses_the_ledger(self):
        for extra in ({"allow_direct": True}, {"force": True}, {}):
            with self.assertRaises(xiumi_api.XiumiError) as caught:
                self.run_cmd(xiumi_api.cmd_remove, confirm=745152877, **extra)
            self.assertIn("脚本不删它", str(caught.exception))  # 在调用页面之前就拒绝

    def test_remove_removes_the_ledger_entry(self):
        xiumi_api.ledger_write({"745152877": {"source": "1", "title": "副本"}, "1": {"source": "2"}})
        page = FakePage("s", "t")
        page.eval = lambda body: {"title": "副本"}  # 假装删除成功
        xiumi_api.cmd_remove(page, argparse.Namespace(id=745152877, confirm=745152877))
        self.assertEqual(xiumi_api.ledger_read(), {"1": {"source": "2"}})
        self.assertIn("已删除到回收站：745152877 副本", self.out.getvalue())

    def test_remove_still_demands_matching_confirm(self):
        xiumi_api.ledger_write({"745152877": {"source": "1"}})
        with self.assertRaises(xiumi_api.XiumiError):
            self.run_cmd(xiumi_api.cmd_remove, confirm=745152878)

    def test_broken_ledger_counts_as_empty(self):
        with open(self.ledger, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(xiumi_api.ledger_read(), {})
        with self.assertRaises(xiumi_api.XiumiError):
            xiumi_api.require_copy(1)


class EditsTest(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.ctx = contextlib.redirect_stdout(self.out)
        self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)

    def test_all_op_types_and_two_phase_validation(self):
        data = show()
        edits = {"title": "新标题", "ops": [
            {"op": "set_text", "path": PATH + "[0]", "html": "<p>第一段新文字</p>", "expect_contains": "第一段旧文字"},
            {"op": "clone", "path": PATH + "[1]", "count": 2, "texts": ["<p>副本一</p>", "<p>副本二</p>"]},
            {"op": "set_image", "path": PATH + "[2]", "src": "//img.xiumi.us/b.png", "style": {"width": None, "maxWidth": "100%"}},
            {"op": "insert_image", "after": PATH + "[0]", "like": PATH + "[2]", "src": "//img.xiumi.us/c.png"},
        ]}
        plan, created = xiumi_api.apply_edits(data, edits)
        items = xiumi_api.resolve(data, PATH)
        texts = [x.get("txt1", {}).get("text") for x in items]
        self.assertEqual(texts, ["<p>第一段新文字</p>", None, "<p>第二段旧文字</p>", "<p>副本一</p>", "<p>副本二</p>", None])
        self.assertEqual(items[1]["_comp"]["tplId"], "paper-cp:image/img-autowidth")  # insert_image 插在第一段之后
        self.assertEqual(items[1]["img1"]["src"], "//img.xiumi.us/c.png")
        self.assertEqual(items[5]["img1"]["src"], "//img.xiumi.us/b.png")
        self.assertNotIn("width", items[5]["img1"]["style"])  # null 表示删掉该样式
        self.assertEqual(items[5]["img1"]["style"]["maxWidth"], "100%")
        self.assertEqual(data["title"], "新标题")
        uuids = [n["_comp"]["_$uuid"] for n, _, _ in xiumi_api.walk_comps(data)]
        self.assertEqual(len(uuids), len(set(uuids)), "新组件的 ID 不能和已有的重复")

    def test_bad_path_changes_nothing(self):
        data = show()
        before = copy.deepcopy(data)
        with self.assertRaises(xiumi_api.XiumiError):
            xiumi_api.apply_edits(data, {"ops": [{"op": "set_text", "path": PATH + "[0]", "html": "<p>新</p>"},
                                                 {"op": "delete", "path": PATH + "[9]"}]})
        self.assertEqual(data, before)

    def test_precondition_blocks_unexpected_content(self):
        data = show()
        before = copy.deepcopy(data)
        with self.assertRaises(xiumi_api.XiumiError) as caught:
            xiumi_api.apply_edits(data, {"ops": [{"op": "set_text", "path": PATH + "[0]", "html": "<p>新</p>", "expect_contains": "不存在的旧文字"}]})
        self.assertIn("未写入", str(caught.exception))
        self.assertEqual(data, before)

    def test_fingerprint_notices_every_kind_of_change(self):
        base = xiumi_api.fingerprint(show())
        for mutate in (lambda d: d["cubes"][0]["pages"][0]["layers"][0]["comps"]["items"][0]["txt1"].__setitem__("text", "<p>改字</p>"),
                       lambda d: d["cubes"][0]["pages"][0]["layers"][0]["comps"]["items"][0]["txt1"].__setitem__("style", {"color": "red"}),
                       lambda d: d["cubes"][0]["pages"][0]["layers"][0]["comps"]["items"][2]["img1"].__setitem__("src", "//img.xiumi.us/z.png"),
                       lambda d: d["cubes"][0]["pages"][0]["layers"][0]["comps"]["items"].pop(0),
                       lambda d: d["cubes"][0]["pages"][0]["layers"][0]["comps"]["items"][1].__setitem__("img1", {"type": "image", "src": "//img.xiumi.us/q.png"})):
            data = show()
            mutate(data)
            self.assertNotEqual(xiumi_api.fingerprint(data), base)

    def test_fingerprint_ignores_editor_bookkeeping(self):
        data = show()
        data["cubes"][0]["pages"][0]["layers"][0]["comps"]["items"][0]["_comp"]["_viewport"] = {"_FRONTVIEW": "b3:abc"}
        self.assertEqual(xiumi_api.fingerprint(data), xiumi_api.fingerprint(show()))

    def test_error_text_keeps_the_real_message(self):
        payload = {"ok": False, "error": {"text": "(async () => {\n// 页面保活： 失败：Error: 读取图文 1 失败：Common:Failed_NotFound\n    at show (<anonymous>:1:1)"}}
        self.assertEqual(str(xiumi_api.BskError(["evaluate", "(async"], payload)),
                         "bsk evaluate 失败：Error: 读取图文 1 失败：Common:Failed_NotFound")


if __name__ == "__main__":
    unittest.main()
