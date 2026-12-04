# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""Office 文档的「按原文定位、保样式改字」：人在预览里双击改、队员按批注改，走的都是这里。

定位不靠段落序号（预览库渲染出来的 HTML 没有序号），靠「原文摘录 + 前后文」：
- Word：正文段落、表格单元格里的段落、页眉页脚
- PPT：每页的文本框、表格、组合里的文字，以及讲稿
- Excel：单元格（只改值，公式格不碰）

改字时尽量只动命中的那几个 run：替换落在一个 run 里就只改这个 run；跨了几个 run，
新文字放进第一个 run，其余被覆盖的部分删掉，没被覆盖的前后文原样保留。所以加粗、字号、颜色都不丢。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

OFFICE_EXT = (".docx", ".pptx", ".xlsx", ".xlsm")


def norm(s: str) -> str:
    """比对用：全角半角统一、去掉所有空白；只用来找位置，不改原文"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


@dataclass
class Para:
    """一个可改的文字单元：Word 段落 / PPT 段落 / Excel 单元格"""
    where: str                 # 给人看的位置：第 3 段、第 2 页、预算!B4
    runs: list[Any]            # 有 .text 可读写的 run；Excel 单元格是一个假 run
    order: int                 # 文档顺序，前后文消歧用
    extra: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "".join(r.text or "" for r in self.runs)


class _CellRun:
    """把 Excel 单元格包成一个 run，统一接口"""

    def __init__(self, cell):
        self.cell = cell

    @property
    def text(self) -> str:
        v = self.cell.value
        return "" if v is None else str(v)

    @text.setter
    def text(self, v: str) -> None:
        self.cell.value = _cell_value(v)


def _cell_value(raw: str) -> Any:
    s = (raw or "").strip()
    if not s:
        return None
    if re.fullmatch(r"-?\d+", s) and not (len(s) > 1 and s.lstrip("-").startswith("0")):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return raw


# ---------- 遍历 ----------
def _docx_paras(doc) -> Iterator[tuple[str, Any]]:
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    n_p = n_t = 0

    def walk_table(tbl, label: str):
        seen = set()
        for r_i, row in enumerate(tbl.rows, 1):
            for c_i, cell in enumerate(row.cells, 1):
                if id(cell._tc) in seen:  # 合并单元格会重复出现
                    continue
                seen.add(id(cell._tc))
                for p in cell.paragraphs:
                    yield f"{label}第 {r_i} 行第 {c_i} 列", p
                for sub in cell.tables:
                    yield from walk_table(sub, label)

    for el in doc.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            n_p += 1
            yield f"第 {n_p} 段", Paragraph(el, doc)
        elif tag == "tbl":
            n_t += 1
            yield from walk_table(Table(el, doc), f"表格 {n_t} ")
    # 页眉页脚：只读已经有的。sec.header.paragraphs 在没有页眉时会顺手建一个，存盘就多出部件
    from docx.oxml.ns import qn
    seen: set[str] = set()
    for sec in doc.sections:
        for ref in sec._sectPr.iterchildren(qn("w:headerReference"), qn("w:footerReference")):
            rid = ref.get(qn("r:id"))
            if not rid or rid in seen:
                continue
            seen.add(rid)
            try:
                part = doc.part.related_parts[rid]
            except KeyError:
                continue
            label = "页眉" if ref.tag == qn("w:headerReference") else "页脚"
            for p_el in part.element.iter(qn("w:p")):
                yield label, Paragraph(p_el, part)


def _pptx_shapes(shapes) -> Iterator[Any]:
    for sh in shapes:
        if getattr(sh, "shape_type", None) == 6 or hasattr(sh, "shapes") and not getattr(sh, "has_text_frame", False):
            try:
                yield from _pptx_shapes(sh.shapes)
                continue
            except Exception:  # noqa: BLE001
                pass
        yield sh


def _pptx_paras(prs) -> Iterator[tuple[str, Any, dict]]:
    for s_i, sl in enumerate(prs.slides, 1):
        for sh in _pptx_shapes(sl.shapes):
            if getattr(sh, "has_text_frame", False):
                for p in sh.text_frame.paragraphs:
                    yield f"第 {s_i} 页", p, {"slide": s_i}
            elif getattr(sh, "has_table", False):
                from pptx.text.text import _Paragraph
                for row in sh.table.rows:
                    for cell in row.cells:
                        # 不碰 cell.text_frame：空单元格读它会顺手建一个 txBody，存盘就多出改动
                        tx = cell._tc.txBody
                        if tx is None:
                            continue
                        for p_el in tx.p_lst:
                            yield f"第 {s_i} 页表格", _Paragraph(p_el, cell), {"slide": s_i}
        if sl.has_notes_slide:
            for p in sl.notes_slide.notes_text_frame.paragraphs:
                yield f"第 {s_i} 页讲稿", p, {"slide": s_i, "note": True}


def paras_of(kind: str, doc) -> list[Para]:
    out: list[Para] = []
    if kind == "docx":
        for i, (where, p) in enumerate(_docx_paras(doc)):
            out.append(Para(where, list(p.runs), i, {"p": p}))
    elif kind == "pptx":
        for i, (where, p, ex) in enumerate(_pptx_paras(doc)):
            out.append(Para(where, list(p.runs), i, {"p": p, **ex}))
    elif kind == "xlsx":
        i = 0
        for ws in doc.worksheets:
            for row in ws.iter_rows():
                for c in row:
                    if c.value is None:
                        continue
                    if isinstance(c.value, str) and c.value.startswith("="):
                        continue  # 公式格不让按原文改
                    out.append(Para(f"{ws.title}!{c.coordinate}", [_CellRun(c)], i, {"cell": c}))
                    i += 1
    return out


def kind_of(p: Path) -> str:
    suf = p.suffix.lower()
    if suf == ".docx":
        return "docx"
    if suf == ".pptx":
        return "pptx"
    if suf in (".xlsx", ".xlsm"):
        return "xlsx"
    raise ValueError(f"不支持这种文件：{suf}")


def open_doc(p: Path):
    kind = kind_of(p)
    if kind == "docx":
        from docx import Document
        d = Document(str(p))
        mark_clean(d)
        return kind, d
    if kind == "pptx":
        from pptx import Presentation
        prs = Presentation(str(p))
        mark_clean(prs)
        return kind, prs
    from openpyxl import load_workbook
    return kind, load_workbook(str(p), keep_vba=p.suffix.lower() == ".xlsm")


# ---------- 定位 ----------
def _score_ctx(paras: list[Para], i: int, quote: str, before: str, after: str) -> int:
    """前后文能对上几个字：比的是紧挨着摘录的那几个字（摘录在段首就接上一段的末尾）"""
    q = norm(quote)
    here = norm(paras[i].text)
    j = here.find(q)
    if j < 0:
        return 0
    prev = norm("".join(p.text for p in paras[max(0, i - 2):i])) + here[:j]
    nxt = here[j + len(q):] + norm("".join(p.text for p in paras[i + 1:i + 3]))
    s = 0
    if before:
        b = norm(before)[-40:]
        while b and not prev.endswith(b):
            b = b[1:]
        s += len(b)
    if after:
        a = norm(after)[:40]
        while a and not nxt.startswith(a):
            a = a[:-1]
        s += len(a)
    return s


def locate(paras: list[Para], quote: str, *, before: str = "", after: str = "", where: str = "") -> tuple[int, str]:
    """找摘录在哪一段。返回（段号，错误说明）；找不到或拿不准时段号为 -1"""
    q = norm(quote)
    if not q:
        return -1, "没有要改的原文"
    hits = [i for i, p in enumerate(paras) if q in norm(p.text)]
    if not hits:
        return -1, "原文里找不到这段文字，可能已经被改过"
    if len(hits) == 1:
        return hits[0], ""
    if where:
        w = [i for i in hits if paras[i].where == where] or [i for i in hits if paras[i].where.startswith(where)]
        if len(w) == 1:
            return w[0], ""
        hits = w or hits
    scored = sorted(((_score_ctx(paras, i, quote, before, after), i) for i in hits), reverse=True)
    if scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1], ""
    return -1, f"这段文字出现了 {len(hits)} 次，多带点前后文"


def _norm_map(text: str) -> tuple[str, list[int]]:
    """归一后的串，以及归一串每个字对应原文的下标"""
    out, idx = [], []
    for i, ch in enumerate(text):
        n = norm(ch)
        for c in n:
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def _span(text: str, quote: str) -> tuple[int, int] | None:
    """摘录在原文里的起止下标（容忍空白和全半角差异）"""
    i = text.find(quote)
    if i >= 0:
        return i, i + len(quote)
    nt, idx = _norm_map(text)
    q = norm(quote)
    j = nt.find(q)
    if j < 0 or not q:
        return None
    return idx[j], idx[j + len(q) - 1] + 1


def replace_in_runs(runs: list[Any], start: int, end: int, new: str) -> None:
    """把 [start, end) 换成 new：新字放进起点所在的 run（沿用它的格式），后面被覆盖的部分删掉。
    纯插入（start == end）放进插入点前面那个 run，跟着前文的格式走"""
    if not runs:
        return
    pos = 0
    bounds = []
    for r in runs:
        t = r.text or ""
        bounds.append((pos, pos + len(t)))
        pos += len(t)
    if start == end:
        k = next((i for i, (a, b) in enumerate(bounds) if a < start <= b), None)
        if k is None:
            k = next((i for i, (a, b) in enumerate(bounds) if a <= start <= b), len(runs) - 1)
        a, _ = bounds[k]
        t = runs[k].text or ""
        runs[k].text = t[:start - a] + new + t[start - a:]
        return
    placed = False
    for r, (a, b) in zip(runs, bounds):
        if b <= start or a >= end:
            continue
        t = r.text or ""
        lo, hi = max(start, a) - a, min(end, b) - a
        if not placed:
            r.text = t[:lo] + new + t[hi:]
            placed = True
        else:
            r.text = t[:lo] + t[hi:]
    if not placed:
        runs[-1].text = (runs[-1].text or "") + new


def _set_para_text(para: Para, kind: str, new_text: str) -> None:
    """整段换掉（没有 run 的空段，或摘录就是整段）"""
    if para.runs:
        para.runs[0].text = new_text
        for r in para.runs[1:]:
            r.text = ""
        return
    p = para.extra.get("p")
    if p is not None:
        if kind == "docx":
            p.add_run(new_text)
        else:
            p.add_run().text = new_text


def apply_edit(kind: str, paras: list[Para], quote: str, new: str, *, before: str = "", after: str = "",
               where: str = "") -> dict:
    """改一处：返回 {ok, where, old, new} 或 {ok: False, error}"""
    i, err = locate(paras, quote, before=before, after=after, where=where)
    if i < 0:
        return {"ok": False, "error": err, "quote": quote[:60]}
    para = paras[i]
    full = para.text
    sp = _span(full, quote)
    if sp is None:
        return {"ok": False, "error": "原文里找不到这段文字", "quote": quote[:60]}
    old = full[sp[0]:sp[1]]
    if not para.runs:
        _set_para_text(para, kind, full[:sp[0]] + new + full[sp[1]:])
    else:
        # 只换真正变了的那几个字：整段改一个字时，前后没变的部分连同它们的格式都不动
        pre = 0
        while pre < min(len(old), len(new)) and old[pre] == new[pre]:
            pre += 1
        suf = 0
        while suf < min(len(old), len(new)) - pre and old[len(old) - 1 - suf] == new[len(new) - 1 - suf]:
            suf += 1
        if old != new:
            replace_in_runs(para.runs, sp[0] + pre, sp[1] - suf, new[pre:len(new) - suf])
    return {"ok": True, "where": para.where, "old": old, "new": new}


def _c14n(data: bytes, unordered: bool = False) -> bytes | None:
    """规范化后的 XML；unordered 时子元素按内容排序（.rels 和 [Content_Types].xml 的条目顺序没有意义）"""
    try:
        from lxml import etree
        root = etree.fromstring(data)
        if unordered:
            kids = sorted(root, key=lambda e: etree.tostring(e, method="c14n"))
            for k in list(root):
                root.remove(k)
            root.extend(kids)
        return etree.tostring(root, method="c14n")
    except Exception:  # noqa: BLE001
        return None


def _union_types(old: bytes, new: bytes) -> bytes:
    """[Content_Types].xml：原件里有、库存盘时丢掉的声明补回去（比如大写扩展名 JPG）"""
    try:
        from lxml import etree
        a, b = etree.fromstring(old), etree.fromstring(new)
        have = {(e.tag, e.get("Extension") or e.get("PartName")) for e in b}
        for e in a:
            if (e.tag, e.get("Extension") or e.get("PartName")) not in have:
                b.append(e)
        return etree.tostring(b, xml_declaration=True, encoding="UTF-8", standalone=True)
    except Exception:  # noqa: BLE001
        return new


def _same_xml(name: str, old: bytes, new: bytes) -> bool:
    if not name.endswith((".xml", ".rels")):
        return False
    unordered = name.endswith(".rels") or name == "[Content_Types].xml"
    a = _c14n(old, unordered)
    return a is not None and a == _c14n(new, unordered)


def _merge_untouched(orig: Path, saved: Path, out: Path) -> None:
    """库存盘会把每个 XML 部件重新序列化一遍：内容没变的部件从原包原样拷回，
    这样原件里没改的页、样式、母版逐字节不变，只有真改过的部件换新"""
    import zipfile
    with zipfile.ZipFile(orig) as a, zipfile.ZipFile(saved) as b, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as o:
        a_names = {i.filename for i in a.infolist()}
        for info in b.infolist():
            if info.filename.endswith("/"):
                continue
            new = b.read(info.filename)
            if info.filename == "[Content_Types].xml" and info.filename in a_names:
                new = _union_types(a.read(info.filename), new)
            if info.filename in a_names:
                old = a.read(info.filename)
                if old == new or _same_xml(info.filename, old, new):
                    o.writestr(a.getinfo(info.filename), old)
                    continue
            o.writestr(info, new)


def _dirty_parts(doc) -> dict[str, bytes] | None:
    """只改了文字时，变的只是几个 XML 部件：直接把它们序列化出来，不用整包重存（大 PPT 整包存要好几秒）。
    部件之间有增删（新建了批注、关系变了）就返回 None，走整包存"""
    from lxml import etree
    pkg = doc.part.package
    out: dict[str, bytes] = {}
    for part in pkg.iter_parts():
        el = getattr(part, "_element", None)
        if el is None:
            continue
        orig = getattr(part, "_yip_orig", None)
        if orig is None:
            return None
        now = etree.tostring(el, method="c14n")
        if now != orig:
            out[str(part.partname).lstrip("/")] = part.blob
    return out


def mark_clean(doc) -> None:
    """记下每个 XML 部件打开时的样子，存盘时比对出改了哪几个"""
    from lxml import etree
    for part in doc.part.package.iter_parts():
        el = getattr(part, "_element", None)
        if el is not None:
            part._yip_orig = etree.tostring(el, method="c14n")


def _write_parts(p: Path, parts: dict[str, bytes], out: Path) -> None:
    """换掉几个部件，其余条目连压缩后的字节一起原样搬过去：94 MB 的 PPT 不用把每张图解压再压一遍"""
    import struct
    import zipfile
    import zlib
    with zipfile.ZipFile(p) as a:
        infos = [i for i in a.infolist() if not i.filename.endswith("/")]
        if not set(parts) <= {i.filename for i in infos}:
            raise KeyError("部件对不上")
        if any(i.flag_bits & 0x1 for i in infos):
            raise ValueError("加密的包不处理")
    central = []
    with open(p, "rb") as src, open(out, "wb") as dst:
        for info in infos:
            name = info.filename.encode("utf-8") if info.flag_bits & 0x800 else info.filename.encode("cp437")
            if info.filename in parts:
                raw = parts[info.filename]
                co = zlib.compressobj(6, zlib.DEFLATED, -15)
                data = co.compress(raw) + co.flush()
                method, crc, csize, usize = 8, zlib.crc32(raw), len(data), len(raw)
                flags = info.flag_bits & 0x800
            else:
                src.seek(info.header_offset)
                hdr = src.read(30)
                n_len, x_len = struct.unpack("<HH", hdr[26:30])
                src.seek(info.header_offset + 30 + n_len + x_len)
                data = src.read(info.compress_size)
                method, crc, csize, usize = info.compress_type, info.CRC, info.compress_size, info.file_size
                flags = info.flag_bits & ~0x8  # 不再带数据描述符，大小写在头里
            if csize >= 0xFFFFFFFF or usize >= 0xFFFFFFFF or dst.tell() >= 0xFFFFFFFF:
                raise ValueError("超大包走整包存")
            off = dst.tell()
            dt = info.date_time
            dtime = (dt[3] << 11) | (dt[4] << 5) | (dt[5] // 2)
            ddate = ((dt[0] - 1980) << 9) | (dt[1] << 5) | dt[2]
            dst.write(struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, flags, method, dtime, ddate, crc, csize, usize,
                                  len(name), 0))
            dst.write(name)
            dst.write(data)
            central.append(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, flags, method, dtime, ddate, crc,
                                       csize, usize, len(name), 0, 0, 0, 0, info.external_attr, off) + name)
        cd_off = dst.tell()
        for c in central:
            dst.write(c)
        cd_size = dst.tell() - cd_off
        if len(central) >= 0xFFFF:
            raise ValueError("条目太多走整包存")
        dst.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(central), len(central), cd_size, cd_off, 0))
    with zipfile.ZipFile(out) as chk:  # 写完自检：每个换过的部件都能读回原样
        for k, v in parts.items():
            if chk.read(k) != v:
                raise ValueError("写回自检没过")


def save_doc(kind: str, doc, p: Path) -> None:
    """先写临时文件再换名：写一半崩了也不会把原件弄坏"""
    tmp = p.with_name(f".{p.stem}.yip-tmp{p.suffix}")
    merged = p.with_name(f".{p.stem}.yip-merge{p.suffix}")
    try:
        parts = _dirty_parts(doc)
        if parts is not None:
            try:
                _write_parts(p, parts, merged)
                merged.replace(p)
                return
            except Exception:  # noqa: BLE001  拼不起来就走整包存
                merged.unlink(missing_ok=True)
        doc.save(str(tmp))
        try:
            _merge_untouched(p, tmp, merged)
            merged.replace(p)
        except Exception:  # noqa: BLE001  拼不起来就整包换，至少内容是对的
            tmp.replace(p)
    finally:
        tmp.unlink(missing_ok=True)
        merged.unlink(missing_ok=True)


# ---------- Excel：直接改单元格 XML ----------
# openpyxl 存盘会丢掉所有公式的缓存值（别的表格打开显示空白），所以 Excel 不经它存，只改命中的那几格
_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _sheet_parts(z) -> dict[str, str]:
    from lxml import etree
    wb = etree.fromstring(z.read("xl/workbook.xml"))
    rels = etree.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    rid2t = {r.get("Id"): r.get("Target") for r in rels}
    out = {}
    for s in wb.iter(f"{{{_NS_MAIN}}}sheet"):
        t = rid2t.get(s.get(f"{{{_NS_REL}}}id")) or ""
        t = t.lstrip("/")
        out[s.get("name")] = t if t.startswith("xl/") else f"xl/{t}"
    return out


def _set_cell_xml(sheet_xml: bytes, coord: str, value: Any) -> bytes:
    from lxml import etree
    root = etree.fromstring(sheet_xml)
    m = f"{{{_NS_MAIN}}}"
    cell = next((c for c in root.iter(f"{m}c") if c.get("r") == coord), None)
    if cell is None:
        raise ValueError(f"找不到单元格 {coord}")
    for ch in list(cell):
        if ch.tag in (f"{m}v", f"{m}is", f"{m}f"):
            cell.remove(ch)
    if value is None:
        cell.attrib.pop("t", None)
    elif isinstance(value, (int, float)):
        cell.attrib.pop("t", None)
        v = etree.SubElement(cell, f"{m}v")
        v.text = repr(value) if isinstance(value, float) else str(value)
    else:
        cell.set("t", "inlineStr")
        is_ = etree.SubElement(cell, f"{m}is")
        t = etree.SubElement(is_, f"{m}t")
        t.text = str(value)
        if t.text != t.text.strip():
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _calc_on_load(wb_xml: bytes) -> bytes:
    """改了数，公式的缓存值就旧了：让 Excel / WPS 打开时整本重算一遍"""
    from lxml import etree
    root = etree.fromstring(wb_xml)
    m = f"{{{_NS_MAIN}}}"
    calc = root.find(f"{m}calcPr")
    if calc is None:
        # 规范里 calcPr 排在 sheets / definedNames 之后、oleSize / extLst 这些之前
        calc = etree.Element(f"{m}calcPr")
        after = [root.find(f"{m}{t}") for t in ("definedNames", "externalReferences", "functionGroups", "sheets")]
        anchor = next((a for a in after if a is not None), None)
        if anchor is not None:
            anchor.addnext(calc)
        else:
            root.append(calc)
    calc.set("fullCalcOnLoad", "1")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _edit_xlsx(p: Path, edits: list[dict]) -> dict:
    import zipfile
    from openpyxl import load_workbook
    wb = load_workbook(str(p), data_only=False)  # 只用来定位，不存
    paras = paras_of("xlsx", wb)
    results, patch = [], {}
    for e in edits:
        q = str(e.get("quote") or "")
        i, err = locate(paras, q, before=str(e.get("before") or ""), after=str(e.get("after") or ""),
                        where=str(e.get("where") or ""))
        if i < 0:
            results.append({"ok": False, "error": err, "quote": q[:60]})
            continue
        para = paras[i]
        full = para.text
        sp = _span(full, q)
        new = str(e.get("new") if e.get("new") is not None else "")
        nxt = full[:sp[0]] + new + full[sp[1]:] if sp else new
        cell = para.extra["cell"]
        patch[(cell.parent.title, cell.coordinate)] = _cell_value(nxt)
        para.runs[0].text = nxt  # 内存里也改掉，后面几处按新值定位
        results.append({"ok": True, "where": para.where, "old": full[sp[0]:sp[1]] if sp else full, "new": new})
    if patch:
        tmp = p.with_name(f".{p.stem}.yip-tmp{p.suffix}")
        try:
            with zipfile.ZipFile(p) as z, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as o:
                parts = _sheet_parts(z)
                by_part: dict[str, list] = {}
                for (sheet, coord), v in patch.items():
                    by_part.setdefault(parts[sheet], []).append((coord, v))
                for info in z.infolist():
                    data = z.read(info.filename)
                    for coord, v in by_part.get(info.filename, []):
                        data = _set_cell_xml(data, coord, v)
                    if info.filename == "xl/workbook.xml":
                        data = _calc_on_load(data)
                    o.writestr(info, data)
            tmp.replace(p)
        finally:
            tmp.unlink(missing_ok=True)
    return {"results": results, "changed": sum(1 for r in results if r["ok"])}


def edit_file(p: Path, edits: list[dict]) -> dict:
    """按原文改一个 Office 文件。edits: [{quote, new, before?, after?, where?}]；全部失败就不写盘"""
    if kind_of(p) == "xlsx":
        return _edit_xlsx(p, edits)
    kind, doc = open_doc(p)
    paras = paras_of(kind, doc)
    results = []
    for e in edits:
        q = str(e.get("quote") or "")
        new = str(e.get("new") if e.get("new") is not None else "")
        r = apply_edit(kind, paras, q, new, before=str(e.get("before") or ""), after=str(e.get("after") or ""),
                       where=str(e.get("where") or ""))
        results.append(r)
        if r["ok"]:
            paras = paras_of(kind, doc)  # 改完重新取，下标和文字都按新的算
    if any(r["ok"] for r in results):
        save_doc(kind, doc, p)
    return {"results": results, "changed": sum(1 for r in results if r["ok"])}


# ---------- Word 原生批注 ----------
def word_comments(p: Path) -> list[dict]:
    """读 Word 里别人用 Word / WPS 写的批注：作者、内容、批注圈住的原文"""
    from docx import Document
    from docx.oxml.ns import qn
    d = Document(str(p))
    try:
        by_id = {str(c.comment_id): c for c in d.comments}
    except Exception:  # noqa: BLE001
        return []
    if not by_id:
        return []
    quotes: dict[str, list[str]] = {}
    where: dict[str, str] = {}
    open_ids: list[str] = []
    for w, para in _docx_paras(d):
        for el in para._p.iter():
            tag = el.tag
            if tag == qn("w:commentRangeStart"):
                cid = el.get(qn("w:id"))
                open_ids.append(cid)
                where.setdefault(cid, w)
                quotes.setdefault(cid, [])
            elif tag == qn("w:commentRangeEnd"):
                cid = el.get(qn("w:id"))
                if cid in open_ids:
                    open_ids.remove(cid)
            elif tag == qn("w:t") and open_ids:
                for cid in open_ids:
                    quotes[cid].append(el.text or "")
            elif tag == qn("w:commentReference"):
                cid = el.get(qn("w:id"))
                if cid not in quotes:  # WPS 常只留一个插入点、不圈范围：拿这一整段当原文
                    quotes[cid] = [para.text]
                    where[cid] = w
    out = []
    for cid, c in by_id.items():
        out.append({
            "word_id": cid,
            "author": c.author or "",
            "comment": (c.text or "").strip(),
            "quote": "".join(quotes.get(cid, [])).strip()[:500],
            "where": where.get(cid, ""),
            "at": c.timestamp.isoformat() if getattr(c, "timestamp", None) else "",
        })
    return out


def add_word_comments(p: Path, items: list[dict], author: str = "Yip") -> list[dict]:
    """把批注写成 Word 原生批注：用 Word / WPS 打开能在右边看到。items: [{quote, comment, before?, after?, where?}]"""
    kind, doc = open_doc(p)
    if kind != "docx":
        raise ValueError("只有 Word 能写原生批注")
    res = []
    for it in items:
        paras = paras_of(kind, doc)
        i, err = locate(paras, str(it.get("quote") or ""), before=str(it.get("before") or ""),
                        after=str(it.get("after") or ""), where=str(it.get("where") or ""))
        if i < 0:
            res.append({"ok": False, "error": err})
            continue
        para = paras[i]
        runs = _isolate_runs(para, str(it.get("quote") or ""))
        if not runs:
            res.append({"ok": False, "error": "这段文字没有可挂批注的位置"})
            continue
        c = doc.add_comment(runs, text=str(it.get("comment") or ""), author=author, initials=author[:2])
        res.append({"ok": True, "where": para.where, "word_id": str(c.comment_id)})
    if any(r["ok"] for r in res):
        save_doc(kind, doc, p)
    return res


def _isolate_runs(para: Para, quote: str) -> list[Any]:
    """把摘录单独切成几个 run（样式照抄），批注就只圈住这几个字"""
    import copy
    full = para.text
    sp = _span(full, quote)
    if sp is None or not para.runs:
        return list(para.runs)
    start, end = sp
    picked = []
    pos = 0
    for r in list(para.runs):
        t = r.text or ""
        a, b = pos, pos + len(t)
        pos = b
        if b <= start or a >= end:
            continue
        lo, hi = max(start, a) - a, min(end, b) - a
        el = r._r
        if hi < len(t):  # 后半截拆出去
            tail = copy.deepcopy(el)
            el.addnext(tail)
            r.text = t[:hi]
            type(r)(tail, r._parent).text = t[hi:]
        if lo > 0:  # 前半截拆出去
            head = copy.deepcopy(el)
            el.addprevious(head)
            type(r)(head, r._parent).text = t[:lo]
            r.text = (r.text or "")[lo:]
        picked.append(r)
    return picked


def xlsx_grid(p: Path, max_rows: int = 300, max_cols: int = 40, max_sheets: int = 12) -> list[dict]:
    """Excel 表格视图：显示值优先用缓存的计算结果；没缓存（脚本生成、没被 Excel 存过）就显示公式并标出来"""
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    vals = load_workbook(str(p), read_only=True, data_only=True)
    forms = load_workbook(str(p), read_only=True, data_only=False)
    out = []
    try:
        for ws_v, ws_f in list(zip(vals.worksheets, forms.worksheets))[:max_sheets]:
            rows = []
            width = 0
            for rv, rf in zip(ws_v.iter_rows(max_row=max_rows, max_col=max_cols, values_only=True),
                              ws_f.iter_rows(max_row=max_rows, max_col=max_cols, values_only=True)):
                row = []
                for v, f in zip(rv, rf):
                    is_f = isinstance(f, str) and f.startswith("=")
                    if is_f and v is None:
                        row.append({"v": f, "f": f, "nocache": True})
                    elif is_f:
                        row.append({"v": _fmt(v), "f": f})
                    else:
                        row.append({"v": _fmt(v)})
                while row and not row[-1]["v"]:
                    row.pop()
                width = max(width, len(row))
                rows.append(row)
            while rows and not rows[-1]:
                rows.pop()
            out.append({"name": ws_v.title, "cols": [get_column_letter(i) for i in range(1, max(width, 1) + 1)],
                        "rows": rows, "truncated": (ws_v.max_row or 0) > max_rows or (ws_v.max_column or 0) > max_cols})
    finally:
        vals.close()
        forms.close()
    return out


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.10g}"
    if hasattr(v, "strftime"):
        s = v.strftime("%Y-%m-%d %H:%M")
        return s[:-6] if s.endswith(" 00:00") else s
    return str(v)


def pdf_outline(p: Path, limit: int = 2000) -> list[dict]:
    """PDF 只读：每页的文字按行给出，批注定位、交给队员时说清是第几页"""
    from pypdf import PdfReader
    out: list[dict] = []
    for i, page in enumerate(PdfReader(str(p)).pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001  个别页抽不出字不挡别的页
            text = ""
        for ln in text.splitlines():
            if ln.strip():
                out.append({"where": f"第 {i} 页", "text": ln.strip()})
                if len(out) >= limit:
                    return out
    return out


def outline(p: Path, limit: int = 400) -> list[dict]:
    """给队员看的结构：每段的位置和文字，改之前先看"""
    kind, doc = open_doc(p)
    out = []
    for para in paras_of(kind, doc):
        t = para.text
        if t.strip():
            out.append({"where": para.where, "text": t})
        if len(out) >= limit:
            break
    return out
