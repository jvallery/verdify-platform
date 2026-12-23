"""Publication policy shared by the public API and generated Lab content."""

from __future__ import annotations

import base64
import binascii
import html
import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import unquote, unquote_plus

PUBLIC_DECODE_WINDOW_CHARS = 64 * 1024
PUBLIC_DECODE_OVERLAP_CHARS = 1024
PUBLIC_DECODE_MAX_ROUNDS = 6
PUBLIC_DECODE_MAX_VARIANTS_PER_WINDOW = 24
PUBLIC_DECODE_MAX_BASE64_TOKENS = 64
PUBLIC_DECODE_MAX_BASE64_TOKEN_CHARS = 512
PUBLIC_DECODE_MAX_BASE64_RESULT_CHARS = 2048
PUBLIC_DECODE_MAX_INPUT_CHARS = 4 * 1024 * 1024
JSON_UNICODE_ESCAPE_RE = re.compile(r"\\+u([0-9a-f]{4})", flags=re.IGNORECASE)
URL_ESCAPE_RE = re.compile(r"%[0-9a-f]{2}", flags=re.IGNORECASE)
BASE64_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_+/=-])([A-Za-z0-9_+/-]{8,}={0,2})(?![A-Za-z0-9_+/=-])")
PADDED_BASE64_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_+/=-])[A-Za-z0-9_+/-]{6,}={1,2}(?![A-Za-z0-9_+/=-])")
OVERSIZED_BASE64_TOKEN_RE = re.compile(
    rf"(?<![A-Za-z0-9_+/=-])[A-Za-z0-9_+/-]{{{PUBLIC_DECODE_MAX_BASE64_TOKEN_CHARS + 1},}}"
)
UNPADDED_BASE64_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_+/=-])"
    r"(?=[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_+/=-]))"
    r"(?=[A-Za-z0-9_-]*[A-Z])(?=[A-Za-z0-9_-]*[0-9_-])[A-Za-z0-9_-]+"
)
DATA_IMAGE_BASE64_RE = re.compile(
    r"(data:image/(?:png|jpe?g);base64,)[A-Za-z0-9+/]+={0,2}",
    flags=re.IGNORECASE,
)
SQL_ALIAS_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class PublicDecodeResult:
    """Bounded textual representations plus whether any decoder bound was hit."""

    variants: tuple[str, ...]
    limit_hit: bool = False


def _sql_alias(value: str) -> str:
    if not SQL_ALIAS_RE.fullmatch(value):
        raise ValueError("invalid SQL alias")
    return value


def public_crop_zone_joins(
    crop_alias: str = "c",
    position_alias: str = "p",
    shelf_alias: str = "sh",
    legacy_zone_alias: str = "legacy_zone",
) -> str:
    """Shared canonical → linked-position → legacy zone resolution joins."""
    crop = _sql_alias(crop_alias)
    position = _sql_alias(position_alias)
    shelf = _sql_alias(shelf_alias)
    legacy = _sql_alias(legacy_zone_alias)
    return (
        f"LEFT JOIN positions {position} ON {position}.id = {crop}.position_id "
        f"AND {position}.greenhouse_id = {crop}.greenhouse_id "
        f"LEFT JOIN shelves {shelf} ON {shelf}.id = {position}.shelf_id "
        f"LEFT JOIN zones {legacy} ON {crop}.zone_id IS NULL "
        f"AND {shelf}.zone_id IS NULL "
        f"AND {legacy}.greenhouse_id = {crop}.greenhouse_id "
        f"AND lower(btrim({legacy}.slug)) = lower(btrim({crop}.zone))"
    )


def public_crop_zone_identity_sql(
    crop_alias: str = "c",
    shelf_alias: str = "sh",
    legacy_zone_alias: str = "legacy_zone",
) -> str:
    """Return the single fail-closed zone identity precedence expression."""
    crop = _sql_alias(crop_alias)
    shelf = _sql_alias(shelf_alias)
    legacy = _sql_alias(legacy_zone_alias)
    return f"COALESCE({crop}.zone_id, {shelf}.zone_id, {legacy}.id)"


def public_crop_sql_predicate(slug_expression: str, name_expression: str) -> str:
    """SQL half of the identity check: a crop is public only with a catalog slug and a name."""
    return (
        f"{slug_expression} IS NOT NULL "
        f"AND btrim({slug_expression}) <> '' "
        f"AND {name_expression} IS NOT NULL "
        f"AND btrim({name_expression}) <> ''"
    )


def public_crop_zone_predicate(
    zone_expression: str,
    slug_expression: str,
    name_expression: str,
    *,
    crop_alias: str = "c",
) -> str:
    """Single shared zone-membership plus crop-identity predicate."""
    return (
        f"{public_crop_zone_identity_sql(crop_alias)} = {zone_expression} "
        f"AND {public_crop_sql_predicate(slug_expression, name_expression)}"
    )


def _present(value: object) -> bool:
    return bool(str(value or "").strip())


def _text_windows(text: str) -> Iterator[str]:
    if len(text) <= PUBLIC_DECODE_WINDOW_CHARS:
        yield text
        return
    step = PUBLIC_DECODE_WINDOW_CHARS - PUBLIC_DECODE_OVERLAP_CHARS
    for start in range(0, len(text), step):
        yield text[start : start + PUBLIC_DECODE_WINDOW_CHARS]


