"""Turn the results of earlier workflow steps into new, self-contained local files."""

from __future__ import annotations

import html
import os
import re
import tempfile
import unicodedata
from io import BytesIO
from pathlib import Path
from threading import Event
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import win_docx

Sections = list[tuple[str, str]]
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_CAPACITY = re.compile(r"([A-Z] 盘|内存)可用 ([0-9]{1,12}\.[0-9]) / ([0-9]{1,12}\.[0-9]) GiB · 已用 ([0-9]{1,3})%")


def _capacity(line: str):
    """Keep the measured percentage. Recomputing it from rounded sizes loses precision."""
    match = _CAPACITY.fullmatch(line)
    if match and float(match[2]) <= float(match[3]) and int(match[4]) <= 100:
        return match.groups()
    return None


_CSS = """
*{box-sizing:border-box}
:root{font:16px/1.65 "Segoe UI","Microsoft YaHei UI",sans-serif;color:#192944;background:#f3f6fb;
      font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{max-width:900px;margin:auto;padding:clamp(18px,5vw,56px) 20px}
header{display:flex;align-items:center;color:#445b77;gap:12px;font-size:14px}
strong{color:#264eac;font-weight:700;letter-spacing:.02em}
strong:before{content:"";display:inline-block;width:14px;height:14px;margin-right:8px;border:4px solid #3466d9;
              border-radius:50%;box-sizing:border-box;vertical-align:-1px}
h1{font-size:clamp(27px,4vw,38px);line-height:1.35;margin:18px 0 30px;letter-spacing:-.02em}
section{margin:18px 0;border:1px solid #dae2ef;border-radius:18px;padding:clamp(16px,4vw,30px);
        background:white;box-shadow:0 4px 14px #1e396505}
h2{margin:0 0 12px;font-weight:600;font-size:20px}
h2 span{display:inline-block;margin-right:12px;font:600 15px 'Segoe UI',sans-serif;color:#3158bd;vertical-align:2px}
p{margin:6px 0;white-space:pre-wrap}
.row{display:grid;grid-template-columns:60px 1fr 86px;gap:12px;align-items:center;padding:12px 0;break-inside:avoid}
.row+.row{border-top:1px solid #ebf0f7}
small{display:block;font-size:14px;color:#586d88}
b{font-weight:600}
.rate{text-align:right;color:#2851ad}
.bar{display:block;height:9px;background:#e4eaf5;border-radius:8px;overflow:hidden;margin-top:7px}
.bar i{display:block;height:100%;border-radius:8px;background:#4874db}
.high .bar i{background:#cb611d}
.high .rate{color:#a64910}
@media(max-width:530px){.row{grid-template-columns:1fr auto;gap:6px}.sizes{grid-area:2/1/3/3}}
@media print{:root{background:#fff;print-color-adjust:exact}main{padding:0}h2{break-after:avoid}}
"""


def _web(title: str, sections: Sections) -> bytes:
    title = html.escape(title)
    page = [
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">",
        f"<title>{title} · Freefall</title><style>{_CSS}</style></head><body><main>",
        f"<header><strong>Freefall</strong>本机任务报告</header><h1>{title}</h1>",
    ]
    for index, (label, body) in enumerate(sections, 1):
        page.append(f"<section><h2><span>{index:02d}</span>{html.escape(label)}</h2>")
        for line in body.split("\n"):
            if data := _capacity(line):
                item, free, total, used = data
                status = " high" if int(used) >= 90 else ""
                page.append(
                    f'<div class="row{status}"><b>{item}</b><div class="sizes">'
                    f"<small>可用 {free} / {total} GiB</small>"
                    f'<span class="bar" aria-hidden="true"><i style="width:{used}%"></i></span></div>'
                    f'<b class="rate">已用 {used}%</b></div>'
                )
            elif re.fullmatch(r"PowerShell · [0-9.]+ 秒", line):
                page.append(f"<small>{html.escape(line)}</small>")
            else:
                page.append(f"<p>{html.escape(line) or '<br>'}</p>")
        page.append("</section>")
    page.append("</main></body></html>")
    return "".join(page).encode()


