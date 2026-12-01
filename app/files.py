"""Files: the owner uploads documents (bank statements, invoices, Excel, PDFs, images); agents read them and
create real files (Excel with formulas, Word, CSV, Markdown) that the owner downloads.

Everything is plain Python (pypdf, openpyxl, zipfile) so nothing needs Windows DLLs.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import mimetypes
import re
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.sax.saxutils import escape

from .db import DATA_DIR, DB, ROOT, now

FILES_DIR = (DATA_DIR or ROOT) / "files"
MAX_UPLOAD = 25 * 1024 * 1024
MAX_MEDIA = 300 * 1024 * 1024
MEDIA = {".mp4", ".mov", ".mp3", ".wav", ".m4a", ".webm", ".srt"}
READ_LIMIT = 20000            # characters returned per read_file call
ALLOWED = {".pdf", ".csv", ".xlsx", ".xlsm", ".docx", ".txt", ".md", ".json", ".png", ".jpg", ".jpeg", ".webp",
           ".gif", ".tsv"} | MEDIA
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
               ".gif": "image/gif"}


def safe_filename(name: str) -> str:
    name = Path(name or "file").name
    name = re.sub(r"[^\w.\- ()&,+]", "_", name).strip(" .") or "file"
    return name[:120]


# ---------------------------------------------------------------------- storage
DB_FILE_LIMIT = 30 * 1024 * 1024    # files up to this size go in the database when it is Postgres


class FileStore:
    """Files on disk, or (online, with Postgres) inside the database, because free servers such as Render lose
    their disk on every restart. Set FILES_IN_DB=1 to force database storage."""

    def __init__(self, db: DB, folder: Path | None = None):
        import os
        self.db = db
        self.dir = Path(folder or FILES_DIR)
        self.in_db = db.pg or os.environ.get("FILES_IN_DB") == "1"

    def save(self, name: str, data: bytes, *, source: str, client_id: int | None = None,
             task_id: int | None = None, agent_id: int | None = None) -> dict:
        name = safe_filename(name)
        ext = Path(name).suffix.lower()
        if ext not in ALLOWED:
            raise ValueError(f"File type {ext or '(none)'} is not supported. Use PDF, CSV, Excel, Word, text or images.")
        if len(data) > (MAX_MEDIA if ext in MEDIA else MAX_UPLOAD):
            raise ValueError("File is too large (25 MB for documents, 300 MB for video/audio).")
        mime = IMAGE_TYPES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream"
        fid = self.db.insert(
            "INSERT INTO files(client_id, task_id, agent_id, name, mime, size, stored_name, source, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)", (client_id, task_id, agent_id, name, mime, len(data), source, now()))
        stored = f"{fid}_{name}"
        if self.in_db and len(data) <= DB_FILE_LIMIT:
            self.db.x("INSERT INTO file_blobs(file_id, data) VALUES (?, ?)", (fid, data))
            stored = "db:" + stored
        else:
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / stored).write_bytes(data)
        self.db.x("UPDATE files SET stored_name=? WHERE id=?", (stored, fid))
        return self.get(fid)

    def get(self, fid: int) -> dict | None:
        return self.db.one("SELECT * FROM files WHERE id=?", (fid,))

    def path(self, f: dict) -> Path:
        p = (self.dir / f["stored_name"]).resolve()
        if self.dir.resolve() not in p.parents:
            raise ValueError("Bad file path")
        return p

    def in_database(self, f: dict) -> bool:
        return str(f.get("stored_name", "")).startswith("db:")

    def data(self, f: dict) -> bytes:
        if self.in_database(f):
            row = self.db.one("SELECT data FROM file_blobs WHERE file_id=?", (f["id"],))
            if not row:
                raise ValueError("This file's contents are missing")
            return bytes(row["data"])
        return self.path(f).read_bytes()

    def delete(self, fid: int) -> None:
        f = self.get(fid)
        if f:
            if self.in_database(f):
                self.db.x("DELETE FROM file_blobs WHERE file_id=?", (fid,))
            else:
                try:
                    self.path(f).unlink(missing_ok=True)
                except ValueError:
                    pass
            self.db.x("DELETE FROM files WHERE id=?", (fid,))

    def for_task(self, task_id: int) -> list[dict]:
        """Files an agent may use on a task: this task's and its manager tasks' files, plus the client's files."""
        ids, cur, client = [], self.db.task(task_id), None
        while cur:
            ids.append(cur["id"])
            client = client or cur.get("client_id")
            cur = self.db.task(cur["parent_id"]) if cur.get("parent_id") else None
        ph = ",".join("?" * len(ids))
        rows = self.db.q(f"SELECT * FROM files WHERE task_id IN ({ph}) ORDER BY id", tuple(ids))
        if client:
            seen = {r["id"] for r in rows}
            rows += [r for r in self.db.q("SELECT * FROM files WHERE client_id=? ORDER BY id", (client,))
                     if r["id"] not in seen]
        # outputs of delegated (child) tasks too
        kids = [k["id"] for k in self.db.children(task_id)]
        if kids:
            seen = {r["id"] for r in rows}
            rows += [r for r in self.db.q(f"SELECT * FROM files WHERE task_id IN ({','.join('?' * len(kids))})",
                                          tuple(kids)) if r["id"] not in seen]
        return rows


