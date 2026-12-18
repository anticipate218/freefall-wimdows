"""Generate and check a small, self-contained Word document without launching Office."""

from __future__ import annotations

import re
import zlib
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml"
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_STYLES = {
    "subtitle": "Subtitle",
    "heading": "Heading1",
    "scene": "Scene",
    "speaker": "Speaker",
    "dialogue": "Dialogue",
    "action": "Action",
    "body": "Normal",
    "bullet": "ListBullet",
    "end": "Ending",
}


def _style(
    style: str,
    name: str,
    size: int,
    *,
    bold: bool = False,
    keep: bool = False,
    center: bool = False,
    outline: bool = False,
    inset: int = 0,
    before: int = 0,
    after: int = 100,
    color: str = "000000",
    font: str = "Microsoft YaHei",
    following: str = "Normal",
) -> str:
    """Word uses half-points for type, twips for spacing and indents."""
    default = ' w:default="1"' if style == "Normal" else ""
    base = "" if default else '<w:basedOn w:val="Normal"/>'
    pagination = "<w:keepNext/><w:keepLines/>" if keep else ""
    indent = f'<w:ind w:left="{inset}" w:right="{inset}"/>' if inset else ""
    align = '<w:jc w:val="center"/>' if center else ""
    level = '<w:outlineLvl w:val="0"/>' if outline else ""
    return (
        f'<w:style w:type="paragraph" w:styleId="{style}"{default}>'
        f'<w:name w:val="{name}"/>{base}<w:next w:val="{following}"/><w:qFormat/>'
        f"<w:pPr>{pagination}<w:widowControl/>"
        f'<w:spacing w:before="{before}" w:after="{after}" w:line="300" w:lineRule="auto"/>'
        f"{indent}{align}{level}</w:pPr>"
        f'<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="{font}"/>'
        f'{"<w:b/>" if bold else ""}<w:color w:val="{color}"/><w:sz w:val="{size}"/>'
        '<w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:style>'
    )


_STYLE_SHEET = "".join(
    [
        f'<w:styles xmlns:w="{_W}">',
        _style("Normal", "Normal", 24, font="SimSun"),
        _style("Title", "Title", 44, bold=True, keep=True, center=True, after=160),
        _style("Subtitle", "Subtitle", 22, keep=True, center=True, after=240),
        _style("Heading1", "heading 1", 32, bold=True, keep=True, outline=True, before=240, after=140),
        _style("Scene", "场次", 28, bold=True, keep=True, outline=True, before=220, following="Action"),
        _style("Speaker", "角色", 22, bold=True, keep=True, inset=720, before=80, after=20, following="Dialogue"),
        _style("Dialogue", "对白", 24, inset=720, font="SimSun"),
        _style("Action", "动作", 21, color="485461"),
        _style("ListBullet", "List Bullet", 24, font="SimSun", following="ListBullet"),
        _style("Ending", "剧终", 24, bold=True, center=True, before=220),
        _style("Footer", "footer", 18, center=True, color="485461", after=0, following="Footer"),
        "</w:styles>",
    ]
)

