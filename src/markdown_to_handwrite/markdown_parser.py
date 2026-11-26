from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Iterable

from markdown_it import MarkdownIt
from markdown_it.rules_block import html_block

from .latex_text import latex_to_hand_text
from .typography import westernize_punctuation

try:
    from mdit_py_plugins.dollarmath import dollarmath_plugin
except Exception:  # pragma: no cover - optional dependency fallback
    dollarmath_plugin = None

logger = logging.getLogger(__name__)

@dataclass
class InlinePart:
    kind: str
    text: str = ""
    src: str = ""
    alt: str = ""


@dataclass
class HeadingBlock:
    level: int
    parts: list[InlinePart]


@dataclass
class ParagraphBlock:
    parts: list[InlinePart]
    no_indent: bool = False


@dataclass
class FormulaBlock:
    text: str


@dataclass
class TableBlock:
    headers: list[list[InlinePart]]
    rows: list[list[list[InlinePart]]]
    header_colspans: list[int] | None = None
    row_colspans: list[list[int]] | None = None
    header_rowspans: list[int] | None = None
    row_rowspans: list[list[int]] | None = None


@dataclass
class ImageBlock:
    alt: str
    src: str


@dataclass
class ListBlock:
    ordered: bool
    items: list[list[InlinePart]]
    start: int = 1


@dataclass
class CodeBlock:
    text: str
    language: str = ""


@dataclass
class RuleBlock:
    pass


@dataclass
class PageBreakBlock:
    pass


Block = HeadingBlock | ParagraphBlock | FormulaBlock | TableBlock | ImageBlock | ListBlock | CodeBlock | RuleBlock | PageBreakBlock


def parse_markdown(source: str) -> list[Block]:
    source = _protect_block_math(source)
    parser = MarkdownIt("commonmark", {"html": True}).enable("table")
    parser.block.ruler.before("fence", "list_display_math", _list_display_math_rule, {"alt": ["paragraph", "reference", "blockquote", "list"]})
    parser.block.ruler.before("html_block", "layout_directive", _layout_directive_block_rule, {"alt": ["paragraph", "reference", "blockquote"]})
    parser.block.ruler.at("html_block", _html_block_rule, {"alt": ["paragraph", "reference", "blockquote"]})
    if dollarmath_plugin is not None:
        parser.use(dollarmath_plugin, allow_space=True, allow_digits=True)
    parser.inline.ruler.before("escape", "latex_math_inline", _latex_inline_rule)
    tokens = parser.parse(source)
    blocks: list[Block] = []
    index = 0
    pending_no_indent = False
    while index < len(tokens):
        token = tokens[index]
        if token.type not in {"paragraph_open", "noindent"}:
            pending_no_indent = False
        if token.type == "heading_open":
            level = int(token.tag[1])
            parts = _inline_to_parts(tokens[index + 1])
            blocks.append(HeadingBlock(level=level, parts=parts))
            index += 3
        elif token.type == "paragraph_open":
            parts = _inline_to_parts(tokens[index + 1], block_controls=True)
            pending_no_indent = _append_paragraph_or_images(blocks, parts, no_indent=pending_no_indent)
            index += 3
        elif token.type == "noindent":
            pending_no_indent = True
            index += 1
        elif token.type in {"math_block", "amsmath"}:
            blocks.append(FormulaBlock(token.content.strip()))
            index += 1
        elif token.type in {"fence", "code_block"}:
            blocks.append(CodeBlock(text=token.content.rstrip("\n"), language=token.info.strip()))
            index += 1
        elif token.type == "table_open":
            table, index = _parse_table(tokens, index)
            blocks.append(table)
        elif token.type in {"bullet_list_open", "ordered_list_open"}:
            list_block, index = _parse_list(tokens, index)
            blocks.append(list_block)
        elif token.type == "html_block":
            media = _html_media_parts(token.content)
            if media:
                _append_paragraph_or_images(blocks, media)
            else:
                _append_paragraph_or_images(blocks, [InlinePart("text", token.content)])
            index += 1
        elif token.type == "hr":
            blocks.append(RuleBlock())
            index += 1
        elif token.type == "page_break":
            blocks.append(PageBreakBlock())
            index += 1
        else:
            index += 1
    return _restore_block_math(blocks)


