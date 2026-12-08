#!/usr/bin/env python3
"""Tiny, safe Markdown -> HTML renderer for the /privacy and /terms pages (stdlib only).

Supports what the legal drafts use: #-headings, paragraphs, bullet and numbered lists,
pipe tables, blockquotes, horizontal rules, **bold**, *italic*, `code`, [links](https://…)
and bare https:// URLs. All text is HTML-escaped first; only http(s)/mailto links are kept.
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brand  # noqa: E402

_LINK_RE = re.compile(r"\[([^\]]+)\]\(((?:https?://|mailto:|/)[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<![\"'=>])\b(https?://[^\s<>()\"'*]+[^\s<>()\"'.,;:*])")
_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_INTERNAL_NOTE_RE = re.compile(r"\s*\*\*\[ENG[^\]]*\]\*\*.*$")


def strip_internal_notes(md: str) -> str:
    """Drop authoring notes that the drafts say to delete before publishing.

    Removes the trailing "(delete before publishing)" section and **[ENG]** engineering notes.
    """
    lines = md.splitlines()
    out: list[str] = []
    for line in lines:
        if re.match(r"^#{1,6}\s.*delete before publishing", line, re.I):
            # Drop the preceding '---' rule too.
            while out and out[-1].strip() in {"", "---"}:
                out.pop()
            break
        if line.lstrip().startswith(("**[ENG", "**[ATTORNEY")):
            continue  # whole-paragraph notes to the engineer / attorney
        m = re.match(r"^(>\s*\*\*DRAFT[^*]*\*\*)", line)
        if m:
            line = m.group(1)  # keep the "draft" notice, drop the authoring instructions after it
        line = _INTERNAL_NOTE_RE.sub("", line)
        line = re.sub(r"\s*\*\*\[(?:ENG/)?ATTORNEY[^\]]*\]\*\*", "", line)  # inline **[ATTORNEY …]** notes
        line = re.sub(r"\s*\[(?:ENG/)?ATTORNEY\b[^\]]*\]", "", line)  # inline [ATTORNEY: …] notes
        out.append(re.sub(r"\s*\[ENG\b[^\]]*\]", "", line))
    return "\n".join(out).rstrip() + "\n"


def inline(text: str) -> str:
    out = html.escape(text, quote=False)
    codes: list[str] = []

    def keep_code(m: re.Match[str]) -> str:
        codes.append("<code>" + m.group(1) + "</code>")
        return f"\x00{len(codes) - 1}\x00"

    out = re.sub(r"`([^`]+)`", keep_code, out)
    links: list[str] = []

    def keep_link(m: re.Match[str]) -> str:
        href = html.escape(html.unescape(m.group(2)), quote=True)
        ext = ' target="_blank" rel="noopener noreferrer"' if href.startswith("http") else ""
        links.append(f'<a href="{href}"{ext}>{m.group(1)}</a>')
        return f"\x01{len(links) - 1}\x01"

    out = _LINK_RE.sub(keep_link, out)

    def bare(m: re.Match[str]) -> str:
        url = m.group(1)
        links.append(f'<a href="{html.escape(html.unescape(url), quote=True)}" target="_blank" rel="noopener noreferrer">{url}</a>')
        return f"\x01{len(links) - 1}\x01"

    out = _BARE_URL_RE.sub(bare, out)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", out)
    out = re.sub(r"\x01(\d+)\x01", lambda m: links[int(m.group(1))], out)
    out = re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], out)
    return out


def _cells(row: str) -> list[str]:
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|"):
        row = row[:-1]
    return [c.strip() for c in row.split("|")]


def render(md: str) -> str:
    lines = md.splitlines()
    out: list[str] = []
    i = 0
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append("<p>" + "<br>".join(inline(p) for p in para) + "</p>")
            para.clear()

    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if not stripped:
            flush()
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            flush()
            level = len(m.group(1))
            slug = re.sub(r"[^a-z0-9]+", "-", m.group(2).lower()).strip("-")[:60]
            out.append(f'<h{level} id="{slug}">{inline(m.group(2))}</h{level}>')
            i += 1
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            flush()
            out.append("<hr>")
            i += 1
            continue
        if stripped.startswith(">"):
            flush()
            quote: list[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip()[1:].strip())
                i += 1
            out.append("<blockquote>" + render("\n".join(quote)) + "</blockquote>")
            continue
        if stripped.startswith("|") and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            flush()
            head = _cells(stripped)
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            table = ["<div class=\"table-wrap\"><table><thead><tr>"]
            table += [f"<th>{inline(c)}</th>" for c in head]
            table.append("</tr></thead><tbody>")
            for r in rows:
                table.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>")
            table.append("</tbody></table></div>")
            out.append("".join(table))
            continue
        lm = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", line)
        if lm:
            flush()
            ordered = lm.group(2)[0].isdigit()
            tag = "ol" if ordered else "ul"
            items: list[str] = []
            while i < len(lines):
                cur = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", lines[i].rstrip())
                if cur and (cur.group(2)[0].isdigit()) == ordered:
                    items.append(cur.group(3))
                    i += 1
                elif cur and len(cur.group(1)) >= 2 and items:
                    items[-1] += "\n" + lines[i].rstrip()  # nested list item, kept as text block
                    i += 1
                elif lines[i].startswith(("  ", "\t")) and lines[i].strip() and items:
                    items[-1] += " " + lines[i].strip()
                    i += 1
                else:
                    break
            rendered = []
            for item in items:
                first, _, rest = item.partition("\n")
                body = inline(first)
                if rest.strip():
                    body += render("\n".join(l[2:] if l.startswith("  ") else l for l in rest.splitlines()))
                rendered.append(f"<li>{body}</li>")
            out.append(f"<{tag}>" + "".join(rendered) + f"</{tag}>")
            continue
        para.append(stripped)
        i += 1
    flush()
    return "\n".join(out)


LEGAL_PAGE_CSS = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:#12100e;color:#efe6d4;font:16px/1.65 Outfit,system-ui,-apple-system,Segoe UI,sans-serif}
.legal{max-width:820px;margin:0 auto;padding:28px 22px 80px}
.legal-top{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:18px;font-size:14px}
.legal-top a{color:#d4b26a;text-decoration:none}
.legal-top a:hover{text-decoration:underline}
.legal-brand{display:inline-flex;align-items:center;gap:8px}
.legal-brand svg{flex:none}
.legal-foot span{margin-left:auto;opacity:.75}
.legal-badge{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#12100e;background:#d4b26a;border-radius:999px;padding:3px 10px}
h1,h2,h3{font-family:"Cormorant Garamond",Georgia,serif;color:#f6eedd;line-height:1.2}
h1{font-size:2.2rem;margin:.2em 0 .5em}
h2{font-size:1.55rem;margin:1.8em 0 .5em;padding-top:.4em;border-top:1px solid rgba(212,178,106,.18)}
h3{font-size:1.2rem;margin:1.4em 0 .4em}
a{color:#e0b96b}
code{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.88em;background:rgba(255,255,255,.07);padding:.08em .35em;border-radius:4px}
blockquote{margin:1em 0;padding:.6em 1em;border-left:3px solid #d4b26a;background:rgba(212,178,106,.08);border-radius:0 8px 8px 0}
blockquote p{margin:.3em 0}
.table-wrap{overflow-x:auto;margin:1em 0}
table{border-collapse:collapse;width:100%;font-size:.93rem}
th,td{border:1px solid rgba(239,230,212,.15);padding:.5em .7em;text-align:left;vertical-align:top}
th{background:rgba(212,178,106,.12)}
li{margin:.25em 0}
hr{border:0;border-top:1px solid rgba(239,230,212,.15);margin:2em 0}
.legal-foot{margin-top:48px;font-size:13px;color:#a99d86;display:flex;gap:16px;flex-wrap:wrap}
.legal-foot a{color:#c9b48a}
@media print{body{background:#fff;color:#000}.legal-top,.legal-foot{display:none}h1,h2,h3{color:#000}}
"""