_STATIC = {
    "[Content_Types].xml": (
        f'<Types xmlns="{_PACKAGE}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{_MIME}.document.main+xml"/>'
        f'<Override PartName="/word/styles.xml" ContentType="{_MIME}.styles+xml"/>'
        f'<Override PartName="/word/numbering.xml" ContentType="{_MIME}.numbering+xml"/>'
        f'<Override PartName="/word/footer1.xml" ContentType="{_MIME}.footer+xml"/></Types>'
    ),
    "_rels/.rels": (
        f'<Relationships xmlns="{_PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{_R}/officeDocument" Target="word/document.xml"/></Relationships>'
    ),
    "word/_rels/document.xml.rels": (
        f'<Relationships xmlns="{_PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{_R}/styles" Target="styles.xml"/>'
        f'<Relationship Id="rId2" Type="{_R}/numbering" Target="numbering.xml"/>'
        f'<Relationship Id="rId3" Type="{_R}/footer" Target="footer1.xml"/></Relationships>'
    ),
    "word/styles.xml": _STYLE_SHEET,
    "word/numbering.xml": (
        f'<w:numbering xmlns:w="{_W}"><w:abstractNum w:abstractNumId="0">'
        '<w:multiLevelType w:val="singleLevel"/><w:lvl w:ilvl="0">'
        '<w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/>'
        '<w:pPr><w:tabs><w:tab w:val="num" w:pos="480"/></w:tabs><w:ind w:left="480" w:hanging="360"/></w:pPr>'
        '<w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/></w:rPr></w:lvl></w:abstractNum>'
        '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>'
    ),
    "word/footer1.xml": (
        f'<w:ftr xmlns:w="{_W}"><w:p><w:pPr><w:pStyle w:val="Footer"/></w:pPr>'
        '<w:fldSimple w:instr=" PAGE "><w:r><w:t>1</w:t></w:r></w:fldSimple></w:p></w:ftr>'
    ),
}


def _paragraph(style: str, text: str) -> str:
    if not isinstance(text, str) or not text.strip() or _INVALID.search(text):
        raise ValueError("文档中有空白段落或 Word 不支持的字符。")
    numbering = ""
    if style == "ListBullet":
        numbering = '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
    # Only text originates in the model. Escaping precedes insertion of Word's own line and tab elements.
    content = escape(text.replace("\r\n", "\n").replace("\r", "\n"))
    content = content.replace("\n", '</w:t><w:br/><w:t xml:space="preserve">')
    content = content.replace("\t", '</w:t><w:tab/><w:t xml:space="preserve">')
    return (
        f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{numbering}</w:pPr>'
        f'<w:r><w:t xml:space="preserve">{content}</w:t></w:r></w:p>'
    )


def _parts(title: str, blocks: list[tuple[str, str]]) -> dict[str, bytes]:
    if not blocks:
        raise ValueError("文档缺少正文。")
    paragraphs = [_paragraph("Title", title)]
    for tag, text in blocks:
        if tag not in _STYLES:
            raise ValueError("无法识别文档段落类型。")
        paragraphs.append(_paragraph(_STYLES[tag], text))
    document = (
        f'<w:document xmlns:w="{_W}" xmlns:r="{_R}"><w:body>{"".join(paragraphs)}'
        '<w:sectPr><w:footerReference w:type="default" r:id="rId3"/>'
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1300" w:right="1440" w:bottom="1300" w:left="1440" '
        'w:header="650" w:footer="650" w:gutter="0"/></w:sectPr></w:body></w:document>'
    )
    return {name: xml.encode("utf-8") for name, xml in {**_STATIC, "word/document.xml": document}.items()}


def render(title: str, blocks: list[tuple[str, str]]) -> bytes:
    """Serialize the supplied paragraphs to a reproducible A4 DOCX."""
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in _parts(title, blocks).items():
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def verify(data: bytes, title: str, blocks: list[tuple[str, str]]) -> None:
    """Check a freshly saved file, before Word can rewrite its XML or page fields."""
    expected = _parts(title, blocks)
    error = "Word 文档校验失败，请重新生成。"
    try:
        with ZipFile(BytesIO(data)) as archive:
            # Exact member and size checks reject duplicates, extra parts and oversized payloads before decompression.
            if sorted(archive.namelist()) != sorted(expected):
                raise ValueError(error)
            for name, part in expected.items():
                member = archive.getinfo(name)
                if (
                    member.file_size != len(part)
                    or member.compress_type != ZIP_DEFLATED
                    or archive.read(member) != part
                ):
                    raise ValueError(error)
    except (BadZipFile, EOFError, RuntimeError, zlib.error) as exc:
        raise ValueError(error) from exc