def parts_to_text(parts: Iterable[InlinePart]) -> str:
    pieces: list[str] = []
    for part in parts:
        if part.kind == "math":
            pieces.append(latex_to_hand_text(part.text))
        elif part.kind in {"break", "hardbreak"}:
            pieces.append("\n")
        elif part.kind == "code":
            pieces.append(part.text)
        elif part.kind == "image":
            pieces.append(part.alt or part.src)
        else:
            pieces.append(part.text)
    return westernize_punctuation(_normalize_inline("".join(pieces)))


def _inline_to_parts(token, block_controls: bool = False) -> list[InlinePart]:
    parts: list[InlinePart] = []
    children = token.children or []
    if not children and token.content:
        return [InlinePart("text", token.content)]
    for index, child in enumerate(children):
        if child.type == "text":
            parts.append(InlinePart("text", child.content))
        elif child.type == "code_inline":
            parts.append(InlinePart("code", child.content))
        elif child.type == "math_inline":
            parts.append(InlinePart("math", child.content))
        elif child.type == "image":
            parts.append(
                InlinePart(
                    "image",
                    text=child.content or child.attrGet("alt") or "",
                    alt=child.content or child.attrGet("alt") or "",
                    src=child.attrGet("src") or "",
                )
            )
        elif child.type == "softbreak":
            # A source newline next to an HTML layout tag is formatting of the
            # markup, not a second requested line break.
            neighbors = children[max(0, index - 1):index] + children[index + 1:index + 2]
            if any(
                neighbor.type == "html_inline"
                and _html_layout_parts(neighbor.content, block_controls) is not None
                and not re.match(r"</?noindent(?=[\s/>])", neighbor.content, flags=re.I)
                for neighbor in neighbors
            ):
                continue
            parts.append(InlinePart("break"))
        elif child.type == "hardbreak":
            parts.append(InlinePart("hardbreak"))
        elif child.type == "html_inline":
            layout = _html_layout_parts(child.content, block_controls)
            if layout is not None:
                parts.extend(layout)
            else:
                media = _html_media_parts(child.content)
                parts.extend(media or [InlinePart("text", child.content)])
        elif child.children:
            parts.extend(_inline_to_parts(child, block_controls))
    return parts


def _list_display_math_rule(state, start_line: int, end_line: int, silent: bool) -> bool:
    r"""Recognize bracket-delimited display math inside Markdown list items."""
    if not state.blkIndent or state.is_code_block(start_line):
        return False
    def line_at(index: int) -> str:
        return state.src[state.bMarks[index] + state.tShift[index]:state.eMarks[index]]

    opening = line_at(start_line).strip()
    if not opening.startswith(r"\["):
        return False
    first = opening[2:]
    contents = []
    if r"\]" in first:
        body, tail = first.split(r"\]", 1)
        if tail.strip():
            return False
        contents.append(body)
        next_line = start_line + 1
    else:
        contents.append(first)
        current = start_line + 1
        while current < end_line:
            if state.sCount[current] < state.blkIndent and line_at(current).strip():
                return False
            line = line_at(current)
            if r"\]" in line:
                body, tail = line.split(r"\]", 1)
                if tail.strip():
                    return False
                contents.append(body)
                break
            contents.append(line)
            current += 1
        else:
            return False
        next_line = current + 1
    if not "\n".join(contents).strip():
        return False
    if not silent:
        token = state.push("math_block", "math", 0)
        token.content = "\n".join(contents).strip()
        token.map = [start_line, next_line]
        state.line = next_line
    return True


