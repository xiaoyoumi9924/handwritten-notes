"""Convert AI/standard Markdown into native editable Word (.docx), vector PDF (.pdf), and HTML."""
from __future__ import annotations

import html as html_lib
import re
import secrets
import threading
from pathlib import Path
from typing import Any

import pymupdf as fitz
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from markdown_it import MarkdownIt

try:
    from mdit_py_plugins.dollarmath import dollarmath_plugin
except Exception:  # pragma: no cover
    dollarmath_plugin = None


MAX_MARKDOWN_EXPORT_CHARS = 300_000

_LATEX_SYMBOLS: list[tuple[str, str]] = [
    (r"\\Rightarrow", "⇒"),
    (r"\\Leftarrow", "⇐"),
    (r"\\Leftrightarrow", "⇔"),
    (r"\\rightarrow", "→"),
    (r"\\leftarrow", "←"),
    (r"\\leftrightarrow", "↔"),
    (r"\\to(?![A-Za-z])", "→"),
    (r"\\times(?![A-Za-z])", "×"),
    (r"\\cdot(?![A-Za-z])", "·"),
    (r"\\div(?![A-Za-z])", "÷"),
    (r"\\pm(?![A-Za-z])", "±"),
    (r"\\mp(?![A-Za-z])", "∓"),
    (r"\\leq(?![A-Za-z])|\\le(?![A-Za-z])", "≤"),
    (r"\\geq(?![A-Za-z])|\\ge(?![A-Za-z])", "≥"),
    (r"\\neq(?![A-Za-z])|\\ne(?![A-Za-z])", "≠"),
    (r"\\approx(?![A-Za-z])", "≈"),
    (r"\\equiv(?![A-Za-z])", "≡"),
    (r"\\infty(?![A-Za-z])", "∞"),
    (r"\\partial(?![A-Za-z])", "∂"),
    (r"\\nabla(?![A-Za-z])", "∇"),
    (r"\\sum(?![A-Za-z])", "∑"),
    (r"\\prod(?![A-Za-z])", "∏"),
    (r"\\int(?![A-Za-z])", "∫"),
    (r"\\in(?![A-Za-z])", "∈"),
    (r"\\notin(?![A-Za-z])", "∉"),
    (r"\\subset(?![A-Za-z])", "⊂"),
    (r"\\subseteq(?![A-Za-z])", "⊆"),
    (r"\\cup(?![A-Za-z])", "∪"),
    (r"\\cap(?![A-Za-z])", "∩"),
    (r"\\forall(?![A-Za-z])", "∀"),
    (r"\\exists(?![A-Za-z])", "∃"),
    (r"\\therefore(?![A-Za-z])", "∴"),
    (r"\because(?![A-Za-z])", "∵"),
    (r"\\degree(?![A-Za-z])|\\circ(?![A-Za-z])", "°"),
    (r"\\alpha(?![A-Za-z])", "α"),
    (r"\beta(?![A-Za-z])", "β"),
    (r"\\gamma(?![A-Za-z])", "γ"),
    (r"\\delta(?![A-Za-z])", "δ"),
    (r"\\epsilon(?![A-Za-z])|\\varepsilon(?![A-Za-z])", "ε"),
    (r"\\zeta(?![A-Za-z])", "ζ"),
    (r"\\eta(?![A-Za-z])", "η"),
    (r"\\theta(?![A-Za-z])", "θ"),
    (r"\\lambda(?![A-Za-z])", "λ"),
    (r"\\mu(?![A-Za-z])", "μ"),
    (r"\\nu(?![A-Za-z])", "ν"),
    (r"\\xi(?![A-Za-z])", "ξ"),
    (r"\\pi(?![A-Za-z])", "π"),
    (r"\\rho(?![A-Za-z])", "ρ"),
    (r"\\sigma(?![A-Za-z])", "σ"),
    (r"\\tau(?![A-Za-z])", "τ"),
    (r"\\phi(?![A-Za-z])|\\varphi(?![A-Za-z])", "φ"),
    (r"\\chi(?![A-Za-z])", "χ"),
    (r"\\psi(?![A-Za-z])", "ψ"),
    (r"\\omega(?![A-Za-z])", "ω"),
    (r"\\Delta(?![A-Za-z])", "Δ"),
    (r"\\Sigma(?![A-Za-z])", "Σ"),
    (r"\\Omega(?![A-Za-z])", "Ω"),
    (r"\\Phi(?![A-Za-z])", "Φ"),
    (r"\\Psi(?![A-Za-z])", "Ψ"),
    (r"\\Pi(?![A-Za-z])", "Π"),
    (r"\\Lambda(?![A-Za-z])", "Λ"),
    (r"\\Gamma(?![A-Za-z])", "Γ"),
    (r"\\quad(?![A-Za-z])|\\qquad(?![A-Za-z])", "  "),
    (r"\\,|\\;|\\:", " "),
    (r"\\left|\\right", ""),
]


