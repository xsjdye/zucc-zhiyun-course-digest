from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from .util import remove_html_comments


W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML_NS = "http://www.w3.org/XML/1998/namespace"

INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
INLINE_RE = re.compile(
    r"(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\)|\*[^*]+\*)"
)


def _clean(value: str) -> str:
    return INVALID_XML.sub("", value)


def _run(text: str, bold: bool = False, italic: bool = False, code: bool = False) -> str:
    props: List[str] = []
    if bold:
        props.append("<w:b/>")
    if italic:
        props.append("<w:i/>")
    if code:
        props.append('<w:rFonts w:ascii="Courier New" w:hAnsi="Courier New"/>')
        props.append('<w:shd w:val="clear" w:color="auto" w:fill="F2F2F2"/>')
    rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
    return (
        f"<w:r>{rpr}<w:t xml:space=\"preserve\">"
        f"{escape(_clean(text))}</w:t></w:r>"
    )


def inline_runs(text: str) -> str:
    """Convert a small, predictable Markdown subset into Word runs."""
    parts: List[str] = []
    cursor = 0
    for match in INLINE_RE.finditer(text):
        if match.start() > cursor:
            parts.append(_run(text[cursor : match.start()]))
        token = match.group(0)
        if token.startswith("**"):
            parts.append(_run(token[2:-2], bold=True))
        elif token.startswith("`"):
            parts.append(_run(token[1:-1], code=True))
        elif token.startswith("["):
            label, url = re.match(r"\[([^\]]+)\]\(([^)]+)\)", token).groups()
            parts.append(_run(f"{label}（{url}）"))
        else:
            parts.append(_run(token[1:-1], italic=True))
        cursor = match.end()
    if cursor < len(text):
        parts.append(_run(text[cursor:]))
    return "".join(parts) or _run("")


@dataclass
class TableData:
    rows: List[List[str]]


class DocBuilder:
    def __init__(self) -> None:
        self.elements: List[str] = []

    def paragraph(
        self,
        text: str = "",
        style: Optional[str] = None,
        *,
        indent: int = 0,
        spacing_before: int = 0,
        spacing_after: int = 120,
        line: int = 320,
        shaded: Optional[str] = None,
        page_break_before: bool = False,
        keep_next: bool = False,
    ) -> None:
        props: List[str] = []
        if style:
            props.append(f'<w:pStyle w:val="{style}"/>')
        if keep_next:
            props.append("<w:keepNext/>")
        if page_break_before:
            props.append("<w:pageBreakBefore/>")
        if shaded:
            props.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{shaded}"/>')
        if spacing_before or spacing_after:
            props.append(
                f'<w:spacing w:before="{spacing_before}" w:after="{spacing_after}" w:line="{line}" w:lineRule="auto"/>'
            )
        if indent:
            props.append(f'<w:ind w:left="{indent}"/>')
        ppr = f"<w:pPr>{''.join(props)}</w:pPr>" if props else ""
        self.elements.append(
            f"<w:p>{ppr}{inline_runs(text) if text else ''}</w:p>"
        )

    def heading(self, text: str, level: int) -> None:
        level = max(1, min(level, 4))
        self.paragraph(
            text,
            f"Heading{level}",
            spacing_before=280 if level <= 2 else 200,
            spacing_after=120,
            keep_next=True,
        )

    def callout(self, label: str, text: str, fill: str = "FFF2CC") -> None:
        self.paragraph(
            f"**{label}**　{text}",
            shaded=fill,
            spacing_before=80,
            spacing_after=160,
        )

    def page_break(self) -> None:
        self.elements.append(
            "<w:p><w:r><w:br w:type=\"page\"/></w:r></w:p>"
        )

    def code(self, text: str) -> None:
        for line in text.splitlines() or [""]:
            run = _run(line, code=True)
            self.elements.append(
                '<w:p><w:pPr>'
                '<w:shd w:val="clear" w:color="auto" w:fill="F7F7F7"/>'
                '<w:spacing w:before="20" w:after="20"/></w:pPr>'
                f"{run}</w:p>"
            )

    def table(self, rows: Sequence[Sequence[str]]) -> None:
        rows = [[str(cell) for cell in row] for row in rows if row]
        if not rows:
            return
        columns = max(len(row) for row in rows)
        if columns == 0:
            return
        width = max(1200, 9000 // columns)
        grid = "".join(f'<w:gridCol w:w="{width}"/>' for _ in range(columns))
        table_rows: List[str] = []
        for row_index, row in enumerate(rows):
            cells: List[str] = []
            padded = row + [""] * (columns - len(row))
            for cell in padded:
                shade = (
                    '<w:shd w:val="clear" w:color="auto" w:fill="D9EAF7"/>'
                    if row_index == 0
                    else ""
                )
                cells.append(
                    '<w:tc><w:tcPr>'
                    f'<w:tcW w:w="{width}" w:type="dxa"/>{shade}'
                    "</w:tcPr>"
                    '<w:p><w:pPr><w:spacing w:after="60"/></w:pPr>'
                    f"{inline_runs(cell)}</w:p></w:tc>"
                )
            table_rows.append(f"<w:tr>{''.join(cells)}</w:tr>")
        borders = (
            '<w:tblBorders>'
            '<w:top w:val="single" w:sz="4" w:color="9CA3AF"/>'
            '<w:left w:val="single" w:sz="4" w:color="9CA3AF"/>'
            '<w:bottom w:val="single" w:sz="4" w:color="9CA3AF"/>'
            '<w:right w:val="single" w:sz="4" w:color="9CA3AF"/>'
            '<w:insideH w:val="single" w:sz="4" w:color="D1D5DB"/>'
            '<w:insideV w:val="single" w:sz="4" w:color="D1D5DB"/>'
            "</w:tblBorders>"
        )
        self.elements.append(
            "<w:tbl><w:tblPr>"
            '<w:tblW w:w="0" w:type="auto"/>'
            f"{borders}<w:tblLayout w:type=\"autofit\"/></w:tblPr>"
            f"<w:tblGrid>{grid}</w:tblGrid>{''.join(table_rows)}</w:tbl>"
        )
        self.paragraph("", spacing_after=40)

    def to_bytes(self, title: str, subject: str = "") -> bytes:
        document = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}" xmlns:r="{R_NS}">
  <w:body>
    {''.join(self.elements)}
    <w:sectPr>
      <w:pgSz w:w="11906" w:h="16838"/>
      <w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"
        w:header="720" w:footer="720" w:gutter="0"/>
    </w:sectPr>
  </w:body>
