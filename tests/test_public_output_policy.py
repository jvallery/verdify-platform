from __future__ import annotations

import base64

from verdify_public import output_policy as policy


def test_shared_decoder_resolves_web_and_base64_encodings():
    text = "USD None"
    percent_encoded = "".join(f"%{byte:02X}" for byte in text.encode())
    html_encoded = "".join(f"&#x{ord(char):x};" for char in text)
    json_unicode = "".join(f"\\u{ord(char):04x}" for char in text)
    base64_encoded = base64.b64encode(text.encode()).decode()
    base64_url_encoded = base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")
    double_base64 = base64.b64encode(base64_encoded.encode()).decode()
    encoded_values = [percent_encoded, html_encoded, json_unicode, base64_encoded, base64_url_encoded, double_base64]

    for encoded in encoded_values:
        assert policy.public_text_requires_decoding(f"before:{encoded}:after"), encoded
        decoded = policy.decode_public_text(f"before:{encoded}:after")
        assert not decoded.limit_hit
        assert f"before:{text}:after" in decoded.variants, encoded

    across_window = "x" * (policy.PUBLIC_DECODE_WINDOW_CHARS - 5) + " " + percent_encoded
    assert any(text in variant for variant in policy.decode_public_text(across_window).variants)


def test_shared_decoder_reports_limit_hits():
    oversized = "A" * (policy.PUBLIC_DECODE_MAX_BASE64_TOKEN_CHARS + 1)

    assert policy.decode_public_text(oversized).limit_hit
