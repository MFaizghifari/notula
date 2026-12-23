"""Generate the HTML viewer: one rapat.html per meeting (notulen +
tape-synced transcript) and an index.html dashboard at the Notula root.
Pages are fully self-contained — they must work offline from file://."""

import html
import json
import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent / "templates"


# --------------------------------------------------------------- markdown
def md_to_html(md: str) -> str:
    """Small converter for the markdown the LLM produces: headings, tables,
    lists, bold/italic/code. Not a general-purpose parser."""
    lines = md.splitlines()
    out = []
    i = 0
    in_ul, in_ol = False, False

    def close_lists():
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    while i < len(lines):
        line = lines[i]
        # table: header row + separator row
        if (
            line.strip().startswith("|")
            and i + 1 < len(lines)
            and re.match(r"^\s*\|[\s\-:|]+\|\s*$", lines[i + 1])
        ):
            close_lists()
            headers = [c.strip() for c in line.strip().strip("|").split("|")]
            out.append("<table><thead><tr>")
            out.extend(f"<th>{_inline(h)}</th>" for h in headers)
            out.append("</tr></thead><tbody>")
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                out.append(
                    "<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in cells) + "</tr>"
                )
                i += 1
            out.append("</tbody></table>")
            continue

        stripped = line.strip()
        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            close_lists()
            level = len(m.group(1))
            out.append(f"<h{level}>{_inline(m.group(2))}</h{level}>")
        elif re.match(r"^[-*]\s+", stripped):
            if not in_ul:
                close_lists()
                out.append("<ul>")
                in_ul = True
            item = re.sub(r"^[-*]\s+", "", stripped)
            out.append(f"<li>{_inline(item)}</li>")
        elif re.match(r"^\d+[.)]\s+", stripped):
            if not in_ol:
                close_lists()
                out.append("<ol>")
                in_ol = True
            item = re.sub(r"^\d+[.)]\s+", "", stripped)
            out.append(f"<li>{_inline(item)}</li>")
        elif stripped:
            close_lists()
            out.append(f"<p>{_inline(stripped)}</p>")
        else:
            close_lists()
        i += 1
    close_lists()
    return "\n".join(out)


def _inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    # timestamps like [12:34] or (1:02:33) become tape links
    text = re.sub(
        r"[\[(](\d{1,2}:\d{2}(?::\d{2})?)[\])]",
        lambda m: f'<a class="ts" data-t="{_to_seconds(m.group(1))}" href="#">{m.group(1)}</a>',
        text,
    )
    return text


def _to_seconds(ts: str) -> int:
    parts = [int(p) for p in ts.split(":")]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return parts[0] * 60 + parts[1]


def _embed_json(data) -> str:
    # "</" would close the <script> tag early
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


# --------------------------------------------------------------- meeting page
def render_meeting(folder: Path, meta: dict, segments: list, notulen_md: str | None,
                   audio_file: str | None) -> Path:
    template = (TEMPLATES / "rapat.html").read_text(encoding="utf-8")
    name = meta.get("name") or folder.name
    dur = meta.get("duration_seconds") or 0
    seg_data = [
        {"t": round(s.start, 1), "e": round(s.end, 1), "who": s.speaker, "text": s.text}
        for s in segments
    ]
    if notulen_md:
        # The .md repeats the meeting title and Waktu/Durasi for standalone
        # reading; the page header already shows both.
        body = [
            ln
            for ln in notulen_md.splitlines()
            if not ln.startswith("# ") and not ln.startswith("**Waktu:**")
        ]
        notulen_html = md_to_html("\n".join(body).strip())
    else:
        notulen_html = '<p class="empty">Notulen belum dibuat untuk rapat ini.</p>'
    page = (
        template.replace("{{TITLE}}", html.escape(name))
        .replace("{{META_LINE}}", html.escape(_meta_line(meta, dur)))
        .replace("{{NOTULEN}}", notulen_html)
        .replace("{{SEGMENTS}}", _embed_json(seg_data))
        .replace("{{AUDIO_FILE}}", html.escape(audio_file or ""))
    )
    out = folder / "rapat.html"
    out.write_text(page, encoding="utf-8")
    return out


def _meta_line(meta: dict, dur: int) -> str:
    parts = []
    if meta.get("started_at"):
        parts.append(meta["started_at"])
    if dur:
        m, s = divmod(int(dur), 60)
        h, m = divmod(m, 60)
        parts.append(f"{h} jam {m} menit" if h else f"{m} menit {s} detik")
    return " · ".join(parts)


# --------------------------------------------------------------- dashboard
def _count_action_items(notulen_text: str) -> int:
    m = re.search(r"##\s*Action Items\s*\n(.+?)(?:\n##|\Z)", notulen_text, re.DOTALL)
    if not m:
        return 0
    count = 0
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("|") or re.match(r"^\|[\s\-:|]+\|$", line):
            continue
        cells = [c.strip().lower() for c in line.strip("|").split("|")]
        if cells and cells[0] in ("no", "nomor"):
            continue  # header row
        count += 1
    return count


def build_index(out_dir: Path) -> Path:
    meetings = []
    if out_dir.exists():
        for folder in sorted(out_dir.iterdir(), reverse=True):
            meta_path = folder / "meta.json"
            if not folder.is_dir() or not meta_path.exists():
                continue
            try:
                meta = json.loads(meta_path.read_text())
            except (json.JSONDecodeError, OSError):
                continue
            summary, actions = "", 0
            notulen = folder / "notulen.md"
            if notulen.exists():
                text = notulen.read_text(encoding="utf-8")
                m = re.search(r"##\s*Ringkasan\s*\n(.+?)(?:\n##|\Z)", text, re.DOTALL)
                if m:
                    summary = " ".join(m.group(1).split())
                actions = _count_action_items(text)
            meetings.append(
                {
                    "folder": folder.name,
                    "name": meta.get("name") or folder.name,
                    "started_at": meta.get("started_at", ""),
                    "duration": meta.get("duration_seconds", 0),
                    "summary": summary,
                    "actions": actions,
                    "has_page": (folder / "rapat.html").exists(),
                }
            )
    stats = {
        "count": len(meetings),
        "seconds": sum(m["duration"] for m in meetings),
        "actions": sum(m["actions"] for m in meetings),
    }
    template = (TEMPLATES / "index.html").read_text(encoding="utf-8")
    page = template.replace(
        "{{DATA}}", _embed_json({"meetings": meetings, "stats": stats})
    )
    out = out_dir / "index.html"
    out_dir.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out
