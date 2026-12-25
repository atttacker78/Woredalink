from backend.matching.candidate_generator import normalize_code, normalize_name


def test_normalize_name_handles_case_punctuation_and_spacing():
    assert normalize_name("  North-Shewa / Zone ") == "north shewa zone"


def test_normalize_name_handles_none():
    assert normalize_name(None) == ""


def test_normalize_code_removes_whitespace_and_uppercases():
    assert normalize_code(" et-123  ab ") == "ET-123AB"


def test_normalize_code_handles_none():
    assert normalize_code(None) == ""
