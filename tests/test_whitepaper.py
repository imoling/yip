"""产品白皮书：截应用窗口要问、打码真的盖住、Word 能插带图号的截图、白皮书认成方案并带上技能。"""
import asyncio
import json
from pathlib import Path

import pytest
from PIL import Image

from server import project
from server.tools import Ctx, ToolError, computer, office, risk


def test_screenshot_always_asks():
    assert risk.decide("computer_screenshot", "exec", "allow_all") == "ask", "截别的应用窗口任何模式都问"
    assert risk.decide("computer_screenshot", "exec", "auto", ["computer_*"]) == "allow", "选了「这件事里的电脑操作都允许」就不再问"


def test_redact_covers_region(tmp_path):
    im = Image.new("RGB", (400, 200), "white")
    for x in range(100, 200):
        for y in range(50, 100):
            im.putpixel((x, y), (0, 0, 0) if (x + y) % 2 else (255, 255, 255))
    (tmp_path / "shots").mkdir()
    p = tmp_path / "shots" / "a.png"
    im.save(p)
    ctx = Ctx("t", "m", "solution-architect", tmp_path)
    out = asyncio.run(computer.computer_redact(ctx, "shots/a.png", [[0.25, 0.25, 0.25, 0.25]]))
    after = {c for _, c in Image.open(p).crop((100, 50, 200, 100)).getcolors(20000)}
    assert "1 处" in out and (0, 0, 0) not in after, "黑白格被马赛克糊成灰，原样认不出来"
    assert Image.open(p).getpixel((10, 10)) == (255, 255, 255), "框外不动"
    with pytest.raises(ToolError):
        asyncio.run(computer.computer_redact(ctx, "shots/a.png", [["x"]]))


async def test_docx_with_figure(tmp_path, fresh_db):
    from docx import Document
    (tmp_path / "shots").mkdir()
    Image.new("RGB", (640, 400), (47, 125, 91)).save(tmp_path / "shots" / "图3-1_首页.png")
    ctx = Ctx("t", "m", "solution-architect", tmp_path)
    out = await office.make_docx(ctx, "白皮书.docx", "WinWork 产品白皮书", [
        {"type": "h1", "text": "3 核心能力"},
        {"type": "image", "path": "shots/图3-1_首页.png", "text": "图 3-1 首页"},
        {"type": "p", "text": "如图 3-1 所示…"}])
    assert "1 张图" in out
    d = Document(str(tmp_path / "白皮书.docx"))
    assert len(d.inline_shapes) == 1 and any(p.text == "图 3-1 首页" for p in d.paragraphs)
    with pytest.raises(ToolError):
        await office.make_docx(ctx, "b.docx", "t", [{"type": "image", "path": "shots/没有.png"}])


def test_whitepaper_is_solution_with_skill():
    g = project.guess("给 WinWork 写一份产品白皮书，要配真实界面截图")
    assert g["kind"] == "solution" and "solution-architect" in project._pick_squad("solution")
    sk = json.loads((Path(__file__).resolve().parent.parent / "workers" / "_skills.json").read_text("utf-8"))
    assert "product-whitepaper" in sk["solution-architect"] and "product-whitepaper" in sk["report-writer"]
