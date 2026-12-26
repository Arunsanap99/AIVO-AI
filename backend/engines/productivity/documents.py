"""Professional Productivity, Local Document Discovery, OCR Validation & Autonomous Form Filling."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Optional

from backend.engines.browser.browser_engine import browser_engine

SUPPORTED_DOC_EXTS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".csv", ".png", ".jpg", ".jpeg"}


def discover_local_documents(root_dir: str, query: str = "", limit: int = 25) -> list[dict[str, Any]]:
    """Discover local documents by extension and optional filename query."""
    base = Path(root_dir)
    if not base.exists() or not base.is_dir():
        return []
    q = query.strip().lower()
    results: list[dict[str, Any]] = []
    for path in base.rglob("*"):
        if len(results) >= limit:
            break
        if not path.is_file():
            continue
        if path.suffix.lower() not in SUPPORTED_DOC_EXTS:
            continue
        if q and q not in path.name.lower():
            continue
        try:
            st = path.stat()
            results.append(
                {
                    "name": path.name,
                    "path": str(path),
                    "ext": path.suffix.lower(),
                    "size_bytes": st.st_size,
                    "modified_ts": round(st.st_mtime, 2),
                }
            )
        except OSError:
            continue
    return results


def extract_document_text(file_path: str) -> dict[str, Any]:
    """Extract text from txt/csv/docx/xlsx/pptx or OCR images (local Tesseract)."""
    p = Path(file_path)
    if not p.exists():
        return {"status": "error", "error": f"File not found: {file_path}"}
    ext = p.suffix.lower()
    try:
        if ext in (".txt", ".csv"):
            return {"status": "ok", "path": str(p), "ext": ext, "text": p.read_text(encoding="utf-8", errors="replace")}
        if ext == ".docx":
            from docx import Document

            doc = Document(str(p))
            text = "\n".join(par.text for par in doc.paragraphs if par.text.strip())
            return {"status": "ok", "path": str(p), "ext": ext, "text": text}
        if ext == ".xlsx":
            from openpyxl import load_workbook

            wb = load_workbook(str(p), data_only=True)
            lines: list[str] = []
            for ws in wb.worksheets:
                lines.append(f"[Sheet: {ws.title}]")
                for row in ws.iter_rows(values_only=True):
                    if any(v is not None for v in row):
                        lines.append(" | ".join("" if v is None else str(v) for v in row))
            return {"status": "ok", "path": str(p), "ext": ext, "text": "\n".join(lines)}
        if ext == ".pptx":
            from pptx import Presentation

            prs = Presentation(str(p))
            chunks: list[str] = []
            for idx, slide in enumerate(prs.slides, start=1):
                for shape in slide.shapes:
                    if hasattr(shape, "text") and shape.text.strip():
                        chunks.append(f"[Slide {idx}] {shape.text.strip()}")
            return {"status": "ok", "path": str(p), "ext": ext, "text": "\n".join(chunks)}
        if ext in (".png", ".jpg", ".jpeg"):
            from PIL import Image
            import pytesseract

            img = Image.open(str(p))
            text = pytesseract.image_to_string(img)
            return {"status": "ok", "path": str(p), "ext": ext, "text": text.strip()}
        return {"status": "unsupported", "path": str(p), "ext": ext, "text": ""}
    except Exception as exc:
        return {"status": "error", "path": str(p), "error": str(exc)}


def validate_document_fields(text: str, required_patterns: Optional[list[str]] = None) -> dict[str, Any]:
    """Validate common structured fields (email, phone, date, missing required fields)."""
    emails = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text)
    phones = re.findall(r"\b(?:\+?\d{1,3}[-\s]?)?\d{10}\b", text)
    dates = re.findall(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b", text)
    missing: list[str] = []
    if required_patterns:
        for req in required_patterns:
            if req.lower() not in text.lower():
                missing.append(req)
    return {
        "valid": len(missing) == 0,
        "emails": emails[:10],
        "phones": phones[:10],
        "dates": dates[:10],
        "missing_required": missing,
    }


def create_docx_report(output_path: str, title: str, sections: list[tuple[str, str]]) -> dict[str, Any]:
    """Generate a real formatted .docx report."""
    from docx import Document

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    doc.add_heading(title, level=0)
    for heading, body in sections:
        doc.add_heading(heading, level=1)
        doc.add_paragraph(body)
    doc.save(str(out))
    return {"status": "created", "path": str(out), "size_bytes": out.stat().st_size}


def create_xlsx_workbook(output_path: str, sheet_name: str, headers: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    """Generate a real .xlsx workbook with optional Excel formulas."""
    from openpyxl import Workbook

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]
    ws.append(headers)
    for r in rows:
        ws.append(r)
    wb.save(str(out))
    return {"status": "created", "path": str(out), "size_bytes": out.stat().st_size}


def create_pptx_deck(output_path: str, title: str, slides: list[tuple[str, str]]) -> dict[str, Any]:
    """Generate a real .pptx presentation deck."""
    from pptx import Presentation

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    prs = Presentation()
    title_slide = prs.slides.add_slide(prs.slide_layouts[0])
    title_slide.shapes.title.text = title
    for heading, content in slides:
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = heading
        s.placeholders[1].text = content
    prs.save(str(out))
    return {"status": "created", "path": str(out), "size_bytes": out.stat().st_size}


async def fill_web_form_with_approval(
    field_values: dict[str, str],
    submit_selector: Optional[str] = None,
    approved: bool = False,
) -> dict[str, Any]:
    """Autonomous browser form filling with explicit approval gate before final submission."""
    filled: list[str] = []
    errors: list[dict[str, str]] = []
    for selector, value in field_values.items():
        res = await browser_engine.fill(selector, value, press_enter=False)
        if isinstance(res, dict) and res.get("status") == "error":
            errors.append({"selector": selector, "error": str(res.get("error"))})
        else:
            filled.append(selector)

    if submit_selector and not approved:
        return {
            "status": "awaiting_submission_approval",
            "filled_fields": filled,
            "errors": errors,
            "submit_selector": submit_selector,
        }

    submitted = False
    if submit_selector and approved:
        sub_res = await browser_engine.click(submit_selector)
        submitted = not (isinstance(sub_res, dict) and sub_res.get("status") == "error")

    return {
        "status": "submitted" if submitted else "filled",
        "filled_fields": filled,
        "errors": errors,
        "submitted": submitted,
    }
