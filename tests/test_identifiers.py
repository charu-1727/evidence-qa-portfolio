from evidence_qa.identifiers import identifier_set, leading_identifiers


def test_annex_a_prefix_and_bare_number_are_the_same_control():
    assert identifier_set("control A.5.1") == identifier_set("control 5.1") == {"5.1"}
    assert identifier_set("5.10") == {"5.10"} != identifier_set("5.1")


def test_versions_and_dates_are_not_identifiers():
    assert identifier_set("TLS 1.3 is used") == set()
    assert identifier_set("version 2.0.1") == set()
    assert identifier_set("dated 26.05.2023") == set()


def test_soc2_and_family_ids_are_normalised():
    assert identifier_set("CC6.1 logical access") == {"cc6.1"}
    assert identifier_set("AC-01 and AC-2(3)") == {"ac-1", "ac-2(3)"}


def test_label_versus_cross_reference():
    assert leading_identifiers("Nr. (A): 5.1 | Topic") == {"5.1"}
    assert leading_identifiers("5.1 Password policy") == {"5.1"}
    assert leading_identifiers("Exceptions to 5.1 must be approved") == set()
