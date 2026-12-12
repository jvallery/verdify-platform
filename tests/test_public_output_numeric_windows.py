"""The fast numeric check must agree with the original full-string expression."""

import importlib.util
import itertools
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def guard():
    path = Path(__file__).resolve().parents[1] / "scripts" / "check-public-output.py"
    spec = importlib.util.spec_from_file_location("guard_numeric_windows", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        del sys.modules[spec.name]


def check_original(guard, text):
    expected = bool(guard.INVALID_VALUE_RE.search(text))
    assert guard._has_invalid_value(text) == expected, repr(text)
    return expected


def test_numeric_rules_match_original_across_delimiters(guard):
    edges = ("", "<", ">", ",", ";", "{", "}", "[", "]", "|", "#", "\r\n", "_", "x", "-", "\u00a0")
    values = (
        "USD +.inf",
        '"None" US$',
        "price_kg:None",
        "max-width:none",
        "opacity:none",
        "score='None'",
        "nAn%",
        "-Infinity kWh",
        "ınfPa",
        ".İnF °C",
        "NaN",
        "xNaN",
        "none",
        "0",
        "infographic",
        "provenance",
        "value: null",
    )
    for left, value, right in itertools.product(edges, values, edges):
        check_original(guard, left + value + right)


def test_exact_context_across_windows(guard):
    for text in (
        'information;<svg fill="none">;cost: "none"',
        'display:none; none here; "a,b;{x}<>": -Infinity,',
        "none but ratio = .NaN\n",
        "none; nAn; $99",
        "USD" + " " * 4096 + "None",
        "score:none" + "\u00a0" * 4096 + ">",
        "information,none,NaN,more",
        'price: 0, "score": "NaN"}',
        "a><b><cost=none>",
        "opacity:none\nignored",
    ):
        assert check_original(guard, text)
    for text in (
        "opacity:none<",
        "opacity:none{",
        "score:none<value:0>",
        "score:none" + "\u00a0" * 4096 + "<",
        "max-inline-size: none; max-height: none;",
        "USD infinity-pool",
        "USD none_",
        "fooUSD:None",
        "xNaN%",
        "information, provenance, none available",
        "x='none';<svg fill=\"none\">",
        "value: null",
    ):
        assert not check_original(guard, text)


def test_dense_input_falls_back_without_losing_late_matches(guard):
    for count in (guard._MAX_VALUE_WINDOWS - 1, guard._MAX_VALUE_WINDOWS, guard._MAX_VALUE_WINDOWS + 1):
        prefix = "display:none;" * count
        assert not check_original(guard, prefix)
        for suffix in ("$None", "NonePa", "opacity:none;", '"a,b": +NaN,', "none;[.inf]"):
            assert check_original(guard, prefix + suffix)


def test_sparse_searches_are_bounded_before_full_fallback(guard, monkeypatch):
    calls = []
    original = guard.OTHER_INVALID_VALUE_RE

    class Observe:
        def search(self, text, start=0, end=None):
            calls.append(text[start:end])
            return original.search(text, start, len(text) if end is None else end)

    monkeypatch.setattr(guard, "OTHER_INVALID_VALUE_RE", Observe())
    assert not check_original(guard, "<p>ordinary prose</p>" * 128)
    assert not calls
    assert not check_original(guard, "<body>ordinary prose;<svg fill='none' data-label='none'>more prose</svg></body>")
    assert calls == ["svg fill='none' data-label='none'>"]

    calls.clear()
    dense = "display:none;" * (guard._MAX_VALUE_WINDOWS + 16)
    assert not check_original(guard, dense)
    assert len(calls) == guard._MAX_VALUE_WINDOWS + 1
    assert calls[-1] == dense


def test_unicode_i_in_plain_values_follows_the_same_rules_as_decoded_text(guard):
    # Unicode regex matching equates both of these with I. Plain casefold
    # turns one into two code points and leaves the other dotless.
    for initial in ("i", "I", "İ", "ı"):
        for prefix, suffix in itertools.product(
            ("score: ", "value: -.", "USD ", "x", "[", ""),
            ("", "Pa", "%", ";", "]", "ographic", "_", "-pool"),
        ):
            text = prefix + initial + "NF" + suffix
            expected = check_original(guard, text)
            assert ("invalid-rendered-value" in guard._value_reasons(text)) == expected, repr(text)
    for text in ("score:%20%C4%B1nf", r"score: \u0130nf", "score: &#304;NF", "score: &#305;nf"):
        assert "invalid-rendered-value" in guard._value_reasons(text), repr(text)


def test_plain_and_decoded_variants_reach_exact_rules(guard):
    for text in (
        "score: ınf",
        "value: İNF",
        "USD%4e%6f%6e%65",
        "amount&#58; &#78;one",
        r"price:\u004eone",
        "USD%2520NaN",
        "opacity%3Anone%3B",
    ):
        assert "invalid-rendered-value" in guard._value_reasons(text), repr(text)
    for text in ("max-width%3A%20none%3B", "price: null", "information&#59; provenance"):
        assert not guard._value_reasons(text), repr(text)
