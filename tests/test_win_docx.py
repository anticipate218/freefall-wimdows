"""Word compatibility checks using a ZIP reader and a namespace-aware XML parser."""

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from freefall.win_docx import render, verify

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
TITLE = "冬至的最后一班车"
SCRIPT = [
    ("subtitle", "双人爱情短剧"),
    ("heading", "人物"),
    ("bullet", "宋宁，公交司机。"),
    ("bullet", "江远，修表师。"),
    ("body", "时间是冬至夜。"),
    ("scene", "第一场 车站 外 夜"),
    ("action", "江远把表拨慢一分钟。"),
    ("speaker", "江远"),
    ("dialogue", "  现在，我还赶得上吗？  "),
    ("end", "全剧终"),
]


def _read(data):
    with ZipFile(BytesIO(data)) as archive:
        assert archive.testzip() is None
        return {name: ET.fromstring(archive.read(name)) for name in archive.namelist()}


def test_script_uses_editable_styles_and_real_bullets():
    data = render(TITLE, SCRIPT)
    assert data == render(TITLE, SCRIPT)
    verify(data, TITLE, SCRIPT)
    parts = _read(data)
    doc = parts["word/document.xml"]
    paragraphs = doc.findall(f"{W}body/{W}p")
    assert [p.findtext(f"{W}r/{W}t") for p in paragraphs] == [TITLE] + [text for _, text in SCRIPT]
    styles = {s.get(W + "styleId"): s for s in parts["word/styles.xml"]}
    used = [p.find(f"{W}pPr/{W}pStyle").get(W + "val") for p in paragraphs]
    assert used == [
        "Title",
        "Subtitle",
        "Heading1",
        "ListBullet",
        "ListBullet",
        "Normal",
        "Scene",
        "Action",
        "Speaker",
        "Dialogue",
        "Ending",
    ]
    for style in used:
        assert styles[style].find(f"{W}pPr/{W}widowControl") is not None
    for style in ("Title", "Subtitle", "Heading1", "Scene", "Speaker"):
        assert styles[style].find(f"{W}pPr/{W}keepNext") is not None
    assert styles["Speaker"].find(W + "next").get(W + "val") == "Dialogue"
    assert styles["Normal"].find(f"{W}rPr/{W}rFonts").get(W + "eastAsia")
    assert paragraphs[3].find(f"{W}pPr/{W}numPr/{W}numId").get(W + "val") == "1"
    assert parts["word/numbering.xml"].find(f".//{W}numFmt").get(W + "val") == "bullet"


def test_a4_document_with_only_local_parts_and_dynamic_footer():
    parts = _read(render("会议纪要", [("body", "星期三交付。")]))
    assert {node.get("Target") for node in parts["_rels/.rels"]} == {"word/document.xml"}
    relationships = parts["word/_rels/document.xml.rels"]
    assert all(node.get("TargetMode") is None for node in relationships)
    targets = {node.get("Id"): "word/" + node.get("Target") for node in relationships}
    assert set(targets.values()) == {"word/styles.xml", "word/numbering.xml", "word/footer1.xml"}
    assert set(parts) == {
        "_rels/.rels",
        "[Content_Types].xml",
        "word/document.xml",
        "word/_rels/document.xml.rels",
        *targets.values(),
    }
    assert all("macroEnabled" not in node.get("ContentType") for node in parts["[Content_Types].xml"])
    section = parts["word/document.xml"].find(f"{W}body/{W}sectPr")
    assert section.find(W + "pgSz").attrib == {W + "w": "11906", W + "h": "16838"}
    assert section.find(W + "pgMar").get(W + "left") == "1440"
    footer_id = section.find(W + "footerReference").get(R + "id")
    assert parts[targets[footer_id]].find(f".//{W}fldSimple").get(W + "instr").strip() == "PAGE"