# ---------------------------------------------------------------------- readers
def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        pages.append(f"--- Page {i} ---\n{text.strip()}")
    out = "\n\n".join(pages)
    if not re.search(r"\w{3,}", out.replace("Page", "")):
        out += ("\n\n[No readable text found. This PDF is probably a scan/photo. Ask the owner for a CSV/Excel "
                "export from the bank or accounting software, or a clearer digital PDF.]")
    return out


def _xlsx_sheets(data: bytes) -> dict[str, list[list]]:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    out = {}
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(values_only=True):
            if row is None:
                continue
            vals = ["" if v is None else v for v in row]
            while vals and vals[-1] == "":
                vals.pop()
            rows.append(vals)
        while rows and not rows[-1]:
            rows.pop()
        out[ws.title] = rows
    return out


def _csv_rows(data: bytes) -> list[list[str]]:
    text = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [r for r in csv.reader(io.StringIO(text), dialect)]


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    return re.sub(r"&amp;", "&", re.sub(r"&lt;", "<", re.sub(r"&gt;", ">", text))).strip()


def _rows_to_text(rows: list[list], start: int = 0) -> str:
    return "\n".join(f"{i + start + 1}: " + " | ".join(str(c) for c in r) for i, r in enumerate(rows))


def extract_text(f: dict, data: bytes, sheet: str | None = None) -> str:
    ext = Path(f["name"]).suffix.lower()
    if ext == ".pdf":
        return _pdf_text(data)
    if ext in (".xlsx", ".xlsm"):
        sheets = _xlsx_sheets(data)
        names = [sheet] if sheet and sheet in sheets else list(sheets)
        parts = [f"Sheets: {', '.join(sheets)}"]
        for n in names:
            parts.append(f"=== Sheet '{n}' ({len(sheets[n])} rows) ===\n{_rows_to_text(sheets[n])}")
        return "\n\n".join(parts)
    if ext in (".csv", ".tsv"):
        rows = _csv_rows(data)
        return f"CSV with {len(rows)} rows (row 1 is usually the header):\n{_rows_to_text(rows)}"
    if ext == ".docx":
        return _docx_text(data)
    if ext in IMAGE_TYPES:
        return "[image]"
    if ext in MEDIA - {".srt"}:
        return "[video/audio file: use transcribe to get the speech as text, or edit_video to edit it]"
    return data.decode("utf-8", errors="replace")


def read_for_agent(store: FileStore, f: dict, offset: int = 0, sheet: str | None = None,
                   images_ok: bool = False) -> str | list:
    """Text (paged) for the agent; for images, a Claude image block when the model can see images."""
    ext = Path(f["name"]).suffix.lower()
    data = store.data(f)
    if ext in IMAGE_TYPES:
        if not images_ok:
            return (f"File #{f['id']} '{f['name']}' is an image. Reading images needs a Claude model; ask the owner "
                    "to switch this agent to Claude on the Models page, or to provide the data as text/CSV.")
        if len(data) > 5 * 1024 * 1024:
            return "Image is larger than 5 MB; ask the owner for a smaller image."
        return [{"type": "text", "text": f"Image file #{f['id']} '{f['name']}':"},
                {"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[ext],
                                             "data": base64.b64encode(data).decode()}}]
    try:
        text = extract_text(f, data, sheet)
    except Exception as e:
        return f"Could not read '{f['name']}': {type(e).__name__}: {e}"
    total = len(text)
    chunk = text[offset:offset + READ_LIMIT]
    more = offset + READ_LIMIT < total
    head = f"File #{f['id']} '{f['name']}' ({total} characters"
    head += f", showing {offset}-{offset + len(chunk)}; call read_file again with offset={offset + READ_LIMIT} for more)" \
        if more or offset else ")"
    return head + ":\n" + chunk