_XL = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_STYLES = f"""<styleSheet xmlns="{_XL}">
<fonts count="3">
<font><sz val="11"/><color rgb="FF1E324E"/><name val="Microsoft YaHei"/></font>
<font><b/><sz val="15"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font>
<font><b/><sz val="11"/><color rgb="FF264EAC"/><name val="Microsoft YaHei"/></font>
</fonts>
<fills count="4">
<fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FF1B3456"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFEEF4FF"/></patternFill></fill>
</fills>
<borders count="1"><border/></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="5">
<xf xfId="0" fontId="0" fillId="0" borderId="0" numFmtId="0" applyAlignment="1">
<alignment vertical="center" wrapText="1"/></xf>
<xf xfId="0" fontId="1" fillId="2" borderId="0" numFmtId="0" applyFont="1" applyFill="1" applyAlignment="1">
<alignment vertical="center" wrapText="1"/></xf>
<xf xfId="0" fontId="2" fillId="3" borderId="0" numFmtId="0" applyFont="1" applyFill="1" applyAlignment="1">
<alignment vertical="center" wrapText="1"/></xf>
<xf xfId="0" fontId="0" fillId="0" borderId="0" numFmtId="2" applyNumberFormat="1"/>
<xf xfId="0" fontId="0" fillId="0" borderId="0" numFmtId="9" applyNumberFormat="1"/>
</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""
_STATIC = {
    "[Content_Types].xml": (
        f'<Types xmlns="{_PKG}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{_MIME}.sheet.main+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{_MIME}.styles+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{_MIME}.worksheet+xml"/></Types>'
    ),
    "_rels/.rels": (
        f'<Relationships xmlns="{_PKG}/relationships">'
        f'<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    ),
    "xl/workbook.xml": (
        f'<workbook xmlns="{_XL}" xmlns:r="{_REL}"><sheets>'
        '<sheet name="任务结果" sheetId="1" r:id="rId1"/></sheets></workbook>'
    ),
    "xl/_rels/workbook.xml.rels": (
        f'<Relationships xmlns="{_PKG}/relationships">'
        f'<Relationship Id="rId1" Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{_REL}/styles" Target="styles.xml"/></Relationships>'
    ),
    "xl/styles.xml": _STYLES,
}


def _string(ref: str, text: str, style: int = 0) -> str:
    if len(text.encode("utf-16-le")) > 2 * 32767:
        raise ValueError("单项内容超过 Excel 的单元格长度限制，请拆分后重试。")
    # Excel interprets _xNNNN_ escapes even in a literal inline string.
    literal = re.sub(r"_(?=x[0-9a-fA-F]{4}_)", "_x005F_", html.escape(text, quote=False))
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{literal}</t></is></c>'


def _sheet(title: str, sections: Sections) -> str:
    if sum(body.count("\n") + 1 for _, body in sections) > 1048574:
        raise ValueError("结果超出 Excel 工作表行数限制。")
    items = [(label, line, _capacity(line)) for label, body in sections for line in body.split("\n")]
    # Compact two-column layout unless at least one record contains measurements.
    measured = any(data for _, _, data in items)
    widths = (23, 13, 15, 15, 14, 54) if measured else (24, 85)
    names = ("来源", "项目", "可用 GiB", "总计 GiB", "已用", "查询结果") if measured else ("来源", "内容")
    end = "F" if measured else "B"
    cols = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths, 1))
    heads = "".join(_string(col + "2", name, 2) for col, name in zip("ABCDEF", names))
    rows = [
        f'<worksheet xmlns="{_XL}"><sheetViews><sheetView workbookViewId="0" showGridLines="0">'
        '<pane ySplit="2" topLeftCell="A3" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>',
        f'<cols>{cols}</cols><sheetData><row r="1" ht="38" customHeight="1">{_string("A1", title, 1)}</row>',
        f'<row r="2" ht="28" customHeight="1">{heads}</row>',
    ]
    for n, (label, line, data) in enumerate(items, 3):
        cells = [_string(f"A{n}", label)]
        if data:
            name, free, total, used = data
            cells.extend(
                [
                    _string(f"B{n}", name),
                    f'<c r="C{n}" s="3"><v>{free}</v></c>',
                    f'<c r="D{n}" s="3"><v>{total}</v></c>',
                    f'<c r="E{n}" s="4"><v>{int(used) / 100}</v></c>',
                ]
            )
        cells.append(_string(f"{end}{n}", line))
        rows.append(f'<row r="{n}">{"".join(cells)}</row>')
    rows.append(
        f'</sheetData><autoFilter ref="A2:{end}{len(items) + 2}"/>'
        f'<mergeCells count="1"><mergeCell ref="A1:{end}1"/></mergeCells>'
    )
    if measured:
        rows.append(
            f'<conditionalFormatting sqref="E3:E{len(items) + 2}"><cfRule type="dataBar" priority="1">'
            '<dataBar minLength="0" maxLength="100"><cfvo type="num" val="0"/><cfvo type="num" val="1"/>'
            '<color rgb="FF77C5EC"/></dataBar></cfRule></conditionalFormatting>'
        )
    return "".join(rows) + "</worksheet>"


def _workbook(title: str, sections: Sections) -> bytes:
    parts = {**_STATIC, "xl/worksheets/sheet1.xml": _sheet(title, sections)}
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for key, part in parts.items():
            archive.writestr(ZipInfo(key), part.encode(), compress_type=ZIP_DEFLATED)
    with ZipFile(output) as archive:
        for key, part in parts.items():
            data = archive.read(key)
            if data != part.encode():
                raise ValueError("工作簿校验失败。")
            ElementTree.fromstring(data)
    return output.getvalue()


def _render(kind: str, title: str, sections: Sections) -> bytes:
    if kind == "html":
        return _web(title, sections)
    if kind == "txt":
        return (
            ("\n\n".join([title, *(f"{name}\n{text}" for name, text in sections)]) + "\n")
            .replace("\n", "\r\n")
            .encode("utf-8-sig")
        )
    if kind == "xlsx":
        return _workbook(title, sections)
    if kind == "docx":
        blocks = []
        for name, body in sections:
            blocks.append(("heading", name))
            blocks.extend(("body", line) for line in body.split("\n") if line.strip())
        data = win_docx.render(title, blocks)
        win_docx.verify(data, title, blocks)
        return data
    raise ValueError("请选择 Excel、Word、网页或纯文本格式。")


def _validate(text: str) -> str:
    if not isinstance(text, str) or not text.strip() or _INVALID.search(text):
        raise ValueError("结果为空或含无效字符，无法生成报告。")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _check(cancel: Event) -> None:
    if cancel.is_set():
        raise InterruptedError("已停止导出。")


def create(directory: Path, kind: str, title: str, sections: Sections, cancel: Event) -> Path:
    """Only publish verified bytes. A title can never supply a path or an extension."""
    _check(cancel)
    if not sections:
        raise ValueError("没有可导出的任务结果。")
    title = _validate(title)
    sections = [(_validate(label), _validate(body)) for label, body in sections]
    data = _render(kind, title, sections)
    _check(cancel)
    base = " ".join(re.sub(r"[^\w\u3400-\u9fff \-·]", " ", unicodedata.normalize("NFKC", title)).split())[:54].strip()
    base = base or "本机任务报告"
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM\d|LPT\d", base, re.I):
        base = "报告 " + base
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=directory, prefix=".freefall-", suffix=".tmp")
    stage = Path(name)
    published = False
    owned = None
    try:
        with os.fdopen(fd, "w+b") as stream:
            owned = os.fstat(stream.fileno())
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0)
            if stream.read() != data:
                raise ValueError("文件校验失败，未保存报告。")
        for n in range(1, 1001):
            _check(cancel)
            if not os.path.samestat(owned, stage.lstat()):
                raise ValueError("临时文件已被替换，未保存报告。")
            stem = base if n == 1 else f"{base} ({n})"
            target = directory / f"{stem}.{kind}"
            try:
                if os.name == "nt":
                    stage.rename(target)
                    published = True
                else:
                    os.link(stage, target)
            except FileExistsError:
                continue
            if target.read_bytes() != data:
                raise ValueError("报告已被改动，请重新核对。")
            return target
        raise FileExistsError("同名报告过多，请更改标题。")
    finally:
        if not published and owned is not None:
            try:
                if os.path.samestat(owned, stage.lstat()):
                    stage.unlink()
            except FileNotFoundError:
                pass
