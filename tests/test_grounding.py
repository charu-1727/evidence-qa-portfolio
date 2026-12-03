from evidence_qa.grounding import ground_citations, locate_quote, unsupported_numbers
from evidence_qa.models import EvidenceChunk, SourceLocation

TEXT = "Data in transit is protected using TLS 1.3. The evidence register is reviewed every quarter."


def _chunk(cid, text):
    return EvidenceChunk(cid, "d.pdf", "pdf", text, SourceLocation("Page 1", page=1))


def test_exact_quote_gives_offsets():
    score, span = locate_quote("protected using TLS 1.3", TEXT)
    assert score == 1.0 and TEXT[span[0]:span[1]] == "protected using TLS 1.3"


def test_small_rewording_is_accepted_fabrication_is_not():
    assert locate_quote("evidence register reviewed every quarter", TEXT)[0] >= 0.85
    assert locate_quote("reviewed annually by the board of directors", TEXT)[0] < 0.85


def test_wrong_id_with_real_quote_is_reattributed():
    aliases = {"E1": _chunk("a", "Backups are kept for 30 days."), "E2": _chunk("b", TEXT)}
    cites, notes = ground_citations([{"id": "E1", "quote": "reviewed every quarter"}], aliases)
    assert cites[0].verified and cites[0].chunk.id == "b"
    assert any("re-attributed" in n for n in notes)


def test_numbers_must_come_from_cited_evidence():
    aliases = {"E1": _chunk("a", "Incidents are reported within 24 hours.")}
    cites, _ = ground_citations([{"id": "E1", "quote": "reported within 24 hours"}], aliases)
    assert unsupported_numbers("Within 24 hours", cites) == set()
    assert unsupported_numbers("Within 48 hours", cites) == {"48"}