def _layout_directive_block_rule(state, start_line: int, end_line: int, silent: bool) -> bool:
    if state.is_code_block(start_line):
        return False
    # An unindented tag after a list belongs to the document. An indented tag
    # inside a list item keeps the same literal behavior as its inline form.
    if state.blkIndent and state.sCount[start_line] >= state.blkIndent:
        return False
    start = state.bMarks[start_line] + state.tShift[start_line]
    line = state.src[start:state.eMarks[start_line]].strip()
    match = re.fullmatch(r'''<(newpage|noindent)(?:\s+(?:[^<>"']|"[^"]*"|'[^']*')*)?\s*/?>''', line, flags=re.I)
    if not match:
        return False
    if not silent:
        token = state.push("page_break" if match.group(1).lower() == "newpage" else "noindent", "", 0)
        token.map = [start_line, start_line + 1]
        state.line = start_line + 1
    return True


def _html_block_rule(state, start_line: int, end_line: int, silent: bool) -> bool:
    start = state.bMarks[start_line] + state.tShift[start_line]
    line = state.src[start:state.eMarks[start_line]]
    if re.match(r"</?(?:br|p|newpage|noindent|img)(?=[\s/>])", line, flags=re.I):
        # Let Markdown tokenize controls and images inline so subsequent
        # headings, page breaks, lists, and formulas are still parsed normally.
        return False
    return html_block(state, start_line, end_line, silent)


