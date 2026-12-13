#!/usr/bin/env python3
"""check_show.py 的回归测试：用一篇各项都合规的样稿，逐项制造问题，核对脚本恰好报出那一项。

  python3 scripts/test_check_show.py

只依赖标准库，不连浏览器。
"""
import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_show

PURPLE, BLACK, GRAY = "rgb(102, 8, 116)", "rgb(0, 0, 0)", "rgb(133, 133, 133)"
PROMO_OLD = "//img.xiumi.us/xmi/ua/1whuc/i/4879633b7b07c0fdec4df84c2c2ada6a-sz_120680.jpg"
PROMO_NEW = "//img.xiumi.us/xmi/ua/1whuc/i/6f3238ed2ff2f301bc678c12248d8ce9-sz_112296.jpg"
# 每段正文里留一个着重短语的位置
BODY = [
    "本次活动面向全体同学开放，{em}报名截止时间为周五{end}，请在此之前填写问卷。",
    "活动地点在自强科技楼二楼报告厅，{em}座位有限先到先得{end}，建议提前十分钟到场。",
    "现场备有茶点和纪念品，{em}欢迎带上同学一起参加{end}，期待与大家见面交流。",
]
SIG = [("文案", "张三"), ("编辑", "李四"), ("审核", "王五 赵六")]


def items(data):
    """样稿的组件列表。"""
    return data["cubes"][0]["pages"][0]["layers"][0]["comps"]["items"]


def text(html, **style):
    return {"type": "text", "text": html, "style": style}


def image(src, **style):
    return {"type": "image", "src": src, "style": style}


def comp(cell, tpl, n):
    return {"_comp": {"tplId": tpl, "_$uuid": "comp-test%011d" % n}, "txt1" if cell["type"] == "text" else "img1": cell}


def sentence(t):
    return t.format(em="", end="")


def paragraph(inner):
    return f'<p><span style="color: {BLACK};">{inner}</span></p>'


def golden():
    """一篇合规的样稿：14px 正文、单一主题色、图注在图下、三行右对齐署名、文末宣传图。"""
    body = "".join(paragraph(t.format(em=f'<strong><span style="color: {PURPLE};">', end="</span></strong>")) for t in BODY)
    signature = "".join(
        f'<p style="text-align: right;"><strong><span style="color: {PURPLE};">{role}｜</span></strong>'
        f'<span style="color: {BLACK};">{names}</span></p>' for role, names in SIG)
    cells = [
        (text('<p style="text-align: center;"><strong><span style="color: ' + PURPLE + ';">活动报名</span></strong></p>',
              textAlign="center", fontSize="112.5000%"), "paper-cp:header/1-txt-normal"),
        (text(body, fontSize="87.5000%", textAlign="justify"), "paper-cp:layout/row1-r1c1"),
        (image("//img.xiumi.us/xmi/ua/1whuc/i/aaaa-sz_100.png", width="80%"), "paper-cp:image/img-autowidth"),
        (text('<p style="text-align: center;"><span style="font-size: 75.0000%; color: ' + GRAY + ';">▲ 活动现场</span></p>',
              textAlign="center"), "paper-cp:header/1-txt-normal"),
        (text(signature, textAlign="right"), "paper-cp:header/1-txt-normal"),
        (image(PROMO_NEW), "paper-cp:image/img-autowidth"),
    ]
    items = [comp(cell, tpl, n) for n, (cell, tpl) in enumerate(cells, 1)]
    return {"title": "活动报名通知", "cubes": [{"pages": [{"layers": [{"comps": {"items": items}}]}]}]}


def run(data, *extra):
    """对数据跑一遍脚本，返回 (退出码, 输出)。"""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "draft.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        code = check_show.main([path] + list(extra))
    return code, out.getvalue()


