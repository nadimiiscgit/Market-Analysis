"""PDF text extraction & targeted section chunking for Annual Reports and Concalls.

Uses pdfplumber (primary) with pypdf fallback. Enforces >= 500 chars/page
readability check (below that is flagged UNREADABLE so scanned PDFs cannot
trigger hallucinated LLM scores).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional

from ..provenance import sha256_file


SECTION_PATTERNS = {
    "auditor_report": re.compile(
        r"(independent\s+auditor'?s?\s+report|basis\s+for\s+(qualified|adverse)\s+opinion|key\s+audit\s+matters|caro\s+2020)",
        re.IGNORECASE,
    ),
    "related_party": re.compile(
        r"(related\s+party\s+(disclosures?|transactions?)|note\s+\d+.*related\s+part)",
        re.IGNORECASE,
    ),
    "contingent_liabilities": re.compile(
        r"(contingent\s+liabilities|commitments\s+and\s+contingencies)",
        re.IGNORECASE,
    ),
    "mda": re.compile(
        r"(management\s+discussion\s+and\s+analysis|industry\s+structure\s+and\s+developments)",
        re.IGNORECASE,
    ),
    "concall_qa": re.compile(
        r"(question[\s\-]+and[\s\-]+answer|moderator:|q&a\s+session|earnings\s+conference\s+call)",
        re.IGNORECASE,
    ),
}


@dataclass(frozen=True)
class ExtractedDocument:
    path: str
    sha256: str
    extractor: str
    page_count: int
    total_chars: int
    chars_per_page: float
    status: str  # OK or UNREADABLE
    full_text: str
    sections: Dict[str, str]

    def to_metadata(self) -> Dict[str, object]:
        d = asdict(self)
        d.pop("full_text", None)
        d["section_char_counts"] = {k: len(v) for k, v in self.sections.items()}
        d.pop("sections", None)
        return d


def _extract_pages_pdfplumber(path: Path) -> List[str]:
    import pdfplumber  # type: ignore

    pages: List[str] = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            pages.append(page.extract_text() or "")
    return pages


def _extract_pages_pypdf(path: Path) -> List[str]:
    from pypdf import PdfReader  # type: ignore

    reader = PdfReader(str(path))
    return [(page.extract_text() or "") for page in reader.pages]


def chunk_text(text: str, target_tokens: int = 30000, chars_per_token: int = 4) -> List[str]:
    """Split text into ~target_tokens chunks cleanly at paragraph boundaries."""
    max_chars = max(4000, int(target_tokens) * int(chars_per_token))
    if len(text) <= max_chars:
        return [text] if text else []
    chunks: List[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            split_at = text.rfind("\n\n", start + max_chars // 2, end)
            if split_at != -1:
                end = split_at
        chunks.append(text[start:end].strip())
        start = end
    return [c for c in chunks if c]


def extract_targeted_sections(pages: List[str], window_pages: int = 4) -> Dict[str, str]:
    """Pull focused windows around key governance/moat/concall sections."""
    out: Dict[str, str] = {}
    for sec_name, pattern in SECTION_PATTERNS.items():
        matched_indices = set()
        for idx, page_text in enumerate(pages):
            if pattern.search(page_text):
                for j in range(max(0, idx), min(len(pages), idx + window_pages)):
                    matched_indices.add(j)
        if matched_indices:
            ordered = sorted(matched_indices)
            out[sec_name] = "\n\n".join(
                f"[PAGE {i + 1}]\n{pages[i]}" for i in ordered
            )
    return out


def extract_pdf(
    path: Path | str,
    min_chars_per_page: int = 500,
) -> ExtractedDocument:
    pdf_path = Path(path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    file_hash = sha256_file(pdf_path)
    pages: Optional[List[str]] = None
    extractor = "none"

    try:
        pages = _extract_pages_pdfplumber(pdf_path)
        extractor = "pdfplumber"
    except Exception:
        try:
            pages = _extract_pages_pypdf(pdf_path)
            extractor = "pypdf"
        except Exception as exc:
            raise RuntimeError(
                f"Neither pdfplumber nor pypdf could extract {pdf_path}: {exc}"
            ) from exc

    page_count = len(pages)
    full_text = "\n\n".join(f"[PAGE {i + 1}]\n{p}" for i, p in enumerate(pages))
    total_chars = sum(len(p.strip()) for p in pages)
    chars_per_page = (total_chars / float(page_count)) if page_count > 0 else 0.0
    status = "OK" if (page_count > 0 and chars_per_page >= min_chars_per_page) else "UNREADABLE"
    sections = extract_targeted_sections(pages) if status == "OK" else {}

    return ExtractedDocument(
        path=str(pdf_path),
        sha256=file_hash,
        extractor=extractor,
        page_count=page_count,
        total_chars=total_chars,
        chars_per_page=round(chars_per_page, 1),
        status=status,
        full_text=full_text,
        sections=sections,
    )
