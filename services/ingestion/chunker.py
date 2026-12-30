"""Section-aware semantic chunker for policies, manuals, and scrubbed tickets."""

from __future__ import annotations

import re


def chunk_document(text: str, max_chars: int = 800) -> list[tuple[str, str]]:
    """Split markdown/plain text by headings into (section_name, chunk_text) pairs."""
    lines = text.strip().splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_section = "General"
    current_lines: list[str] = []

    for line in lines:
        heading_match = re.match(r"^#{1,3}\s+(.+)$", line.strip())
        if heading_match:
            if current_lines:
                sections.append((current_section, current_lines))
                current_lines = []
            current_section = heading_match.group(1).strip()
        else:
            current_lines.append(line)

    if current_lines:
        sections.append((current_section, current_lines))

    results: list[tuple[str, str]] = []
    for sec_name, sec_lines in sections:
        body = "\n".join(sec_lines).strip()
        if not body:
            continue
        if len(body) <= max_chars:
            results.append((sec_name, body))
            continue

        # Split oversized sections along paragraph boundaries
        buf = ""
        for para in body.split("\n\n"):
            p = para.strip()
            if not p:
                continue
            if len(buf) + len(p) + 2 <= max_chars:
                buf = f"{buf}\n\n{p}".strip()
            else:
                if buf:
                    results.append((sec_name, buf))
                buf = p
        if buf:
            results.append((sec_name, buf))

    return results