class CheckShowTest(unittest.TestCase):
    def assertReports(self, output, level, *topics):
        lines = output.splitlines()
        for topic in topics:
            self.assertTrue(any(line.startswith(f"{level} {topic}") for line in lines),
                            f"应报「{level} {topic}」，实际输出：\n{output}")

    def assertMustCount(self, output, n):
        self.assertEqual(sum(1 for line in output.splitlines() if line.startswith("✗")), n, output)

    def test_compliant_article_passes(self):
        code, output = run(golden())
        self.assertEqual(code, 0, output)
        self.assertMustCount(output, 0)
        self.assertReports(output, "✓", "标题", "模板残留文字", "强调色", "着重", "着重字号", "图注", "署名三行", "署名右对齐",
                           "署名样式", "文末宣传图")
        self.assertIn("正文基准字号 14px（按 16px 基准换算，3/3 个长段落一致）", output)
        self.assertIn("图注：1 处紧贴图片下方", output)

    def test_title(self):
        for bad in ("模板｜活动报名", "【测试副本·可删除】活动报名", "副本 活动报名", "(无标题)", ""):
            data = golden()
            data["title"] = bad
            output = run(data)[1]
            self.assertReports(output, "✗", "标题")
            self.assertMustCount(output, 1)

    def test_leftover_text(self):
        data = golden()
        items(data)[1]["txt1"]["text"] += "<p>点击输入文字</p>"
        self.assertReports(run(data)[1], "✗", "疑似模板残留文字")
        data = golden()
        items(data)[1]["txt1"]["text"] += "<p>原作者姓名写在这里。</p>"
        self.assertMustCount(run(data)[1], 0)
        self.assertReports(run(data, "--leftover", "原作者姓名")[1], "✗", "疑似模板残留文字")

    def test_accent_color_must_be_unique(self):
        for color, level, topic in (("rgb(101, 25, 121)", "✗", "强调色"), ("rgb(209, 64, 57)", "!", "主题色之外的其他彩色文字")):
            data = golden()
            items(data)[1]["txt1"]["text"] = items(data)[1]["txt1"]["text"].replace(PURPLE, color, 1)
            output = run(data)[1]
            self.assertReports(output, level, topic)
            self.assertIn(color, output)

    def test_emphasis_needs_bold_and_color(self):
        data = golden()
        items(data)[1]["txt1"]["text"] = items(data)[1]["txt1"]["text"].replace(
            f'<strong><span style="color: {PURPLE};">', f'<strong><span style="color: {BLACK};">', 1)
        self.assertReports(run(data)[1], "✗", "加粗但没有用主题色")
        data = golden()
        items(data)[1]["txt1"]["text"] = items(data)[1]["txt1"]["text"].replace(
            f'<strong><span style="color: {PURPLE};">报名截止时间为周五</span></strong>',
            f'<span style="color: {PURPLE};">报名截止时间为周五</span>')
        self.assertReports(run(data)[1], "✗", "用了主题色但没有加粗")

    def test_emphasis_keeps_font_size(self):
        data = golden()
        items(data)[1]["txt1"]["text"] = items(data)[1]["txt1"]["text"].replace(
            f'<strong><span style="color: {PURPLE};">', f'<strong><span style="color: {PURPLE}; font-size: 16px;">', 1)
        output = run(data)[1]
        self.assertReports(output, "✗", "着重改变了字号")
        self.assertIn("段落 14px，着重 16px", output)

    def test_body_font_size(self):
        data = golden()
        items(data)[1]["txt1"]["text"] += paragraph(f'<span style="font-size: 15px;">{sentence(BODY[0])}</span>')
        output = run(data)[1]
        self.assertReports(output, "✗", "正文基准字号 14px")
        self.assertIn("3/4 个长段落一致", output)
        data = golden()
        items(data)[1]["txt1"]["text"] += paragraph(f'<span style="font-size: 93.3333%;">{sentence(BODY[0])}</span>')
        output = run(data)[1]
        self.assertReports(output, "!", "换算后不是整数像素的字号")
        self.assertIn("13.07px", output)  # 16px × 87.5% × 93.3333%：百分比层层叠加

    def test_caption_position(self):
        data = golden()
        items(data)[2:2] = [copy.deepcopy(items(data)[3])]  # 图注复制一份放到图片上方
        output = run(data)[1]
        self.assertReports(output, "✗", "图注在图上方")
        self.assertMustCount(output, 1)

    def test_signature(self):
        missing = golden()
        html = items(missing)[4]["txt1"]["text"]
        items(missing)[4]["txt1"]["text"] = html[: html.rfind("<p")]  # 少了「审核」一行
        self.assertReports(run(missing)[1], "✗", "署名三行")
        left = golden()
        items(left)[4]["txt1"]["text"] = items(left)[4]["txt1"]["text"].replace("text-align: right;", "text-align: left;")
        self.assertReports(run(left)[1], "✗", "署名没有右对齐")
        plain = golden()
        items(plain)[4]["txt1"]["text"] = items(plain)[4]["txt1"]["text"].replace("<strong>", "").replace("</strong>", "")
        self.assertReports(run(plain)[1], "✗", "署名标签词样式不对")
        spaced = golden()  # 标签词里夹空格、分隔线用「丨」也要认得
        items(spaced)[4]["txt1"]["text"] = items(spaced)[4]["txt1"]["text"].replace("文案｜", " 文 案 丨")
        self.assertMustCount(run(spaced)[1], 0)
        gray_tail = golden()  # 真实签名组件：只有角色名加粗着色，分隔线和姓名是灰色普通字
        html = items(gray_tail)[4]["txt1"]["text"]
        for role, names in SIG:
            html = html.replace(f'<strong><span style="color: {PURPLE};">{role}｜</span></strong>'
                                f'<span style="color: {BLACK};">{names}</span>',
                                f'<strong><span style="color: {PURPLE};">{role}</span></strong>'
                                f'<span style="color: rgb(160, 160, 160);">｜{names}</span>')
        items(gray_tail)[4]["txt1"]["text"] = html
        output = run(gray_tail)[1]
        self.assertMustCount(output, 0)
        self.assertReports(output, "✓", "署名样式")

    def test_trailing_promo_image(self):
        data = golden()
        items(data).pop()
        self.assertReports(run(data)[1], "✗", "文末缺")
        items(data).append(comp(image("//img.xiumi.us/xmi/ua/1whuc/i/other-sz_5.png"), "paper-cp:image/img-autowidth", 9))
        self.assertReports(run(data)[1], "✗", "文末缺")
        items(data)[-1] = comp(image(PROMO_OLD), "paper-cp:image/img-autowidth", 9)
        self.assertReports(run(data)[1], "✓", "文末宣传图")

    # ---- 渲染复核（用模拟的页面读数，不连浏览器）----

    def page_items(self, data):
        """按数据造一份“页面上读到的段落”：文字、字号、第一段文字的颜色都与数据一致。"""
        checker = check_show.Checker(data, check_show.build_flow(data))
        items = []
        for b in checker.texts:
            first = next((r for r in b.runs if check_show.meaningful(r.text)), None)
            color = list(first.color) if first is not None and first.color is not None and len(first.color) == 3 else [0, 0, 0]
            items.append({"n": b.norm[:60], "fs": b.size, "col": color, "em": []})
        return checker, items

    def check_with_page(self, data, items):
        checker = check_show.Checker(data, check_show.build_flow(data))
        checker.attach(items)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            checker.run([])
            for level, summary, details in checker.items:
                print(level, summary)
                for line in details:
                    print(line)
        return out.getvalue()

    def test_page_agrees_with_data(self):
        data = golden()
        checker, items = self.page_items(data)
        output = self.check_with_page(data, items)
        self.assertIn("✓ 渲染复核：8 段在页面上的计算字号与按 16px 基准换算的一致", output)
        self.assertIn("✓ 页面上的着重字号：0 处与所在段落不一致", output)
        self.assertIn("正文基准字号 14px（页面计算字号，3/3 个长段落一致）", output)
        self.assertNotIn("模板样式表改了文字颜色", output)

    def test_page_sizes_win_over_data(self):
        data = golden()
        _, items = self.page_items(data)
        body = next(it for it in items if "报名截止时间为周五" in it["n"])
        body["fs"] = 15  # 模板样式表把这格设成了 15px：以页面为准
        body["em"] = [{"t": "报名截止时间为周五", "fs": 16}]  # 页面上着重比所在段落大
        output = self.check_with_page(data, items)
        self.assertIn("! 按 16px 基准换算的字号与页面计算字号不一致 1 段", output)
        self.assertIn("✗ 页面上的着重字号：1 处与所在段落不一致", output)
        self.assertIn("段落 15px，着重 16px", output)
        self.assertIn("✗ 正文基准字号 14px（页面计算字号，2/3 个长段落一致）", output)

    def test_page_color_hidden_by_stylesheet(self):
        data = golden()
        _, items = self.page_items(data)
        body = next(it for it in items if "报名截止时间为周五" in it["n"])
        body["col"] = [62, 62, 62]  # 黑变成深灰：不值得报
        self.assertNotIn("模板样式表改了文字颜色", self.check_with_page(data, items))
        body["col"] = [102, 8, 116]  # 样式表把整段染成了主题色：数据里看不出来
        self.assertIn("! 模板样式表改了文字颜色", self.check_with_page(data, items))

    def test_page_does_not_match(self):
        data = golden()
        output = self.check_with_page(data, [])
        self.assertIn("! 渲染复核不可靠：正文 8 段里只有 0 段在页面上按文字对上了", output)
        self.assertIn("正文基准字号 14px（按 16px 基准换算", output)  # 退回按数据换算

    # ---- 原稿比对 ----

    def manuscript(self):
        body = [sentence(t) for t in BODY]
        return ["# 活动报名通知", "", "## 活动报名", ""] + body + ["", "▲ 活动现场", "", "文案：张三", "编辑：李四", "审核：王五、赵六"]

    def compare(self, lines, docx=False):
        """样稿配一份原稿跑比对，返回 (退出码, 输出)。"""
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(out):
            draft = os.path.join(tmp, "draft.json")
            with open(draft, "w", encoding="utf-8") as f:
                json.dump(golden(), f, ensure_ascii=False)
            if docx:
                path = os.path.join(tmp, "原稿.docx")
                with zipfile.ZipFile(path, "w") as z:
                    z.writestr("word/document.xml",
                               "<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'><w:body>"
                               + "".join(f"<w:p><w:r><w:t xml:space='preserve'>{line}</w:t></w:r></w:p>" for line in lines)
                               + "</w:body></w:document>")
            else:
                path = os.path.join(tmp, "原稿.md")
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
            code = check_show.main([draft, "--manuscript", path])
        return code, out.getvalue()

    def test_manuscript_identical(self):
        for docx in (False, True):
            code, output = self.compare(self.manuscript(), docx)
            self.assertEqual(code, 0, output)
            # Markdown 标记不参与比对；署名行的分隔线（：｜）和姓名间的「、」不算差异
            self.assertReports(output, "✓", "原稿 9 段", "正文里没有原稿之外的句子")
            self.assertIn("8 段与正文逐字一致，1 段是标题", output)

    def test_manuscript_differences(self):
        lines = self.manuscript()
        lines[4] = lines[4].replace("周五", "周四")  # 改了一个字
        dropped = lines.pop(5)  # 原稿里删掉一段：正文里多出来
        lines += ["这一段是原稿新加的内容，正文里应该没有。", "图位提示"]  # 一个长句一个短行
        code, output = self.compare(lines)
        self.assertEqual(code, 1, output)
        self.assertReports(output, "✗", "原稿 10 段", "原稿 10 段")  # 一段有出入、一段长句找不到
        self.assertReports(output, "!", "原稿里另有", "正文里有、原稿里没有的句子")
        self.assertIn("周四", output)
        self.assertIn("这一段是原稿新加的内容", output)
        self.assertIn("图位提示", output)
        self.assertIn(dropped[5:15], output)

    def test_cli_errors(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = check_show.main(["/no/such/file.json"])
        self.assertEqual(code, 2)
        self.assertIn("失败：", out.getvalue())


if __name__ == "__main__":
    unittest.main()
