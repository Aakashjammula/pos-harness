"""errors.explain: provider failures become a sentence saying what to change."""

from pos import errors


def test_lm_studio_context_overflow_says_to_reload_with_more_context():
    raw = Exception('Engine protocol predict stream returned an error: '
                    '{"code":500,"message":"Context size has been exceeded.","type":"server_error"}')
    msg = errors.explain(raw, "lmstudio:spark-x2.6-4b")
    assert "spark-x2.6-4b" in msg and "32K" in msg and "LM Studio" in msg


def test_llama_cpp_context_overflow_is_explained_too():
    msg = errors.explain(Exception("request exceeds the available context size"), "lmstudio:m")
    assert "context window" in msg


def test_unknown_errors_are_shown_as_they_are():
    assert errors.explain(Exception("something odd"), "lmstudio:m") == "something odd"