def normalize_ai_markdown(text: str) -> str:
    """Normalize common AI-copied Markdown quirks (\\[...\\], \\(...\\), zero-width chars)."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", cleaned)
    # Convert \[ ... \] display math to $$ ... $$
    cleaned = re.sub(
        r"\\\[\s*([\s\S]*?)\s*\\\]",
        lambda m: f"\n$$\n{m.group(1).strip()}\n$$\n",
        cleaned,
    )
    # Convert \( ... \) inline math to $ ... $
    cleaned = re.sub(
        r"\\\(\s*(.*?)\s*\\\)",
        lambda m: f"${m.group(1).strip()}$",
        cleaned,
    )
    # Collapse excessive blank lines while preserving paragraph breaks
    cleaned = re.sub(r"\n{4,}", "\n\n\n", cleaned)
    return cleaned


def _replace_balanced_command(expr: str, cmd: str, n_args: int, formatter) -> str:
    token = f"\\{cmd}"
    out = expr
    guard = 0
    while token in out and guard < 32:
        guard += 1
        idx = out.find(token)
        pos = idx + len(token)
        args: list[str] = []
        ok = True
        for _ in range(n_args):
            while pos < len(out) and out[pos].isspace():
                pos += 1
            if pos >= len(out) or out[pos] != "{":
                ok = False
                break
            depth = 0
            start = pos + 1
            while pos < len(out):
                if out[pos] == "{":
                    depth += 1
                elif out[pos] == "}":
                    depth -= 1
                    if depth == 0:
                        args.append(out[start:pos])
                        pos += 1
                        break
                pos += 1
            else:
                ok = False
                break
        if not ok or len(args) != n_args:
            break
        out = out[:idx] + formatter(*args) + out[pos:]
    return out


def format_latex_readable(tex: str) -> str:
    """Convert LaTeX math into clean, readable Unicode math text (keeping ^/_ markers for rich runs)."""
    s = tex.strip()
    s = _replace_balanced_command(s, "text", 1, lambda a: a)
    s = _replace_balanced_command(s, "mathrm", 1, lambda a: a)
    s = _replace_balanced_command(s, "mathbf", 1, lambda a: a)
    s = _replace_balanced_command(s, "mathbb", 1, lambda a: a)
    s = _replace_balanced_command(s, "frac", 2, lambda a, b: f"({a})/({b})" if ("+" in a or "-" in a or " " in a or "+" in b or "-" in b) else f"{a}/{b}")
    s = _replace_balanced_command(s, "dfrac", 2, lambda a, b: f"({a})/({b})" if ("+" in a or "-" in a or " " in a or "+" in b or "-" in b) else f"{a}/{b}")
    s = _replace_balanced_command(s, "sqrt", 1, lambda a: f"√({a})" if len(a) > 1 else f"√{a}")
    for pattern, repl in _LATEX_SYMBOLS:
        s = re.sub(pattern, repl, s)
    s = re.sub(r"\\(sin|cos|tan|cot|sec|csc|log|ln|exp|lim|max|min|det|arg)(?![A-Za-z])", r"\1", s)
    return s


def _latex_to_html(tex: str) -> str:
    """Render LaTeX expression as clean HTML with real <sup>/<sub>."""
    readable = format_latex_readable(tex)
    out: list[str] = []
    i = 0
    n = len(readable)
    while i < n:
        ch = readable[i]
        if ch in {"^", "_"} and i + 1 < n:
            tag = "sup" if ch == "^" else "sub"
            if readable[i + 1] == "{":
                end = readable.find("}", i + 2)
                if end != -1:
                    inner = readable[i + 2:end]
                    out.append(f"<{tag}>{html_lib.escape(inner)}</{tag}>")
                    i = end + 1
                    continue
            out.append(f"<{tag}>{html_lib.escape(readable[i + 1])}</{tag}>")
            i += 2
            continue
        out.append(html_lib.escape(ch))
        i += 1
    return "".join(out)


def _create_md_parser() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "breaks": True, "linkify": False}).enable("table").enable("strikethrough")
    if dollarmath_plugin is not None:
        md.use(dollarmath_plugin, allow_space=True, allow_digits=True)
    return md


def _render_inline_html(tokens: list[Any] | None) -> str:
    if not tokens:
        return ""
    parts: list[str] = []
    for tok in tokens:
        t = tok.type
        if t == "text":
            parts.append(html_lib.escape(tok.content))
        elif t == "code_inline":
            parts.append(f"<code>{html_lib.escape(tok.content)}</code>")
        elif t == "softbreak":
            parts.append("<br/>")
        elif t == "hardbreak":
            parts.append("<br/>")
        elif t == "strong_open":
            parts.append("<strong>")
        elif t == "strong_close":
            parts.append("</strong>")
        elif t == "em_open":
            parts.append("<em>")
        elif t == "em_close":
            parts.append("</em>")
        elif t == "s_open":
            parts.append("<del>")
        elif t == "s_close":
            parts.append("</del>")
        elif t == "link_open":
            href = tok.attrGet("href") or ""
            parts.append(f'<a href="{html_lib.escape(href, quote=True)}">')
        elif t == "link_close":
            parts.append("</a>")
        elif t == "image":
            alt = tok.content or tok.attrGet("alt") or "图片"
            parts.append(f"<em>[图片: {html_lib.escape(alt)}]</em>")
        elif t == "math_inline":
            parts.append(f'<span class="math-inline">{_latex_to_html(tok.content)}</span>')
        else:
            if tok.content:
                parts.append(html_lib.escape(tok.content))
    return "".join(parts)


def markdown_to_html_body(source: str) -> str:
    """Convert Markdown text into clean semantic HTML body."""
    md = _create_md_parser()
    tokens = md.parse(source)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        t = tok.type
        if t == "heading_open":
            tag = tok.tag
            inner = _render_inline_html(tokens[i + 1].children)
            out.append(f"<{tag}>{inner}</{tag}>")
            i += 3
        elif t == "paragraph_open":
            inner = _render_inline_html(tokens[i + 1].children)
            out.append(f"<p>{inner}</p>")
            i += 3
        elif t in {"bullet_list_open", "ordered_list_open", "blockquote_open", "table_open", "thead_open", "tbody_open", "tr_open"}:
            out.append(f"<{tok.tag}>")
            i += 1
        elif t in {"bullet_list_close", "ordered_list_close", "blockquote_close", "table_close", "thead_close", "tbody_close", "tr_close"}:
            out.append(f"</{tok.tag}>")
            i += 1
        elif t == "list_item_open":
            out.append("<li>")
            i += 1
        elif t == "list_item_close":
            out.append("</li>")
            i += 1
        elif t in {"th_open", "td_open"}:
            inner = _render_inline_html(tokens[i + 1].children) if i + 1 < len(tokens) and tokens[i + 1].type == "inline" else ""
            out.append(f"<{tok.tag}>{inner}</{tok.tag}>")
            i += 3 if (i + 1 < len(tokens) and tokens[i + 1].type == "inline") else 2
        elif t in {"fence", "code_block"}:
            code_escaped = html_lib.escape(tok.content.rstrip("\n"))
            out.append(f"<pre><code>{code_escaped}</code></pre>")
            i += 1
        elif t in {"math_block", "amsmath"}:
            out.append(f'<div class="math-block">{_latex_to_html(tok.content)}</div>')
            i += 1
        elif t == "hr":
            out.append("<hr/>")
            i += 1
        else:
            i += 1
    return "\n".join(out)


_DOCUMENT_CSS = """
body {
  font-family: "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "STHeiti", sans-serif;
  font-size: 10.5pt;
  line-height: 1.72;
  color: #1a2333;
}
h1 { font-size: 18pt; color: #10244a; margin: 14pt 0 8pt; padding-bottom: 4pt; border-bottom: 1.2pt solid #d8e2f0; }
h2 { font-size: 14.5pt; color: #153060; margin: 12pt 0 6pt; }
h3 { font-size: 12pt; color: #1d3c73; margin: 10pt 0 5pt; }
h4, h5, h6 { font-size: 10.8pt; color: #243b63; margin: 8pt 0 4pt; }
p { margin: 5pt 0; }
ul, ol { margin: 5pt 0 7pt 18pt; padding: 0; }
li { margin: 2.5pt 0; }
blockquote {
  margin: 8pt 0;
  padding: 6pt 10pt;
  border-left: 3pt solid #2864eb;
  background-color: #f4f7fc;
  color: #364766;
}
code {
  font-family: "Menlo", "Consolas", monospace;
  font-size: 9.2pt;
  background-color: #f1f4f9;
  color: #1f3c7a;
  padding: 1pt 3pt;
}
pre {
  font-family: "Menlo", "Consolas", monospace;
  font-size: 8.8pt;
  line-height: 1.5;
  background-color: #f5f7fb;
  border: 0.7pt solid #dce4f2;
  padding: 8pt 10pt;
  white-space: pre-wrap;
  margin: 8pt 0;
}
pre code { background-color: transparent; padding: 0; color: #1a2333; }
table {
  width: 100%;
  border-collapse: collapse;
  margin: 9pt 0;
  font-size: 9.6pt;
}
th, td {
  border: 0.6pt solid #cbd6e8;
  padding: 5pt 7pt;
  text-align: left;
  vertical-align: top;
}
th {
  background-color: #eef3fc;
  color: #142b57;
  font-weight: bold;
}
hr { border: none; border-top: 0.8pt solid #d5dfef; margin: 12pt 0; }
a { color: #2864eb; text-decoration: underline; }
.math-inline {
  font-family: "STIX Two Math", "Cambria Math", "Times New Roman", serif;
  color: #122854;
}
.math-block {
  font-family: "STIX Two Math", "Cambria Math", "Times New Roman", serif;
  font-size: 11.5pt;
  text-align: center;
  background-color: #f7f9fd;
  border: 0.6pt solid #e1e9f6;
  padding: 8pt 10pt;
  margin: 8pt 0;
  color: #10244a;
}
"""


def build_standalone_html(source: str, title: str = "Markdown 转换文档") -> str:
    body = markdown_to_html_body(source)
    return (
        "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\"/>\n"
        f"<title>{html_lib.escape(title)}</title>\n"
        f"<style>{_DOCUMENT_CSS}\n"
        "body { max-width: 780px; margin: 36px auto; padding: 0 24px; }\n"
        "</style>\n</head>\n<body>\n"
        f"{body}\n</body>\n</html>\n"
    )


def export_markdown_to_pdf(source: str, output_path: Path, title: str = "Markdown 转换文档") -> int:
    """Render Markdown to a clean, selectable A4 vector PDF using PyMuPDF Story."""
    body = markdown_to_html_body(source)
    html_doc = f"<!doctype html><html><head><meta charset='utf-8'/><title>{html_lib.escape(title)}</title></head><body>{body}</body></html>"
    story = fitz.Story(html=html_doc, user_css=_DOCUMENT_CSS)
    mediabox = fitz.paper_rect("a4")
    where = mediabox + (54, 52, -54, -52)
    writer = fitz.DocumentWriter(str(output_path))
    page_count = 0
    more = 1
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
        page_count += 1
        if page_count >= 200:
            break
    writer.close()
    return max(1, page_count)


def _set_run_font(run, *, name: str = "Microsoft YaHei", size_pt: float | None = None, bold: bool = False, italic: bool = False, strike: bool = False, color_rgb: tuple[int, int, int] | None = None) -> None:
    run.font.name = name
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:eastAsia"), name)
    rfonts.set(qn("w:ascii"), name)
    rfonts.set(qn("w:hAnsi"), name)
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if bold:
        run.bold = True
    if italic:
        run.italic = True
    if strike:
        run.font.strike = True
    if color_rgb is not None:
        run.font.color.rgb = RGBColor(*color_rgb)


def _add_math_runs(paragraph, tex: str, *, size_pt: float = 10.5) -> None:
    readable = format_latex_readable(tex)
    i = 0
    n = len(readable)
    buf: list[str] = []

    def flush() -> None:
        if not buf:
            return
        r = paragraph.add_run("".join(buf))
        _set_run_font(r, name="Cambria Math", size_pt=size_pt, color_rgb=(18, 40, 84))
        buf.clear()

    while i < n:
        ch = readable[i]
        if ch in {"^", "_"} and i + 1 < n:
            flush()
            is_sup = ch == "^"
            if readable[i + 1] == "{":
                end = readable.find("}", i + 2)
                if end != -1:
                    inner = readable[i + 2:end]
                    r = paragraph.add_run(inner)
                    _set_run_font(r, name="Cambria Math", size_pt=max(8.0, size_pt * 0.85), color_rgb=(18, 40, 84))
                    r.font.superscript = is_sup
                    r.font.subscript = not is_sup
                    i = end + 1
                    continue
            r = paragraph.add_run(readable[i + 1])
            _set_run_font(r, name="Cambria Math", size_pt=max(8.0, size_pt * 0.85), color_rgb=(18, 40, 84))
            r.font.superscript = is_sup
            r.font.subscript = not is_sup
            i += 2
            continue
        buf.append(ch)
        i += 1
    flush()


def _add_inline_runs(paragraph, children: list[Any] | None, *, base_size: float = 10.5, base_bold: bool = False, base_color: tuple[int, int, int] = (26, 35, 51)) -> None:
    if not children:
        return
    bold = base_bold
    italic = False
    strike = False
    in_link = False
    for tok in children:
        t = tok.type
        if t == "strong_open":
            bold = True
        elif t == "strong_close":
            bold = base_bold
        elif t == "em_open":
            italic = True
        elif t == "em_close":
            italic = False
        elif t == "s_open":
            strike = True
        elif t == "s_close":
            strike = False
        elif t == "link_open":
            in_link = True
        elif t == "link_close":
            in_link = False
        elif t == "softbreak" or t == "hardbreak":
            paragraph.add_run().add_break()
        elif t == "code_inline":
            r = paragraph.add_run(tok.content)
            _set_run_font(r, name="Consolas", size_pt=max(8.5, base_size - 1.0), color_rgb=(31, 60, 122))
            shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="EEF2F9"/>')
            r._r.get_or_add_rPr().append(shd)
        elif t == "math_inline":
            _add_math_runs(paragraph, tok.content, size_pt=base_size)
        elif t == "image":
            alt = tok.content or tok.attrGet("alt") or "图片"
            r = paragraph.add_run(f"[图片: {alt}]")
            _set_run_font(r, size_pt=base_size, italic=True, color_rgb=(100, 115, 140))
        elif tok.content:
            r = paragraph.add_run(tok.content)
            _set_run_font(
                r,
                size_pt=base_size,
                bold=bold,
                italic=italic,
                strike=strike,
                color_rgb=(40, 100, 235) if in_link else base_color,
            )
            if in_link:
                r.underline = True


def _set_paragraph_shading(paragraph, fill_hex: str, *, left_border_hex: str | None = None) -> None:
    ppr = paragraph._p.get_or_add_pPr()
    ppr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))
    if left_border_hex:
        ppr.append(
            parse_xml(
                f'<w:pBdr {nsdecls("w")}>'
                f'<w:left w:val="single" w:sz="18" w:space="8" w:color="{left_border_hex}"/>'
                f"</w:pBdr>"
            )
        )


def _set_cell_shading(cell, fill_hex: str) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    tcpr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))


def _set_table_borders(table, border_hex: str = "CBD6E8") -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        f"</w:tblBorders>"
    )
    tbl_pr.append(borders)


def export_markdown_to_docx(source: str, output_path: Path) -> int:
    """Convert Markdown into a natively editable, well-styled Word (.docx) document."""
    doc = Document()
    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(2.2)
        section.bottom_margin = Cm(2.2)
        section.left_margin = Cm(2.4)
        section.right_margin = Cm(2.4)

    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal.font.size = Pt(10.5)
    normal.paragraph_format.line_spacing = 1.45

    md = _create_md_parser()
    tokens = md.parse(source)
    i = 0
    list_stack: list[tuple[str, int]] = []
    in_blockquote = False

    while i < len(tokens):
        tok = tokens[i]
        t = tok.type

        if t == "heading_open":
            level = min(4, max(1, int(tok.tag[1])))
            sizes = {1: 18.0, 2: 14.5, 3: 12.0, 4: 11.0}
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(12 if level <= 2 else 8)
            p.paragraph_format.space_after = Pt(5)
            p.paragraph_format.keep_with_next = True
            _add_inline_runs(
                p,
                tokens[i + 1].children,
                base_size=sizes[level],
                base_bold=True,
                base_color=(16, 36, 74),
            )
            i += 3
        elif t == "blockquote_open":
            in_blockquote = True
            i += 1
        elif t == "blockquote_close":
            in_blockquote = False
            i += 1
        elif t == "bullet_list_open":
            list_stack.append(("ul", 0))
            i += 1
        elif t == "ordered_list_open":
            start = int(tok.attrGet("start") or 1)
            list_stack.append(("ol", start - 1))
            i += 1
        elif t in {"bullet_list_close", "ordered_list_close"}:
            if list_stack:
                list_stack.pop()
            i += 1
        elif t == "list_item_open":
            if list_stack:
                kind, count = list_stack[-1]
                list_stack[-1] = (kind, count + 1)
            i += 1
        elif t == "list_item_close":
            i += 1
        elif t == "paragraph_open":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(5)
            if in_blockquote:
                p.paragraph_format.left_indent = Cm(0.55)
                _set_paragraph_shading(p, "F4F7FC", left_border_hex="2864EB")
            if list_stack:
                kind, count = list_stack[-1]
                depth = len(list_stack)
                p.paragraph_format.left_indent = Cm(0.65 * depth)
                prefix = f"{count}. " if kind == "ol" else "• "
                r = p.add_run(prefix)
                _set_run_font(r, size_pt=10.5, bold=(kind == "ol"), color_rgb=(40, 100, 235))
            _add_inline_runs(
                p,
                tokens[i + 1].children,
                base_size=10.5,
                base_color=(54, 71, 102) if in_blockquote else (26, 35, 51),
            )
            i += 3
        elif t in {"fence", "code_block"}:
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.35)
            p.paragraph_format.right_indent = Cm(0.35)
            p.paragraph_format.space_before = Pt(5)
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.line_spacing = 1.25
            _set_paragraph_shading(p, "F5F7FB", left_border_hex="B9C8E4")
            r = p.add_run(tok.content.rstrip("\n"))
            _set_run_font(r, name="Consolas", size_pt=9.0, color_rgb=(26, 35, 51))
            i += 1
        elif t in {"math_block", "amsmath"}:
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(6)
            _set_paragraph_shading(p, "F7F9FD")
            _add_math_runs(p, tok.content, size_pt=11.5)
            i += 1
        elif t == "table_open":
            rows_data: list[tuple[bool, list[list[Any] | None]]] = []
            i += 1
            in_head = False
            while i < len(tokens) and tokens[i].type != "table_close":
                tt = tokens[i].type
                if tt == "thead_open":
                    in_head = True
                    i += 1
                elif tt == "thead_close":
                    in_head = False
                    i += 1
                elif tt == "tr_open":
                    row_cells: list[list[Any] | None] = []
                    i += 1
                    while i < len(tokens) and tokens[i].type != "tr_close":
                        if tokens[i].type in {"th_open", "td_open"}:
                            if i + 1 < len(tokens) and tokens[i + 1].type == "inline":
                                row_cells.append(tokens[i + 1].children)
                                i += 3
                            else:
                                row_cells.append([])
                                i += 2
                        else:
                            i += 1
                    if row_cells:
                        rows_data.append((in_head, row_cells))
                    i += 1
                else:
                    i += 1
            if rows_data:
                col_count = max(len(r[1]) for r in rows_data)
                table = doc.add_table(rows=len(rows_data), cols=col_count)
                table.alignment = WD_TABLE_ALIGNMENT.CENTER
                _set_table_borders(table)
                for r_idx, (is_header, cells) in enumerate(rows_data):
                    for c_idx in range(col_count):
                        cell = table.cell(r_idx, c_idx)
                        if is_header:
                            _set_cell_shading(cell, "EEF3FC")
                        cp = cell.paragraphs[0]
                        cp.paragraph_format.space_before = Pt(3)
                        cp.paragraph_format.space_after = Pt(3)
                        if c_idx < len(cells):
                            _add_inline_runs(
                                cp,
                                cells[c_idx],
                                base_size=9.6,
                                base_bold=is_header,
                                base_color=(20, 43, 87) if is_header else (26, 35, 51),
                            )
            i += 1
        elif t == "hr":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(6)
            p._p.get_or_add_pPr().append(
                parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="1" w:color="D5DFEF"/></w:pBdr>')
            )
            i += 1
        else:
            i += 1

    doc.save(str(output_path))
    # Estimate page count roughly for history display
    return max(1, (len(source) // 1600) + 1)


def _safe_stem(title: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "", (title or "").strip())
    return cleaned[:48] or "Markdown转换文档"


class MarkdownExportService:
    """Thread-safe service that converts Markdown into Word, PDF, or HTML files."""

    def __init__(self, output_root: Path):
        self.output_root = output_root
        self.lock = threading.Lock()

    def export(
        self,
        markdown: Any,
        fmt: Any = "docx",
        *,
        title: str = "",
        normalize_ai: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(markdown, str) or not markdown.strip():
            raise ValueError("请输入或粘贴需要转换的 Markdown 内容。")
        if len(markdown) > MAX_MARKDOWN_EXPORT_CHARS:
            raise ValueError("单次转换内容不能超过 30 万字符。")
        target_fmt = str(fmt or "docx").strip().lower()
        if target_fmt not in {"docx", "pdf", "html"}:
            raise ValueError("仅支持导出 Word (docx)、PDF 或 HTML 格式。")

        content = normalize_ai_markdown(markdown) if normalize_ai else markdown
        # Derive a clean filename stem from the first Markdown heading if title is omitted
        inferred_title = title.strip() if isinstance(title, str) else ""
        if not inferred_title:
            m = re.search(r"^\s*#{1,3}\s+(.+)$", content, flags=re.MULTILINE)
            if m:
                inferred_title = re.sub(r"[*_`#]", "", m.group(1)).strip()
        stem = _safe_stem(inferred_title)

        with self.lock:
            job_id = f"md-{secrets.token_hex(8)}"
            job_dir = self.output_root / job_id
            job_dir.mkdir(parents=True, exist_ok=True)
            filename = f"{stem}.{target_fmt}"
            out_path = job_dir / filename
            if target_fmt == "docx":
                pages = export_markdown_to_docx(content, out_path)
            elif target_fmt == "pdf":
                pages = export_markdown_to_pdf(content, out_path, title=stem)
            else:
                out_path.write_text(build_standalone_html(content, title=stem), encoding="utf-8")
                pages = 1

        return {
            "jobId": job_id,
            "format": target_fmt,
            "filename": filename,
            "pages": pages,
            "url": f"/output/{job_id}/{filename}",
        }
