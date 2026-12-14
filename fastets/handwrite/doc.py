"""A deliberately small Markdown reader for handwriting pages.

The studio is not a publishing pipeline; it has to understand the Markdown a
student actually types on a homework sheet:

    # heading          - bullet            1. numbered item
    > quote            --- rule            **bold**  *italic*  `code`
    [label](url)       ![alt](src)         $inline maths$   $$display maths$$

Anything else (tables, nested lists, HTML) survives as plain text rather than
being dropped, because losing a line of someone's essay is worse than
rendering it plainly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


@dataclass
class Span:
    """One run of text, or one inline formula, inside a block."""

    kind: str  # "text" | "formula"
    text: str


@dataclass
class Block:
    """One paragraph-level element."""

    kind: str  # para | h1 | h2 | h3 | li | quote | rule | math
    spans: List[Span] = field(default_factory=list)
    ordered: bool = False
    marker: str = ""  # "-", "•", "3." etc. for list items
    indent: int = 0  # in ems


_LI_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_H_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_HR_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_QUOTE_RE = re.compile(r"^\s{0,3}>\s?(.*)$")
_FENCE_RE = re.compile(r"^\s*```")

_INLINE_RE = re.compile(
    r"""
    (?P<math_inline>\$(?!\$)(?P<math_body>(?:\\.|[^$\\])+)\$)
  | (?P<bold>\*\*(?P<bold_body>.+?)\*\*)
  | (?P<italic>(?<![*\w])\*(?P<italic_body>[^*\n]+)\*(?!\*))
  | (?P<code>`(?P<code_body>[^`]+)`)
  | (?P<link>\[(?P<link_label>[^\]]*)\]\((?P<link_url>[^)]*)\))
  | (?P<image>!\[(?P<img_alt>[^\]]*)\]\((?P<img_src>[^)]*)\))
  | (?P<strike>~~(?P<strike_body>[^~]+)~~)
    """,
    re.X,
)


def _scan_inline(text: str, out: List[Span]) -> None:
    """Split one line into text and formula spans, dropping formatting marks."""

    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            out.append(Span("text", text[pos : match.start()]))
        if match.group("math_inline") is not None:
            out.append(Span("formula", match.group("math_body").strip()))
        elif match.group("bold") is not None:
            _scan_inline(match.group("bold_body"), out)
        elif match.group("italic") is not None:
            _scan_inline(match.group("italic_body"), out)
        elif match.group("code") is not None:
            out.append(Span("text", match.group("code_body")))
        elif match.group("link") is not None:
            label = match.group("link_label") or match.group("link_url") or ""
            out.append(Span("text", label))
        elif match.group("image") is not None:
            alt = match.group("img_alt") or ""
            out.append(Span("text", alt or "［图片］"))
        elif match.group("strike") is not None:
            _scan_inline(match.group("strike_body"), out)
        pos = match.end()
    if pos < len(text):
        out.append(Span("text", text[pos:]))


def parse_markdown(text: str) -> List[Block]:
    """Turn Markdown into a flat list of paragraph-level blocks."""

    blocks: List[Block] = []
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    in_fence = False
    fence_lines: List[str] = []
    paragraph: List[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if not paragraph:
            return
        joined = " ".join(part.strip() for part in paragraph if part.strip())
        paragraph = []
        if not joined:
            return
        # a paragraph that is nothing but one display formula becomes a math block
        whole = re.fullmatch(r"\$\$(.+?)\$\$", joined.strip(), re.S)
        if whole:
            blocks.append(Block("math", [Span("formula", whole.group(1).strip())]))
            return
        spans: List[Span] = []
        _scan_inline(joined, spans)
        if spans:
            blocks.append(Block("para", spans))

    while i < len(lines):
        line = lines[i]

        if in_fence:
            if _FENCE_RE.match(line):
                in_fence = False
                if fence_lines:
                    blocks.append(Block("para", [Span("text", " ".join(fence_lines))]))
                fence_lines = []
            else:
                fence_lines.append(line)
            i += 1
            continue

        if _FENCE_RE.match(line):
            flush_paragraph()
            in_fence = True
            i += 1
            continue

        if not line.strip():
            flush_paragraph()
            i += 1
            continue

        # display maths may span several lines; join until the closing $$
        stripped = line.strip()
        if stripped.startswith("$$"):
            flush_paragraph()
            collected = stripped
            while collected.count("$$") < 2 and i + 1 < len(lines):
                i += 1
                collected += "\n" + lines[i].strip()
            whole = re.fullmatch(r"\$\$(.+?)\$\$", collected.strip(), re.S)
            if whole:
                blocks.append(Block("math", [Span("formula", whole.group(1).strip())]))
            else:
                body = collected.strip().strip("$")
                blocks.append(Block("math", [Span("formula", body)]))
            i += 1
            continue

        if _HR_RE.match(line):
            flush_paragraph()
            blocks.append(Block("rule"))
            i += 1
            continue

        heading = _H_RE.match(line)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            spans = []
            _scan_inline(heading.group(2).strip(), spans)
            kind = "h1" if level == 1 else ("h2" if level == 2 else "h3")
            blocks.append(Block(kind, spans))
            i += 1
            continue

        quote = _QUOTE_RE.match(line)
        if quote:
            flush_paragraph()
            spans = []
            _scan_inline(quote.group(1).strip(), spans)
            blocks.append(Block("quote", spans))
            i += 1
            continue

        item = _LI_RE.match(line)
        if item:
            flush_paragraph()
            marker = item.group(2)
            ordered = marker[0].isdigit()
            indent = len(item.group(1).expandtabs(4)) // 2
            spans = []
            _scan_inline(item.group(3).strip(), spans)
            label = marker if ordered else "•"
            blocks.append(
                Block("li", spans, ordered=ordered, marker=label, indent=indent)
            )
            i += 1
            continue

        paragraph.append(line)
        i += 1

    if in_fence and fence_lines:
        blocks.append(Block("para", [Span("text", " ".join(fence_lines))]))
    flush_paragraph()
    return blocks


def display_text(blocks: List[Block]) -> str:
    """Rebuild a plain string from parsed blocks (used by tests)."""

    parts: List[str] = []
    for block in blocks:
        if block.kind == "rule":
            parts.append("")
            continue
        line = []
        for span in block.spans:
            if span.kind == "formula":
                line.append("$" + span.text + "$")
            else:
                line.append(span.text)
        if block.kind == "li":
            parts.append(block.marker + " " + "".join(line))
        else:
            parts.append("".join(line))
    return "\n".join(parts)


def plain_text_for_glyphs(text: str) -> str:
    """Characters a document needs, after Markdown and maths are stripped.

    Formulas are dropped entirely: they are rendered by mathtext, so the
    person never has to hand-write ``\\frac`` or a square root.
    """

    chars: List[str] = []
    for block in parse_markdown(text):
        if block.kind == "rule":
            continue
        for span in block.spans:
            if span.kind == "text":
                chars.append(span.text)
            else:
                chars.append(" ")
        chars.append("\n")
    return "".join(chars)