# ---------------------------------------------------------------------- totals (exact maths, not the model's)
def parse_amount(v) -> Decimal | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return Decimal(str(v))
    s = str(v or "").strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")") or s.endswith("-") or s.upper().endswith(" DR")
    s = re.sub(r"(?i)\b(cr|dr)\b", "", s)
    s = re.sub(r"[^\d.,\-]", "", s)
    if s.count(",") and s.count(".") and s.rfind(",") > s.rfind("."):   # 1.234,56 (European)
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -abs(d) if neg else d


def table_rows(f: dict, data: bytes, sheet: str | None = None) -> list[list]:
    ext = Path(f["name"]).suffix.lower()
    if ext in (".csv", ".tsv"):
        return _csv_rows(data)
    if ext in (".xlsx", ".xlsm"):
        sheets = _xlsx_sheets(data)
        if not sheets:
            return []
        return sheets.get(sheet) if sheet in sheets else next(iter(sheets.values()))
    raise ValueError("Totals work on CSV or Excel files. For a PDF statement, first write the transactions to a CSV.")


def summarize(rows: list[list], group_by: str, sum_columns: list[str], filter_column: str = "",
              filter_contains: str = "") -> str:
    if not rows:
        return "The table is empty."
    header = [str(h).strip() for h in rows[0]]
    low = [h.lower() for h in header]

    def col(name: str) -> int:
        n = name.strip().lower()
        if n in low:
            return low.index(n)
        raise ValueError(f"No column '{name}'. Columns are: {', '.join(header)}")

    g = col(group_by) if group_by else None
    sums = [col(c) for c in sum_columns]
    fcol = col(filter_column) if filter_column else None
    totals: dict[str, list[Decimal]] = {}
    counts: dict[str, int] = {}
    skipped = 0
    for r in rows[1:]:
        if not any(str(c).strip() for c in r):
            continue
        if fcol is not None and filter_contains.lower() not in str(r[fcol] if fcol < len(r) else "").lower():
            continue
        key = str(r[g]).strip() if g is not None and g < len(r) else "(all)"
        key = key or "(blank)"
        vals = [parse_amount(r[c]) if c < len(r) else None for c in sums]
        if all(v is None for v in vals):
            skipped += 1
            continue
        t = totals.setdefault(key, [Decimal(0)] * len(sums))
        for i, v in enumerate(vals):
            t[i] += v or 0
        counts[key] = counts.get(key, 0) + 1
    if not totals:
        return "No numeric values found in those columns."
    grand = [sum(t[i] for t in totals.values()) for i in range(len(sums))]
    lines = [f"{group_by or 'All'} | rows | " + " | ".join(header[c] for c in sums)]
    for k in sorted(totals, key=lambda k: -abs(totals[k][0])):
        lines.append(f"{k} | {counts[k]} | " + " | ".join(f"{v:,.2f}" for v in totals[k]))
    lines.append(f"TOTAL | {sum(counts.values())} | " + " | ".join(f"{v:,.2f}" for v in grand))
    if skipped:
        lines.append(f"({skipped} rows had no number in the sum columns and were skipped)")
    return "Exact totals (computed by the app, not estimated):\n" + "\n".join(lines)


# ---------------------------------------------------------------------- writers
def _cell(v):
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("="):
            return s                       # Excel formula
        a = parse_amount(s) if re.fullmatch(r"\(?-?[\d,]+(\.\d+)?\)?", s) else None
        if a is not None:
            return float(a)
    return v


