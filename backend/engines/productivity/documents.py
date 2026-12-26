"""Productivity, Intelligent Document Classification, Cross-Document Validation & Autonomous Form Filling."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Optional

from backend.engines.browser.browser_engine import browser_engine

SUPPORTED_DOC_EXTS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".csv", ".png", ".jpg", ".jpeg"}

_CLASSIFICATION_RULES: dict[str, tuple[str, ...]] = {
    "resume": ("experience", "education", "skills", "curriculum vitae", "resume"),
    "invoice": ("invoice", "subtotal", "tax", "amount due", "bill to", "gst"),
    "id_card": ("date of birth", "dob", "passport", "aadhaar", "pan", "identity", "license"),
    "bank_statement": ("account number", "ifsc", "balance", "statement period", "debit", "credit"),
    "contract": ("agreement", "terms and conditions", "party", "signature", "effective date"),
    "certificate": ("certificate", "awarded to", "completion", "certifies that"),
}


def classify_document(text: str) -> dict[str, Any]:
    """Classify document type from extracted text using keyword-density scoring."""
    lower = text.lower()
    scores: dict[str, int] = {}
    for doc_type, keywords in _CLASSIFICATION_RULES.items():
        hits = sum(1 for kw in keywords if kw in lower)
        if hits > 0:
            scores[doc_type] = hits
    if not scores:
        return {"doc_type": "general", "confidence": 0.25, "scores": {}}
    best_type = max(scores, key=lambda k: scores[k])
    total_hits = sum(scores.values())
    return {
        "doc_type": best_type,
        "confidence": round(min(1.0, scores[best_type] / max(2, total_hits)), 2),
        "scores": scores,
    }


def discover_local_documents(root_dir: str, query: str = "", limit: int = 25) -> list[dict[str, Any]]:
    base = Path(root_dir)
    if not base.exists() or not base.is_dir():
        return []
    q = query.strip().lower()
    results: list[dict[str, Any]] = []
    for path in base.rglob("*"):
        if len(results) >= limit:
            break
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_DOC_EXTS:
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
    p = Path(file_path)
    if not p.exists():
        return {"status": "error", "error": f"File not found: {file_path}"}
    ext = p.suffix.lower()
    try:
        if ext in (".txt", ".csv"):
            txt = p.read_text(encoding="utf-8", errors="replace")
            return {"status": "ok", "path": str(p), "ext": ext, "text": txt, "classification": classify_document(txt)}
        if ext == ".docx":
            from docx import Document

            doc = Document(str(p))
            txt = "\n".join(par.text for par in doc.paragraphs if par.text.strip())
            return {"status": "ok", "path": str(p), "ext": ext, "text": txt, "classification": classify_document(txt)}
        if ext == ".xlsx":
            from openpyxl import load_workbook

            wb = load_workbook(str(p), data_only=True)
            lines: list[str] = []
            for ws in wb.worksheets:
                lines.append(f"[Sheet: {ws.title}]")
                for row in ws.iter_rows(values_only=True):
                    if any(v is not None for v in row):
                        lines.append(" | ".join("" if v is None else str(v) for v in row))
            txt = "\n".join(lines)
            return {"status": "ok", "path": str(p), "ext": ext, "text": txt, "classification": classify_document(txt)}
        if ext == ".pptx":
            from pptx import Presentation

            prs = Presentation(str(p))
            chunks: list[str] = []
            for idx, slide in enumerate(prs.slides, start=1):
                for shape in slide.shapes:
                    if hasattr(shape, "text") and shape.text.strip():
                        chunks.append(f"[Slide {idx}] {shape.text.strip()}")
            txt = "\n".join(chunks)
            return {"status": "ok", "path": str(p), "ext": ext, "text": txt, "classification": classify_document(txt)}
        if ext in (".png", ".jpg", ".jpeg"):
            from PIL import Image
            import pytesseract

            txt = pytesseract.image_to_string(Image.open(str(p))).strip()
            return {"status": "ok", "path": str(p), "ext": ext, "text": txt, "classification": classify_document(txt)}
        if ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(str(p))
            pages = [page.extract_text() or "" for page in reader.pages]
            txt = "\n".join(pg.strip() for pg in pages if pg.strip())
            return {
                "status": "ok",
                "path": str(p),
                "ext": ext,
                "pages": len(reader.pages),
                "text": txt,
                "classification": classify_document(txt),
            }
        return {"status": "unsupported", "path": str(p), "ext": ext, "text": ""}
    except Exception as exc:
        return {"status": "error", "path": str(p), "error": str(exc)}


def validate_document_fields(text: str, required_patterns: Optional[list[str]] = None) -> dict[str, Any]:
    emails = sorted(set(re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text)))
    phones = sorted(set(re.findall(r"\b(?:\+?\d{1,3}[-\s]?)?\d{10}\b", text)))
    dates = sorted(set(re.findall(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b", text)))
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


def cross_validate_documents(documents: list[dict[str, str]]) -> dict[str, Any]:
    """Cross-check extracted email/phone consistency across multiple documents."""
    all_emails: dict[str, list[str]] = {}
    all_phones: dict[str, list[str]] = {}
    for doc in documents:
        name = doc.get("name", "unnamed")
        val = validate_document_fields(doc.get("text", ""))
        for e in val["emails"]:
            all_emails.setdefault(e.lower(), []).append(name)
        for p in val["phones"]:
            norm = re.sub(r"\D", "", p)[-10:]
            all_phones.setdefault(norm, []).append(name)

    conflicts: list[dict[str, Any]] = []
    if len(all_emails) > 1:
        conflicts.append({"field": "email", "values": all_emails})
    if len(all_phones) > 1:
        conflicts.append({"field": "phone", "values": all_phones})

    return {
        "consistent": len(conflicts) == 0,
        "conflicts": conflicts,
        "emails_found": sorted(all_emails.keys()),
        "phones_found": sorted(all_phones.keys()),
    }


def create_docx_report(output_path: str, title: str, sections: list[tuple[str, str]]) -> dict[str, Any]:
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
    required_fields: Optional[list[str]] = None,
    file_uploads: Optional[dict[str, str]] = None,
    submit_selector: Optional[str] = None,
    approved: bool = False,
) -> dict[str, Any]:
    """Autonomous form filling with missing-field detection, file uploads, and explicit submission gate."""
    missing = [f for f in (required_fields or []) if not str(field_values.get(f, "")).strip()]
    if missing:
        return {
            "status": "missing_required_information",
            "missing_fields": missing,
            "filled_fields": [],
            "submitted": False,
        }

    filled: list[str] = []
    uploaded: list[str] = []
    errors: list[dict[str, str]] = []

    for selector, value in field_values.items():
        res = await browser_engine.fill(selector, value, press_enter=False)
        if isinstance(res, dict) and res.get("status") == "error":
            errors.append({"selector": selector, "error": str(res.get("error"))})
        else:
            filled.append(selector)

    if file_uploads:
        page = getattr(browser_engine, "_page", None)
        for selector, file_path in file_uploads.items():
            if not Path(file_path).exists():
                errors.append({"selector": selector, "error": f"Upload file missing: {file_path}"})
                continue
            if page is None:
                errors.append({"selector": selector, "error": "Browser page not active"})
                continue
            try:
                await page.locator(selector).first.set_input_files(file_path)
                uploaded.append(selector)
            except Exception as exc:
                errors.append({"selector": selector, "error": str(exc)})

    if submit_selector and not approved:
        return {
            "status": "awaiting_submission_approval",
            "filled_fields": filled,
            "uploaded_files": uploaded,
            "errors": errors,
            "submit_selector": submit_selector,
            "submitted": False,
        }

    submitted = False
    if submit_selector and approved and not errors:
        sub_res = await browser_engine.click(submit_selector)
        submitted = not (isinstance(sub_res, dict) and sub_res.get("status") == "error")

    return {
        "status": "submitted" if submitted else "filled",
        "filled_fields": filled,
        "uploaded_files": uploaded,
        "errors": errors,
        "submitted": submitted,
    }
