# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""Office 人机双写：按原文改字、只动改过的部件、样式不丢、Word 原生批注往返、接口冲突保护。"""
import zipfile
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from pptx import Presentation
from pptx.util import Pt

from server import officetext as ot
from server.main import app


def _parts_changed(a: bytes, b: Path) -> list[str]:
    import io
    za, zb = zipfile.ZipFile(io.BytesIO(a)), zipfile.ZipFile(b)
    names = [n for n in za.namelist() if not n.endswith("/")]
    assert sorted(names) == sorted(n for n in zb.namelist() if not n.endswith("/"))
    return [n for n in names if za.read(n) != zb.read(n)]


def _docx(p: Path) -> None:
    d = Document()
    d.add_heading("项目报价", level=1)
    para = d.add_paragraph()
    r1 = para.add_run("报价合计")
    r2 = para.add_run("一百二十万元")
    r2.bold = True
    para.add_run("，交付周期 3 个月")
    d.add_paragraph("交付周期 3 个月以内的项目按标准价")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "指标"
    t.cell(0, 1).text = "100"
    d.sections[0].header.paragraphs[0].text = "内部资料"
    d.save(str(p))
    assert r1 and r2


def test_docx_edit_keeps_bold_and_only_touches_document(tmp_path):
    f = tmp_path / "报价.docx"
    _docx(f)
    before = f.read_bytes()
    r = ot.edit_file(f, [{"quote": "一百二十万元", "new": "一百万元"}])
    assert r["changed"] == 1 and r["results"][0]["where"] == "第 2 段"
    runs = Document(str(f)).paragraphs[1].runs
    assert [(x.text, bool(x.bold)) for x in runs if x.text] == [("报价合计", False), ("一百万元", True), ("，交付周期 3 个月", False)]
    assert _parts_changed(before, f) == ["word/document.xml"]


def test_ambiguous_quote_is_refused_until_located(tmp_path):
    f = tmp_path / "报价.docx"
    _docx(f)
    before = f.read_bytes()
    r = ot.edit_file(f, [{"quote": "交付周期 3 个月", "new": "交付周期 2 个月"}])
    assert r["changed"] == 0 and "2 次" in r["results"][0]["error"]
    assert f.read_bytes() == before  # 没改就不写盘
    r = ot.edit_file(f, [{"quote": "交付周期 3 个月", "new": "交付周期 2 个月", "before": "一百二十万元，"}])
    assert r["changed"] == 1 and r["results"][0]["where"] == "第 2 段"
    assert Document(str(f)).paragraphs[2].text == "交付周期 3 个月以内的项目按标准价"


def test_docx_table_header_and_whitespace_tolerance(tmp_path):
    f = tmp_path / "报价.docx"
    _docx(f)
    assert ot.edit_file(f, [{"quote": "100", "new": "200"}])["results"][0]["where"].startswith("表格 1")
    assert ot.edit_file(f, [{"quote": "内部资料", "new": "公开资料"}])["results"][0]["where"] == "页眉"
    # 预览里划出来的字常带多余空格、全角半角不一致
    assert ot.edit_file(f, [{"quote": "交付周期3个月以内", "new": "交付周期 2 个月以内"}])["changed"] == 1
    d = Document(str(f))
    assert d.tables[0].cell(0, 1).text == "200" and d.sections[0].header.paragraphs[0].text == "公开资料"
    assert d.paragraphs[2].text == "交付周期 2 个月以内的项目按标准价"


def test_pptx_edit_keeps_font_and_notes_are_separate(tmp_path):
    f = tmp_path / "路演.pptx"
    prs = Presentation()
    sl = prs.slides.add_slide(prs.slide_layouts[1])
    sl.shapes.title.text = "个人知识库"
    sl.shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(40)
    sl.notes_slide.notes_text_frame.text = "这一页讲个人知识库怎么用"
    prs.slides.add_slide(prs.slide_layouts[5]).shapes.title.text = "第二页不动"
    prs.save(str(f))
    before = f.read_bytes()
    r = ot.edit_file(f, [{"quote": "个人知识库", "new": "团队知识库", "where": "第 1 页"}])
    assert r["changed"] == 1
    p2 = Presentation(str(f))
    run = p2.slides[0].shapes.title.text_frame.paragraphs[0].runs[0]
    assert run.text == "团队知识库" and run.font.size == Pt(40)
    assert p2.slides[0].notes_slide.notes_text_frame.text == "这一页讲个人知识库怎么用"
    assert _parts_changed(before, f) == ["ppt/slides/slide1.xml"]


def test_xlsx_edit_keeps_formula_and_cache(tmp_path):
    f = tmp_path / "预算.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "预算"
    ws["A1"], ws["B1"], ws["B2"] = "项目", 10, "=B1*2"
    wb.create_sheet("备注")["A1"] = "说明"
    wb.save(str(f))
    r = ot.edit_file(f, [{"quote": "10", "new": "25", "where": "预算!B1"}, {"quote": "项目", "new": "项目名称"}])
    assert r["changed"] == 2
    wf = load_workbook(str(f))
    assert wf["预算"]["B1"].value == 25 and wf["预算"]["A1"].value == "项目名称"
    assert wf["预算"]["B2"].value == "=B1*2" and wf["备注"]["A1"].value == "说明"
    with zipfile.ZipFile(f) as z:
        assert 'fullCalcOnLoad="1"' in z.read("xl/workbook.xml").decode()
    # 公式格不让按原文改
    assert ot.edit_file(f, [{"quote": "=B1*2", "new": "1"}])["changed"] == 0