def make_xlsx(content: str) -> bytes:
    """content: JSON {"sheets": [{"name", "rows": [[...]], "col_widths"?: [..]}]} or plain CSV text."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    try:
        spec = json.loads(content)
        sheets = spec["sheets"] if isinstance(spec, dict) else [{"name": "Sheet1", "rows": spec}]
    except (json.JSONDecodeError, KeyError, TypeError):
        sheets = [{"name": "Sheet1", "rows": list(csv.reader(io.StringIO(content)))}]
    wb = Workbook()
    wb.remove(wb.active)
    for sh in sheets:
        ws = wb.create_sheet(str(sh.get("name") or "Sheet")[:31])
        for r in sh.get("rows", []):
            ws.append([_cell(v) for v in (r if isinstance(r, list) else [r])])
        if ws.max_row >= 1:
            for c in ws[1]:
                c.font = Font(bold=True)
                c.fill = PatternFill("solid", fgColor="DDE7F7")
        widths = sh.get("col_widths") or []
        for i, col in enumerate(ws.columns):
            letter = col[0].column_letter
            w = widths[i] if i < len(widths) else min(60, max(10, max(len(str(c.value or "")) for c in col) + 2))
            ws.column_dimensions[letter].width = w
            for c in col[1:]:
                if isinstance(c.value, (int, float)) or (isinstance(c.value, str) and c.value.startswith("=")):
                    c.number_format = "#,##0.00"
        ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_docx(markdown: str) -> bytes:
    """Minimal Word document from simple markdown: # headings, - bullets, **bold**, | tables |, paragraphs."""
    body = []

    def runs(text: str) -> str:
        out = []
        for part in re.split(r"(\*\*[^*]+\*\*)", text):
            if not part:
                continue
            bold = part.startswith("**") and part.endswith("**")
            t = escape(part[2:-2] if bold else part)
            out.append(f'<w:r>{"<w:rPr><w:b/></w:rPr>" if bold else ""}<w:t xml:space="preserve">{t}</w:t></w:r>')
        return "".join(out)

    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            trs = "".join("<w:tr>" + "".join(
                f'<w:tc><w:tcPr><w:tcW w:w="0" w:type="auto"/></w:tcPr><w:p>{runs(("**" + c + "**") if ri == 0 and c else c)}</w:p></w:tc>'
                for c in r) + "</w:tr>" for ri, r in enumerate(rows))
            body.append('<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="0" w:type="auto"/>'
                        '<w:tblBorders><w:top w:val="single" w:sz="4"/><w:left w:val="single" w:sz="4"/>'
                        '<w:bottom w:val="single" w:sz="4"/><w:right w:val="single" w:sz="4"/>'
                        '<w:insideH w:val="single" w:sz="4"/><w:insideV w:val="single" w:sz="4"/></w:tblBorders>'
                        f"</w:tblPr>{trs}</w:tbl><w:p/>")
            continue
        m = re.match(r"^(#{1,3})\s+(.*)", line)
        if m:
            size = {1: 36, 2: 30, 3: 26}[len(m.group(1))]
            body.append(f'<w:p><w:r><w:rPr><w:b/><w:sz w:val="{size}"/></w:rPr>'
                        f'<w:t xml:space="preserve">{escape(m.group(2))}</w:t></w:r></w:p>')
        elif re.match(r"^\s*[-*]\s+", line):
            body.append(f'<w:p><w:pPr><w:ind w:left="360"/></w:pPr>{runs("• " + re.sub(r"^\s*[-*]\s+", "", line))}</w:p>')
        elif line.strip():
            body.append(f"<w:p>{runs(line)}</w:p>")
        else:
            body.append("<w:p/>")
        i += 1
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           + "".join(body) + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" '
           'w:bottom="1134" w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   "</Relationships>")
        z.writestr("word/document.xml", doc)
    return buf.getvalue()


def build_file(fmt: str, content: str) -> tuple[bytes, str]:
    fmt = fmt.lower().lstrip(".")
    if fmt in ("xlsx", "excel"):
        return make_xlsx(content), ".xlsx"
    if fmt in ("docx", "word"):
        return make_docx(content), ".docx"
    if fmt in ("csv", "md", "txt", "json"):
        return content.encode("utf-8"), "." + fmt
    raise ValueError("format must be xlsx, docx, csv, md, txt or json")
