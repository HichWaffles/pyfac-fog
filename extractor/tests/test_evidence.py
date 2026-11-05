from core.evidence import find_evidence, normalize_label, strip_line_numbers


def test_literal_match_tolerates_whitespace_and_case():
    span = find_evidence('Built   APIs with\nFastAPI and Docker', 'fastapi and docker')
    assert span is not None and span.quote == 'FastAPI and Docker'


def test_language_suffixes_are_part_of_the_name():
    text = 'Languages: C++, C#, Python'
    assert find_evidence(text, 'C') is None
    assert find_evidence(text, 'C++').quote == 'C++'
    assert find_evidence(text, 'C#').quote == 'C#'


def test_reworded_quote_is_rejected():
    assert find_evidence('Migrated 40 services to k8s on GKE', 'Migrated forty services to Kubernetes') is None


def test_empty_phrase():
    assert find_evidence('anything', '  ') is None


def test_quotes_can_span_numbered_lines_once_numbers_are_stripped():
    numbered = 'L001: Backend developer\nL002: 2021 - 2023\nL003: Python, Django'
    plain = strip_line_numbers(numbered)
    assert find_evidence(plain, 'Backend developer 2021 - 2023') is not None


def test_normalize_keeps_meaningful_punctuation_and_accents():
    assert normalize_label('  C++ ') == 'c++'
    assert normalize_label('.NET') == '.net'
    assert normalize_label('Développement   Web') == 'développement web'
    assert normalize_label('Node’s') == "node's"