class _HtmlLayoutParser(HTMLParser):
    def __init__(self, block_controls: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.block_controls = block_controls
        self.recognized = False
        self.parts: list[InlinePart] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.recognized = True
            self.parts.append(InlinePart("hardbreak"))
        elif self.block_controls and tag in {"p", "newpage"}:
            self.recognized = True
            self.parts.append(InlinePart("paragraph_break" if tag == "p" else "page_break"))
        elif self.block_controls and tag == "noindent":
            self.recognized = True
            self.parts.append(InlinePart("noindent"))

    def handle_endtag(self, tag: str) -> None:
        if self.block_controls and tag in {"p", "newpage"}:
            self.recognized = True
            if tag == "p":
                self.parts.append(InlinePart("paragraph_break"))
        elif self.block_controls and tag == "noindent":
            self.recognized = True
            self.parts.append(InlinePart("noindent_end"))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def _html_layout_parts(markup: str, block_controls: bool) -> list[InlinePart] | None:
    parser = _HtmlLayoutParser(block_controls)
    parser.feed(markup)
    parser.close()
    return parser.parts if parser.recognized else None


def _latex_inline_rule(state, silent: bool) -> bool:
    """Parse standard LaTeX ``\\(...\\)`` before CommonMark consumes the slashes."""
    if not state.src.startswith(r"\(", state.pos):
        return False
    closing = _find_latex_inline_end(state.src, state.pos + 2, state.posMax)
    if closing < 0:
        return False
    source = state.src[state.pos + 2:closing]
    if not source.strip():
        return False
    if not silent:
        token = state.push("math_inline", "math", 0)
        token.content = source.strip()
        token.markup = r"\("
    state.pos = closing + 2
    return True


def _find_latex_inline_end(text: str, start: int, end: int) -> int:
    depth = 0
    first_grouped_closing = -1
    index = start
    while index < end:
        char = text[index]
        if char == "\\":
            # Skip escaped braces and paired backslashes. A closing marker
            # inside a group such as \text{...} belongs to that group.
            if text.startswith(r"\)", index) and index + 2 <= end:
                if depth == 0:
                    return index
                if first_grouped_closing < 0:
                    first_grouped_closing = index
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        index += 1
    # Preserve the formula renderer's missing-brace diagnostic when the
    # user supplies an outer delimiter but leaves a group unfinished.
    return first_grouped_closing if depth else -1


def _append_paragraph_or_images(
    blocks: list[Block], parts: list[InlinePart], no_indent: bool = False,
) -> bool:
    """Return an unused no-indent directive for the immediately next paragraph."""
    current: list[InlinePart] = []
    for part in parts:
        if part.kind == "noindent":
            no_indent = True
        elif part.kind == "noindent_end":
            continue
        elif part.kind in {"image", "paragraph_break", "page_break"}:
            if _has_text(current):
                blocks.append(ParagraphBlock(current, no_indent=no_indent))
                no_indent = False
            current = []
            if part.kind == "image":
                blocks.append(ImageBlock(alt=part.alt, src=part.src))
                no_indent = False
            elif part.kind == "page_break":
                blocks.append(PageBreakBlock())
                no_indent = False
        else:
            current.append(part)
    if _has_text(current):
        blocks.append(ParagraphBlock(current, no_indent=no_indent))
        no_indent = False
    return no_indent


def _has_text(parts: list[InlinePart]) -> bool:
    return bool(parts_to_text(parts).strip()) or any(part.kind == "hardbreak" for part in parts)


class _HtmlMediaParser(HTMLParser):
    MEDIA_TAGS = {"img", "iframe", "video", "embed", "object"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[InlinePart] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag not in self.MEDIA_TAGS:
            return
        values = {name.lower(): value or "" for name, value in attrs}
        src = values.get("src") or values.get("data") or values.get("poster") or ""
        alt = values.get("alt") or values.get("title") or values.get("aria-label") or src or tag
        self.parts.append(InlinePart("image", text=alt, alt=alt, src=src))


def _html_media_parts(markup: str) -> list[InlinePart]:
    parser = _HtmlMediaParser()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:
        logger.debug("Could not parse inline HTML media markup: %r", markup, exc_info=True)
        return []
    return parser.parts


def _parse_table(tokens, start: int) -> tuple[TableBlock, int]:
    rows: list[list[list[InlinePart]]] = []
    row_spans: list[list[int]] = []
    row_rowspans: list[list[int]] = []
    row: list[list[InlinePart]] | None = None
    spans: list[int] | None = None
    rowspan_values: list[int] | None = None
    cell: list[InlinePart] | None = None
    cell_span = 1
    cell_rowspan = 1
    index = start + 1
    while index < len(tokens) and tokens[index].type != "table_close":
        token = tokens[index]
        if token.type == "tr_open":
            row = []
            spans = []
            rowspan_values = []
        elif token.type in {"th_open", "td_open"}:
            cell = []
            cell_span = 1
            cell_rowspan = 1
        elif token.type == "inline" and cell is not None:
            parts = _inline_to_parts(token)
            for part in parts:
                if part.kind == "text":
                    marker = re.match(r"\s*<!--docx-colspan=(\d+)-->", part.text)
                    if marker:
                        cell_span = max(0, int(marker.group(1)))
                        part.text = part.text[marker.end():]
                    row_marker = re.match(r"\s*<!--docx-rowspan=(\d+)-->", part.text)
                    if row_marker:
                        cell_rowspan = max(0, int(row_marker.group(1)))
                        part.text = part.text[row_marker.end():]
            cell.extend(part for part in parts if part.kind != "text" or part.text)
        elif token.type in {"th_close", "td_close"}:
            if row is not None and cell is not None:
                row.append(cell)
                if spans is not None:
                    spans.append(cell_span)
                if rowspan_values is not None:
                    rowspan_values.append(cell_rowspan)
            cell = None
        elif token.type == "tr_close":
            if row is not None:
                rows.append(row)
                row_spans.append(spans or [1] * len(row))
                row_rowspans.append(rowspan_values or [1] * len(row))
            row = None
            spans = None
            rowspan_values = None
        index += 1
    headers = rows[0] if rows else []
    body = rows[1:] if len(rows) > 1 else []
    header_colspans = row_spans[0] if row_spans else []
    body_colspans = row_spans[1:] if len(row_spans) > 1 else []
    header_rowspans = row_rowspans[0] if row_rowspans else []
    body_rowspans = row_rowspans[1:] if len(row_rowspans) > 1 else []
    return TableBlock(
        headers=headers,
        rows=body,
        header_colspans=header_colspans,
        row_colspans=body_colspans,
        header_rowspans=header_rowspans,
        row_rowspans=body_rowspans,
    ), index + 1


def _parse_list(tokens, start: int) -> tuple[ListBlock, int]:
    ordered = tokens[start].type == "ordered_list_open"
    start_number = int(tokens[start].attrGet("start") or 1)
    items: list[list[InlinePart]] = []
    index = start + 1
    while index < len(tokens) and tokens[index].type not in {"bullet_list_close", "ordered_list_close"}:
        if tokens[index].type != "list_item_open":
            index += 1
            continue
        index += 1
        parts: list[InlinePart] = []
        while index < len(tokens) and tokens[index].type != "list_item_close":
            token = tokens[index]
            if token.type == "inline":
                if parts:
                    parts.append(InlinePart("break"))
                parts.extend(_inline_to_parts(token))
            elif token.type in {"math_block", "amsmath"}:
                if parts:
                    parts.append(InlinePart("break"))
                parts.append(InlinePart("math", token.content.strip()))
            elif token.type in {"fence", "code_block"}:
                if parts:
                    parts.append(InlinePart("break"))
                parts.append(InlinePart("code", token.content.strip()))
            index += 1
        items.append(parts)
        index += 1
    return ListBlock(ordered=ordered, items=items, start=start_number), index + 1


def _normalize_inline(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("**", "").replace("__", "")
    text = text.replace("*", "")
    text = text.replace("`", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return text.strip()


def _protect_block_math(source: str) -> str:
    r"""Protect display-math blocks before Markdown parses their delimiters.

    Math is converted to a temporary fenced block and restored to a
    ``FormulaBlock`` after Markdown parsing. Existing ``$$...$$`` blocks and
    standard ``\[...\]`` blocks are supported. Fenced code is passed through
    unchanged so examples containing math delimiters remain literal code.
    """

    def replace(match: re.Match[str]) -> str:
        body = match.group(1).strip()
        return f"\n\n```math-block\n{body}\n```\n\n"

    def protect_segment(segment: str) -> str:
        segment = _normalize_copied_math(segment)
        # Markdown generated by some editors indents the opening delimiter
        # under a list item but leaves the formula and closing delimiter at
        # column zero. Repair only when the preceding line is a list item.
        list_formula = re.compile(
            r"(?m)^(?P<indent> {4,})\\\[[ \t]*\r?\n(?P<body>.*?)(?m:^[ \t]*\\\][ \t]*$)",
            re.S,
        )

        def indent_list_formula(match: re.Match[str]) -> str:
            previous = next((line for line in reversed(segment[:match.start()].splitlines()) if line.strip()), "")
            if not re.match(r"^\s*(?:\d+[.)]|[-+*])\s+\S", previous):
                return match.group(0)
            indent = match.group("indent")
            body_lines = match.group("body").splitlines()
            if any(re.match(r"^ {0,3}(?:\d+[.)]|[-+*])\s+\S", line) for line in body_lines):
                return match.group(0)
            body = "\n".join(indent + line.lstrip(" \t") for line in body_lines)
            return f"{indent}\\[\n{body}\n{indent}\\]"

        segment = list_formula.sub(indent_list_formula, segment)
        segment = re.sub(r"\$\$\s*\n?(.+?)\n?\s*\$\$", replace, segment, flags=re.S)
        return re.sub(
            r"(?ms)^[ \t]{0,3}\\\[\s*(.+?)\s*\\\][ \t]*$",
            replace,
            segment,
        )

    output: list[str] = []
    markdown_lines: list[str] = []
    fence_char: str | None = None
    fence_length = 0

    def flush_markdown() -> None:
        if markdown_lines:
            output.append(protect_segment("".join(markdown_lines)))
            markdown_lines.clear()

    for line in source.splitlines(keepends=True):
        if fence_char is None:
            opening = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
            if opening:
                flush_markdown()
                fence = opening.group(1)
                fence_char = fence[0]
                fence_length = len(fence)
                output.append(line)
            else:
                markdown_lines.append(line)
            continue

        output.append(line)
        closing = re.match(
            rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_length},}}[ \t]*(?:\r?\n)?$",
            line,
        )
        if closing:
            fence_char = None
            fence_length = 0

    flush_markdown()
    return "".join(output)


def _normalize_copied_math(source: str) -> str:
    r"""Repair editor-escaped math, only inside matched doubled delimiters.

    A doubled display delimiter or LaTeX commands provide evidence of copied
    math. Plain escaped parentheses remain literal in ordinary Markdown.
    Fenced code is excluded by the caller; backtick code spans stay untouched.
    """
    if r"\\[" not in source and r"\\(" not in source:
        return source
    # Markdown indented code is just as literal as fenced code. Exclude its
    # source ranges before considering backtick spans or copied delimiters.
    offsets = [0]
    for line in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    code_ranges = [
        (offsets[token.map[0]], offsets[token.map[1]])
        for token in MarkdownIt("commonmark").parse(source)
        if token.type == "code_block" and token.map
    ]
    if code_ranges:
        result: list[str] = []
        start = 0
        for left, right in code_ranges:
            result.extend((_normalize_copied_math(source[start:left]), source[left:right]))
            start = right
        result.append(_normalize_copied_math(source[start:]))
        return "".join(result)
    code_span = re.compile(r"(?<!`)(`+)(?!`)(.*?)\1(?!`)", re.S)
    pieces: list[tuple[bool, str]] = []
    start = 0
    for match in code_span.finditer(source):
        pieces.extend(((False, source[start:match.start()]), (True, match.group())))
        start = match.end()
    pieces.append((False, source[start:]))
    display = re.compile(r"(?<!\\)\\\\\[(.*?)\\\\\]", re.S)
    inline = re.compile(r"(?<!\\)\\\\\(((?:(?!\n[ \t]*\n).)*?)\\\\\)", re.S)
    copied = any(
        display.search(text) or any(
            re.search(r"\\(?:[A-Za-z]+|[_^])", match.group(1))
            for match in inline.finditer(text)
        )
        for is_code, text in pieces if not is_code
    )
    if not copied:
        return source

    def repair_body(body: str) -> str:
        # Some editors double every slash; others escape only delimiters and
        # Markdown punctuation. Do not confuse real aligned row breaks with
        # doubled command prefixes.
        if re.search(r"(?<!\\)\\\\[A-Za-z]+", body) and not re.search(r"(?<!\\)\\[A-Za-z]+", body):
            body = re.sub(r"\\{2,}", lambda m: "\\" * (len(m.group()) // 2) if len(m.group()) % 2 == 0 else m.group(), body)
        else:
            # Markdown copying can add one slash before already-escaped
            # punctuation while leaving commands and row breaks untouched.
            body = re.sub(r"(?<!\\)\\\\([{}$])", lambda m: "\\" + m.group(1), body)
        # Literal underscores in text arguments are intentional LaTeX escapes.
        text_ranges: list[tuple[int, int]] = []
        for match in re.finditer(r"\\(?:text\w*|mbox)\s*\{", body):
            depth, end = 1, match.end()
            while end < len(body) and depth:
                if body[end] == "\\":
                    end += 2
                    continue
                if body[end] == "{":
                    depth += 1
                elif body[end] == "}":
                    depth -= 1
                end += 1
            text_ranges.append((match.start(), end))
        body = re.sub(
            r"(?<!\\)\\([_^])",
            lambda m: m.group() if any(a <= m.start() < b for a, b in text_ranges) else m.group(1),
            body,
        )
        return re.sub(r"(?<!\\)\\{3}(?=\s|$)", lambda m: "\\" * 2, body)

    def repair(text: str) -> str:
        text = display.sub(lambda m: r"\[" + repair_body(m.group(1)) + r"\]", text)
        return inline.sub(lambda m: r"\(" + repair_body(m.group(1)) + r"\)", text)

    return "".join(text if is_code else repair(text) for is_code, text in pieces)


def _restore_block_math(blocks: list[Block]) -> list[Block]:
    restored: list[Block] = []
    for block in blocks:
        if isinstance(block, CodeBlock) and block.language == "math-block":
            restored.append(FormulaBlock(block.text.strip()))
        else:
            restored.append(block)
    return restored