def _decode_base64_token(token: str) -> tuple[str | None, bool]:
    if len(token) > PUBLIC_DECODE_MAX_BASE64_TOKEN_CHARS:
        return None, True
    padded = token + "=" * (-len(token) % 4)
    for altchars in (None, b"-_"):
        try:
            decoded = base64.b64decode(padded, altchars=altchars, validate=True)
            text = decoded.decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            continue
        if len(text) > PUBLIC_DECODE_MAX_BASE64_RESULT_CHARS:
            return None, True
        if not text:
            continue
        if any((ord(char) < 32 and char not in "\t\r\n") or ord(char) > 126 for char in text):
            continue
        return text, False
    return None, False


def _decode_base64_tokens(text: str) -> tuple[str, bool]:
    decoded_count = 0
    limit_hit = False

    def replace(match: re.Match[str]) -> str:
        nonlocal decoded_count, limit_hit
        # Data-URI payloads are typed binary representations. The artifact
        # scanner handles them as images; the shared prose decoder must not
        # reinterpret compressed pixels as text.
        if text[max(0, match.start() - 8) : match.start()].casefold() == ";base64,":
            return match.group(0)
        if decoded_count >= PUBLIC_DECODE_MAX_BASE64_TOKENS:
            limit_hit = True
            return match.group(0)
        decoded, token_limit_hit = _decode_base64_token(match.group(1))
        limit_hit = limit_hit or token_limit_hit
        if decoded is None:
            return match.group(0)
        decoded_count += 1
        return decoded

    return BASE64_TOKEN_RE.sub(replace, text), limit_hit


def _transforms(value: str) -> tuple[list[str], bool]:
    transforms: list[str] = []
    limit_hit = False
    if "\\" in value and JSON_UNICODE_ESCAPE_RE.search(value):
        transforms.append(JSON_UNICODE_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 16)), value))
    if "&" in value and ";" in value:
        transforms.append(html.unescape(value))
    if URL_ESCAPE_RE.search(value):
        transforms.extend((unquote(value), unquote_plus(value)))
    if _has_base64_decode_candidate(value):
        decoded, base64_limit_hit = _decode_base64_tokens(value)
        transforms.append(decoded)
        limit_hit = limit_hit or base64_limit_hit
    return [decoded for decoded in transforms if decoded != value], limit_hit


def _has_base64_decode_candidate(value: str) -> bool:
    if "=" not in value and value.islower():
        return False
    if len(value) > PUBLIC_DECODE_MAX_BASE64_TOKEN_CHARS and OVERSIZED_BASE64_TOKEN_RE.search(value):
        return True
    return bool(PADDED_BASE64_TOKEN_RE.search(value) or UNPADDED_BASE64_TOKEN_RE.search(value))


def public_text_requires_decoding(value: str) -> bool:
    return bool(
        (("\\u" in value or "\\U" in value) and JSON_UNICODE_ESCAPE_RE.search(value))
        or "&#" in value
        or ("%" in value and URL_ESCAPE_RE.search(value))
        or _has_base64_decode_candidate(value)
    )


def decode_public_text(value: object) -> PublicDecodeResult:
    """Return bounded decoding variants and explicit fail-closed limit state."""
    text = str(value or "")
    text = DATA_IMAGE_BASE64_RE.sub(r"\1<binary-image>", text)
    limit_hit = len(text) > PUBLIC_DECODE_MAX_INPUT_CHARS
    if limit_hit:
        text = text[:PUBLIC_DECODE_MAX_INPUT_CHARS]
    variants: list[str] = []
    for window in _text_windows(text):
        queue: list[tuple[str, int]] = [(window, 0)]
        seen: set[str] = set()
        while queue:
            current, depth = queue.pop(0)
            if current in seen:
                continue
            if len(seen) >= PUBLIC_DECODE_MAX_VARIANTS_PER_WINDOW:
                limit_hit = True
                break
            seen.add(current)
            variants.append(current)
            decoded_values, transform_limit_hit = _transforms(current)
            limit_hit = limit_hit or transform_limit_hit
            if depth >= PUBLIC_DECODE_MAX_ROUNDS:
                if any(decoded not in seen for decoded in decoded_values):
                    limit_hit = True
                continue
            for decoded in decoded_values:
                if decoded not in seen:
                    queue.append((decoded, depth + 1))
            if len(queue) + len(seen) > PUBLIC_DECODE_MAX_VARIANTS_PER_WINDOW:
                limit_hit = True
                queue = queue[: max(0, PUBLIC_DECODE_MAX_VARIANTS_PER_WINDOW - len(seen))]
    return PublicDecodeResult(tuple(variants), limit_hit)


def is_public_crop_record(
    catalog_slug: object,
    display_name: object = None,
    *,
    occupied: bool = True,
) -> bool:
    """Classify a crop-bearing row: an occupied one needs a catalog slug and a name, an empty position needs neither."""
    if not occupied:
        return True
    return _present(catalog_slug) and _present(display_name)
