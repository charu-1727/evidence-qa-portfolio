from evidence_qa.ingestion import extract_document


def _load(path):
    return extract_document(path.name, path.read_bytes())


def test_pdf_pages_tables_boilerplate_and_scans(fixtures_dir):
    chunks, report = _load(fixtures_dir / "vendor_report.pdf")
    assert report.pages == 5
    assert report.pages_without_text == [5]
    assert any("scanned" in w for w in report.warnings)
    assert not any("Vendor Security Report - Confidential" in c.text for c in chunks)  # header removed
    row = next(c for c in chunks if "CC7.2" in c.text)
    assert row.location.page == 2 and "table 1" in row.location.label
    assert "Test result: Exception: 2 of 25" in row.text  # header repeated per row
    assert not any("Penetration tests" in c.text for c in chunks)  # image-only page is not text


def test_pdf_neighbour_context_joins_split_list(fixtures_dir):
    chunks, _ = _load(fixtures_dir / "vendor_report.pdf")
    intro = next(c for c in chunks if c.text.startswith("The security programme is organised"))
    assert "governance, asset management" in intro.context_after


def test_docx_heading_path_nested_table_and_content_control(fixtures_dir):
    chunks, _ = _load(fixtures_dir / "change_policy.docx")
    cab = next(c for c in chunks if "Change Advisory Board" in c.text)
    assert cab.location.label == "Section '2.1 Standard changes', paragraph 2"
    assert "2 Change approval > 2.1 Standard changes" in cab.heading
    nested = next(c for c in chunks if "Data Engineering Manager" in c.text)
    assert "nested Table 2, row 2" in nested.location.label
    assert any("retained for seven years" in c.text for c in chunks)  # inside w:sdt


def test_docx_list_items_become_one_record(samples_dir):
    chunks, _ = _load(samples_dir / "Information security policy.docx")
    record = next(c for c in chunks if "cover at least" in c.text)
    assert "Customers; Users; Regulatory requirements such as GDPR" in record.text
    assert "paragraphs 2-5" in record.location.label


def test_xlsx_header_merged_blank_formula_hidden(fixtures_dir):
    chunks, report = _load(fixtures_dir / "control_register.xlsx")
    ac03 = next(c for c in chunks if "AC-03" in c.text and c.location.sheet == "Control Register")
    assert "Domain (B): Access Control" in ac03.text  # vertical merge filled
    assert ac03.location.cell_range == "A8:H8"
    ir02 = next(c for c in chunks if "IR-02" in c.text)
    assert "Implemented (Yes/No) (E): (blank)" in ir02.text  # hint row folded, blank explicit
    bc03 = next(c for c in chunks if "BC-03" in c.text)
    assert "Implemented (Yes/No) (E): No" in bc03.text
    assert report.formula_cells_without_value and "Old register 2023" in report.hidden_sheets
    assert not any(c.metadata.get("kind") == "record" and "(Yes/No)" == c.text.split(": ")[-1] for c in chunks)


def test_xlsx_real_template_escapes_are_cleaned(samples_dir):
    chunks, _ = _load(samples_dir / "Statement of applicability ISO27001-2022.xlsx")
    assert not any("_x0002_" in c.text for c in chunks)
    row = next(c for c in chunks if c.location.cell_range == "A8:J8")
    assert row.text.startswith("Nr. (A): 5.1 |")


def test_rejects_wrong_or_empty_files():
    import pytest
    with pytest.raises(ValueError):
        extract_document("x.docx", b"not a zip")
    with pytest.raises(ValueError):
        extract_document("x.txt", b"hello")
    with pytest.raises(ValueError):
        extract_document("x.pdf", b"")