def test_text_cannot_create_word_instructions_or_drop_whitespace():
    title = " A & B <小剧场> 🎬"
    text = '  <w:fldSimple w:instr="PAGE"/> &amp; ]]>\t甲\r\n乙\r丙\n  '
    blocks = [("body", text)]
    data = render(title, blocks)
    verify(data, title, blocks)
    doc = _read(data)["word/document.xml"]
    assert doc.find(f".//{W}fldSimple") is None
    first, second = doc.findall(f"{W}body/{W}p")
    assert first.findtext(f"{W}r/{W}t") == title
    run = second.find(W + "r")
    assert [node.tag for node in run] == [W + tag for tag in ["t", "tab", "t", "br", "t", "br", "t", "br", "t"]]
    assert [node.text for node in run.findall(W + "t")] == [text.split("\t")[0], "甲", "乙", "丙", "  "]
    assert all(t.get("{http://www.w3.org/XML/1998/namespace}space") == "preserve" for t in doc.iter(W + "t"))


@pytest.mark.parametrize("text", ["", "  ", "\t\n", "坏\x00字", "\x0b", "\udfff", "\ufffe", "\uffff"])
def test_rejects_blank_or_invalid_text(text):
    with pytest.raises(ValueError):
        render(text, SCRIPT)
    with pytest.raises(ValueError):
        render(TITLE, [("body", text)])


def test_rejects_missing_body_and_unknown_type():
    with pytest.raises(ValueError):
        render(TITLE, [])
    with pytest.raises(ValueError):
        render(TITLE, [("hyperlink", "外链")])


def test_verify_rejects_wrong_title_content_order_or_style():
    data = render(TITLE, SCRIPT)
    with pytest.raises(ValueError):
        verify(data, "其他", SCRIPT)
    with pytest.raises(ValueError):
        verify(data, TITLE.replace("冬至", "夏至"), SCRIPT)
    for blocks in (SCRIPT[:-1], SCRIPT[::-1], SCRIPT[:-1] + [("end", "未完结")], SCRIPT[:-1] + [("body", "全剧终")]):
        with pytest.raises(ValueError):
            verify(data, TITLE, blocks)


def test_verify_rejects_truncated_and_corrupt_zip():
    data = render(TITLE, SCRIPT)
    for bad in (b"", b"not a docx", data[:-10], data[:70] + b"\x00" * 20 + data[90:]):
        with pytest.raises(ValueError):
            verify(bad, TITLE, SCRIPT)


def test_duplicate_body_part_is_rejected_even_if_last_copy_is_correct():
    data = BytesIO(render(TITLE, SCRIPT))
    with ZipFile(data, "a", ZIP_DEFLATED) as archive, pytest.warns(UserWarning, match="Duplicate name"):
        archive.writestr("word/document.xml", archive.read("word/document.xml"))
    with pytest.raises(ValueError):
        verify(data.getvalue(), TITLE, SCRIPT)


def test_long_document_preserves_every_dialogue():
    blocks = [
        pair
        for index in range(1, 501)
        for pair in [("speaker", "江远" if index % 2 else "宋宁"), ("dialogue", f"第 {index} 次。")]
    ]
    data = render(TITLE, blocks)
    verify(data, TITLE, blocks)
    doc = _read(data)["word/document.xml"]
    assert [t.text for t in doc.iter(W + "t")] == [TITLE] + [text for _, text in blocks]


@pytest.mark.parametrize(
    "name,value",
    [
        ("word/document.xml", b"<broken"),
        ("word/styles.xml", None),
        ("word/footer1.xml", b""),
        ("word/vbaProject.bin", b"extra"),
        ("word/_rels/document.xml.rels", b'<Relationships TargetMode="External"/>'),
    ],
)
def test_verify_rejects_changed_package_even_with_valid_zip_crc(name, value):
    with ZipFile(BytesIO(render(TITLE, SCRIPT))) as archive:
        parts = {key: archive.read(key) for key in archive.namelist()}
    if value is None:
        del parts[name]
    else:
        parts[name] = value
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as archive:
        for key, content in parts.items():
            archive.writestr(key, content)
    with pytest.raises(ValueError):
        verify(data.getvalue(), TITLE, SCRIPT)