def refund_markdown(terms_md: str) -> str:
    """The public Refund Policy page: the price (Terms §8.1) and the refund terms (Terms §8.4), taken
    straight from the Terms of Service draft so the two can never disagree."""
    def section(heading: str) -> str:
        m = re.search(r"^###\s+" + re.escape(heading) + r"[^\n]*\n(.*?)(?=^#{2,3}\s|\Z)", terms_md, re.S | re.M)
        return m.group(1).strip() if m else ""
    price = section("8.1").split("\n\n")[0]
    refund = section("8.4")
    if not refund:
        raise ValueError("Terms of Service has no §8.4 Refund Policy")
    return ("# Refund Policy\n\n"
            "> **DRAFT — from our Terms of Service §8 (Digital Poster Purchases, License & Refunds).**\n\n"
            "## Price\n" + price + "\n\nA **free watermarked preview** is available before you pay.\n\n"
            "## Refunds\n" + refund + "\n\nSee the full [Terms of Service](/terms) (§8) and [Privacy Policy](/privacy).\n")


def legal_page(title: str, markdown_text: str) -> str:
    body = render(strip_internal_notes(markdown_text))
    t = html.escape(title)
    return (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{t} · {brand.BRAND_NAME}</title><meta name=\"robots\" content=\"noindex\">"
        f"<link rel=\"icon\" href=\"{html.escape(brand.favicon_data_uri(), quote=True)}\">"
        f"<style>{LEGAL_PAGE_CSS}</style></head><body><main class=\"legal\">"
        "<nav class=\"legal-top\"><a href=\"/\" class=\"legal-brand\">"
        + brand.compass_svg(22, ink="#d4b26a", light="#14110e", accent="#d4b26a", ticks=False)
        + f"<span>← Back to {brand.BRAND_NAME}</span></a>"
        "<span class=\"legal-badge\">Draft</span></nav>"
        f"<article>{body}</article>"
        "<footer class=\"legal-foot\"><a href=\"/privacy\">Privacy Policy</a><a href=\"/terms\">Terms of Service</a>"
        "<a href=\"/refund\">Refund Policy</a>"
        f"<a href=\"/\">{brand.BRAND_NAME}</a><span>© {brand.COPYRIGHT_YEAR} {brand.BRAND_NAME} · "
        f"<a href=\"mailto:{brand.SUPPORT_EMAIL}\">{brand.SUPPORT_EMAIL}</a></span></footer></main></body></html>"
    )
