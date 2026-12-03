"""Render a PDF page as PNG with the supporting quote highlighted (stretch goal).

The quote was already verified to exist in the cited record, so we search for
it on the cited page and paint every hit; if layout breaks the exact string
(hyphenation, line wraps), we fall back to highlighting the record's bbox.
"""

from __future__ import annotations

import re

import pymupdf


def render_pdf_page(pdf_bytes: bytes, page_number: int, quote: str = "",
                    bbox: tuple[float, float, float, float] | None = None, zoom: float = 1.6) -> bytes:
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
        if not 1 <= page_number <= document.page_count:
            raise ValueError("page out of range")
        page = document[page_number - 1]
        rects = []
        if quote:
            rects = page.search_for(quote.strip()[:200])
            if not rects and "|" in quote:
                # table-row records read "Header: value | Header: value"; search the values
                for piece in re.split(r"\s*\|\s*", quote):
                    value = re.sub(r"^[^:]{1,40}:\s*", "", piece).strip()
                    if len(value) >= 3:
                        rects += page.search_for(value)
            if not rects:
                # the first / last few words survive line wraps and hyphenation better
                words = quote.split()
                for piece in (" ".join(words[:6]), " ".join(words[-6:])):
                    if len(piece) > 8:
                        rects += page.search_for(piece)
        for rect in rects:
            page.add_highlight_annot(rect).update()
        if not rects and bbox:
            annot = page.add_rect_annot(pymupdf.Rect(*bbox))
            annot.set_colors(stroke=(0.95, 0.6, 0.0))
            annot.set_border(width=2)
            annot.update()
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), annots=True)
        return pix.tobytes("png")
