"""Text helpers: page chunking and keyword terms."""
from __future__ import annotations

import re

STOP = set("""a an and are as at be but by can did do does for from had has have how if in into is it its
of on or than that the their there these they this to was were what when where which who whom why will
with would according wiki page pages paper study give gives given report reports reported much many
current currently now value""".split())


def chunk_page(rel: str, text: str, max_chars: int = 1200) -> list[dict]:
    """Split one page into paragraph-packed chunks (no ids), each tagged with the page title."""
    out = []
    title = next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), rel)
    buf = ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        while len(para) > max_chars:                      # very long table or paragraph
            cut = para.rfind("\n", 0, max_chars)
            cut = cut if cut > 200 else max_chars
            out.append({"page": rel, "title": title, "text": (buf + "\n\n" + para[:cut]).strip()})
            buf, para = "", para[cut:].strip()
        if buf and len(buf) + len(para) > max_chars:
            out.append({"page": rel, "title": title, "text": buf})
            buf = ""
        buf = (buf + "\n\n" + para).strip()
    if buf:
        out.append({"page": rel, "title": title, "text": buf})
    return out


def terms(question: str) -> list[str]:
    """Lower-case keyword terms of a question, stop words dropped, order kept."""
    seen, out = set(), []
    for t in re.findall(r"[a-z0-9]+", question.lower()):
        if t not in STOP and len(t) > 1 and t not in seen:
            seen.add(t)
            out.append(t)
    return out