</w:document>"""
        styles = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:docDefaults>
    <w:rPrDefault><w:rPr>
      <w:rFonts w:ascii="Aptos" w:hAnsi="Aptos" w:eastAsia="Microsoft YaHei"/>
      <w:sz w:val="21"/><w:szCs w:val="21"/>
      <w:lang w:val="en-US" w:eastAsia="zh-CN"/>
    </w:rPr></w:rPrDefault>
    <w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="320" w:lineRule="auto"/></w:pPr></w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/><w:qFormat/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Title">
    <w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:qFormat/>
    <w:pPr><w:spacing w:before="420" w:after="280"/><w:jc w:val="center"/></w:pPr>
    <w:rPr><w:b/><w:color w:val="17365D"/><w:sz w:val="36"/><w:szCs w:val="36"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="360" w:after="140"/><w:outlineLvl w:val="0"/></w:pPr>
    <w:rPr><w:b/><w:color w:val="1F4E79"/><w:sz w:val="30"/><w:szCs w:val="30"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="280" w:after="120"/><w:outlineLvl w:val="1"/></w:pPr>
    <w:rPr><w:b/><w:color w:val="1F4E79"/><w:sz w:val="25"/><w:szCs w:val="25"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="220" w:after="100"/><w:outlineLvl w:val="2"/></w:pPr>
    <w:rPr><w:b/><w:color w:val="2F5597"/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading4">
    <w:name w:val="heading 4"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="180" w:after="80"/><w:outlineLvl w:val="3"/></w:pPr>
    <w:rPr><w:b/><w:color w:val="365F91"/><w:sz w:val="21"/><w:szCs w:val="21"/></w:rPr>
  </w:style>
</w:styles>"""
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        core = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
 xmlns:dc="http://purl.org/dc/elements/1.1/"
 xmlns:dcterms="http://purl.org/dc/terms/"
 xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <dc:title>{escape(_clean(title))}</dc:title>
  <dc:subject>{escape(_clean(subject))}</dc:subject>
  <dc:creator>zucc-zhiyun-course-digest</dc:creator>
  <cp:lastModifiedBy>zucc-zhiyun-course-digest</cp:lastModifiedBy>
  <dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>
  <dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>
</cp:coreProperties>"""
        app = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
 xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">
  <Application>zucc-zhiyun-course-digest</Application>
  <DocSecurity>0</DocSecurity>
  <ScaleCrop>false</ScaleCrop>
  <Company></Company>
  <LinksUpToDate>false</LinksUpToDate>
  <SharedDoc>false</SharedDoc>
  <HyperlinksChanged>false</HyperlinksChanged>
  <AppVersion>1.0</AppVersion>
</Properties>"""
        content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
  <Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>