def test_xlsx_grid_marks_uncached_formula(tmp_path):
    f = tmp_path / "表.xlsx"
    wb = Workbook()
    wb.active["A1"], wb.active["A2"] = 3, "=A1+1"
    wb.save(str(f))
    rows = ot.xlsx_grid(f)[0]["rows"]
    assert rows[0][0]["v"] == "3"
    assert rows[1][0] == {"v": "=A1+1", "f": "=A1+1", "nocache": True}


def test_word_comments_roundtrip(tmp_path):
    f = tmp_path / "报价.docx"
    _docx(f)
    res = ot.add_word_comments(f, [{"quote": "一百二十万", "comment": "写成阿拉伯数字"}], author="康 Sir")
    assert res[0]["ok"]
    cs = ot.word_comments(f)
    assert cs == [{**cs[0], "author": "康 Sir", "comment": "写成阿拉伯数字", "quote": "一百二十万", "where": "第 2 段"}]
    # 切 run 时样式照抄：被圈住的字仍然加粗
    runs = [(x.text, bool(x.bold)) for x in Document(str(f)).paragraphs[1].runs if x.text]
    assert ("一百二十万", True) in runs and ("元", True) in runs


def test_office_endpoints_edit_conflict_and_comment_flow(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    f = proj / "报价.docx"
    _docx(f)
    c = TestClient(app)
    q = {"path": str(proj), "rel": "报价.docx"}

    raw = c.get("/api/projects/office/raw", params=q)
    assert raw.status_code == 200 and raw.content == f.read_bytes()
    mt = int(raw.headers["x-mtime"])
    outline = c.get("/api/projects/office/outline", params=q).json()["items"]
    assert {"where": "第 2 段", "text": "报价合计一百二十万元，交付周期 3 个月"} in outline

    r = c.post("/api/projects/office/edit", json={**q, "expected_mtime": 1, "edits": [{"quote": "100", "new": "1"}]})
    assert r.json()["conflict"] is True and Document(str(f)).tables[0].cell(0, 1).text == "100"
    r = c.post("/api/projects/office/edit", json={**q, "expected_mtime": mt, "edits": [{"quote": "100", "new": "300"}]})
    assert r.status_code == 200 and r.json()["changed"] == 1
    assert Document(str(f)).tables[0].cell(0, 1).text == "300"

    # 批注：Yip 里记一条 → 写进 Word；Word 里的批注收回来不重复
    a = c.post("/api/projects/annotations", json={**q, "quote": "一百二十万元", "anchor": "第 2 段", "comment": "核一下金额"})
    assert a.status_code == 200
    e = c.post("/api/projects/office/comments/export", json=q).json()
    assert e["count"] == 1 and not e["failed"]
    assert c.post("/api/projects/office/comments/export", json=q).status_code == 400  # 写过的不重复写
    assert c.post("/api/projects/office/comments/import", json=q).json()["count"] == 0
    words = c.get("/api/projects/office/comments", params=q).json()["items"]
    assert words[0]["comment"] == "核一下金额"

    # 交给队员的指令里点名用 office_edit
    h = c.post("/api/projects/annotations/handoff", json=q).json()
    assert "office_edit" in h["prompt"] and "核一下金额" in h["prompt"]

    assert c.get("/api/projects/office/raw", params={**q, "rel": "../x.docx"}).status_code == 400


def test_worker_tool_edits_by_quote(tmp_path):
    import asyncio
    from server.tools import Ctx
    from server.tools import office as t_office
    f = tmp_path / "报价.docx"
    _docx(f)
    ctx = Ctx(task_id="t1", main_id="m1", worker_id="", workspace=tmp_path)
    out = asyncio.run(t_office.office_outline(ctx, "报价.docx"))
    assert "[第 2 段] 报价合计一百二十万元" in out
    out = asyncio.run(t_office.office_edit(ctx, "报价.docx", [{"quote": "一百二十万元", "new": "一百万元"}]))
    assert out.startswith("改了 1 处")


def _pdf(path: Path, lines: list[str]) -> None:
    """不装 reportlab：手写一份每页一行字的 PDF，pypdf 能抽出字就行"""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    w = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for t in lines:
        page = w.add_blank_page(612, 792)
        cs = DecodedStreamObject()
        cs.set_data(f"BT /F1 12 Tf 100 700 Td ({t}) Tj ET".encode())
        page[NameObject("/Contents")] = w._add_object(cs)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)})})
    w.write(str(path))


def test_pdf_raw_and_outline_but_not_editable(tmp_path):
    """PDF：能拿原件给 pdf.js、能按页出文字给批注定位；不能按原文改，交给队员的指令说清只读"""
    proj = tmp_path / "proj"
    proj.mkdir()
    _pdf(proj / "a.pdf", ["page one quote", "page two text"])
    c = TestClient(app)
    q = {"path": str(proj), "rel": "a.pdf"}
    raw = c.get("/api/projects/office/raw", params=q)
    assert raw.status_code == 200 and raw.content[:4] == b"%PDF"
    items = c.get("/api/projects/office/outline", params=q).json()["items"]
    assert {"where": "第 2 页", "text": "page two text"} in items
    assert c.post("/api/projects/office/edit", json={**q, "edits": [{"quote": "page", "new": "x"}]}).status_code == 400
    c.post("/api/projects/annotations", json={**q, "quote": "page one quote", "anchor": "第 1 页", "comment": "换个说法"})
    h = c.post("/api/projects/annotations/handoff", json=q).json()
    assert "原件不改" in h["prompt"] and "第 1 页" in h["prompt"]