</Types>"""
        root_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>
</Relationships>"""
        document_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", content_types)
            archive.writestr("_rels/.rels", root_rels)
            archive.writestr("word/document.xml", document)
            archive.writestr("word/_rels/document.xml.rels", document_rels)
            archive.writestr("word/styles.xml", styles)
            archive.writestr("docProps/core.xml", core)
            archive.writestr("docProps/app.xml", app)
        return stream.getvalue()


def _table_cells(line: str) -> List[str]:
    stripped = line.strip().strip("|")
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell.strip()) for cell in cells)


def _mermaid_rows(lines: Sequence[str]) -> Optional[List[List[str]]]:
    rows: List[List[str]] = []
    edge_pattern = re.compile(
        r"^\s*([^->|]+?)\s*(-->|---|==>)(?:\|([^|]+)\|)?\s*(.+?)\s*$"
    )
    for line in lines:
        match = edge_pattern.match(line)
        if not match:
            continue
        source, arrow, label, target = match.groups()
        rows.append([source.strip(), (label or arrow).strip(), target.strip()])
    if rows:
        return [["起点", "关系", "终点"], *rows]
    return None


def render_markdown(builder: DocBuilder, markdown: str, *, include_title: bool = True) -> None:
    text = remove_html_comments(markdown.replace("\r\n", "\n"))
    lines = text.split("\n")
    index = 0
    paragraph_lines: List[str] = []
    first_heading_seen = False

    def flush_paragraph() -> None:
        nonlocal paragraph_lines
        if paragraph_lines:
            builder.paragraph(" ".join(line.strip() for line in paragraph_lines))
            paragraph_lines = []

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        if stripped.startswith("```") or stripped.startswith("~~~"):
            flush_paragraph()
            marker = stripped[:3]
            language = stripped[3:].strip().lower()
            block: List[str] = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith(marker):
                block.append(lines[index].rstrip())
                index += 1
            if index < len(lines):
                index += 1
            if language == "mermaid":
                rows = _mermaid_rows(block)
                if rows:
                    builder.paragraph("**关系图**")
                    builder.table(rows)
                else:
                    builder.paragraph("**关系图（按原结构显示）**")
                    builder.code("\n".join(block))
            else:
                builder.code("\n".join(block))
            continue

        if not stripped:
            flush_paragraph()
            index += 1
            continue

        heading_match = re.match(r"^(#{1,6})\s+(.+?)\s*$", stripped)
        if heading_match:
            flush_paragraph()
            hashes, heading = heading_match.groups()
            level = len(hashes)
            if level == 1 and not first_heading_seen:
                first_heading_seen = True
                if include_title:
                    builder.paragraph(heading, "Title")
                index += 1
                continue
            builder.heading(heading, max(1, level - 1))
            index += 1
            continue

        if (
            "|" in line
            and index + 1 < len(lines)
            and _is_table_separator(lines[index + 1])
        ):
            flush_paragraph()
            rows = [_table_cells(line)]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_table_cells(lines[index]))
                index += 1
            builder.table(rows)
            continue

        if re.fullmatch(r"\s*([-*_])(?:\s*\1){2,}\s*", line):
            flush_paragraph()
            builder.paragraph("", shaded="D1D5DB", spacing_after=80)
            index += 1
            continue

        quote_match = re.match(r"^\s*>\s?(.*)$", line)
        if quote_match:
            flush_paragraph()
            quote = quote_match.group(1).strip()
            if quote:
                builder.paragraph(quote, indent=280, shaded="F3F6FA")
            index += 1
            continue

        list_match = re.match(r"^(\s*)([-+*]|\d+[.)])\s+(.*)$", line)
        if list_match:
            flush_paragraph()
            whitespace, marker, content = list_match.groups()
            level = len(whitespace.replace("\t", "  ")) // 2
            if re.fullmatch(r"\d+[.)]", marker):
                prefix = marker + " "
            elif content.startswith("[ ] "):
                prefix = "☐ "
                content = content[4:]
            elif content.lower().startswith("[x] "):
                prefix = "☑ "
                content = content[4:]
            else:
                prefix = "• "
            builder.paragraph(
                prefix + content.strip(),
                indent=300 + level * 300,
                spacing_after=60,
            )
            index += 1
            continue

        paragraph_lines.append(line)
        index += 1

    flush_paragraph()


def write_markdown_docx(
    path: Path,
    markdown: str,
    title: str,
    *,
    subject: str = "",
    preamble=None,
) -> None:
    from .util import atomic_write_bytes

    builder = DocBuilder()
    if preamble:
        preamble(builder)
    render_markdown(builder, markdown)
    atomic_write_bytes(path, builder.to_bytes(title, subject))

