"""``Accept`` headers and the format each one selects, for the unit and the HTTP tests."""

from __future__ import annotations

from itertools import product

_JSON = "application/json"
_GEOJSON = "application/geo+json"
_WEIGHTS = (None, "1", "1.000", "0.9", "0.5", "0.001", "0", "0.0")

_GEOJSON_CASES = [
    # No text/plain at all.
    "",
    "*/*",
    "text/*",
    _JSON,
    _GEOJSON,
    f"{_JSON};q=0",
    "application/weird",
    "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    # JSON ahead of text/plain.
    f"{_JSON}, text/plain, */*",
    f"{_GEOJSON}, text/plain, */*",
    f"text/plain;q=0.9, {_JSON};q=0.1, {_GEOJSON}",
    f"{_JSON};q=0.1, {_GEOJSON};q=0.9, text/plain;q=0.5",
    f"{_JSON};q=0.5, text/plain;q=0.2, {_JSON};q=0.1",
    f"text/plain;q=0.2, {_JSON};q=0.5, text/plain;q=0.4",
    f"text/html, {_JSON};q=0.5, text/plain;q=0.4, */*;q=0.9",
    # Case, spacing, empty elements and parameters.
    "APPLICATION/JSON, TEXT/PLAIN",
    "Text/Plain;Q=0.5,Application/Geo+Json;Q=0.6",
    f"{_JSON},text/plain",
    f"  text/plain ;\tq=0.5 ,\t{_JSON} ; q=0.6  ",
    f",, {_JSON},, text/plain,",
    f"{_JSON};;charset=utf-8;, text/plain",
    f"{_JSON};version=1;q=0.8, text/plain;charset=utf-8;q=0.7",
    f"text/plain;q=0.5;ext=1, {_JSON};q=0.6;ext=1",
    f'{_JSON};profile="a,b;q=0", text/plain',
    f'{_JSON};profile="a\\",text/plain;q=0.1,\\"b", text/plain',
    f"{_JSON};quality=low, text/plain",
    f"{_JSON};q=1., text/plain",
    # text/plain refused.
    "text/plain;q=0",
    "text/plain;q=0.000, */*",
    "text/plain;charset=utf-8;q=0., text/html",
    f"text/plain;q=0, {_JSON};q=0",
]

_WKT_CASES = [
    # text/plain without JSON.
    "text/plain",
    "text/plain; charset=utf-8",
    "text/plain, */*",
    "*/*, text/plain",
    "text/plain;q=0.1, */*",
    "application/*, text/plain;q=0.1",
    "text/html, application/problem+json, application/ld+json, text/plain;q=0.1",
    "text/plain;q=0, text/plain;q=0.5",
    # text/plain ahead of JSON.
    f"text/plain, {_JSON}, */*",
    f"text/plain;q=0.5, {_JSON};q=0.5, {_GEOJSON};q=0.500",
    f"{_JSON};q=0.4, {_GEOJSON};q=0.3, text/plain;q=0.5",
    f"text/plain;q=0.1, {_JSON};q=0",
    f"text/plain;q=0.1, {_JSON};q=0.5, text/plain;q=0.9",
    f"TEXT/PLAIN , {_JSON}",
    # A JSON name inside a quoted parameter is not a media type.
    f'text/plain;q=0.5;note="x, {_JSON}, y"',
    f'text/plain;q=0.5;note="x, {_JSON}, y',
    # text/plain only as part of another name.
    f"{_JSON}, text/plaintext",
    f"{_JSON}, text/plain q=0.5",
    # A malformed entry settles nothing.
    f"{_JSON};charset=utf-8 q=bad, text/plain",
    f"{_JSON};charset=utf-8 q=0.1, text/plain",
    f"{_JSON}, text/plain, image/png;a=b q=0.5",
    f'{_JSON};profile="a"q=0.1, text/plain',
    f"{_JSON};profile=a:b, text/plain",
    f"{_JSON};=1, text/plain",
    f"{_JSON}, text/plain, ;q=0.5",
    f"{_JSON}, text/plain, ;",
    f'{_JSON}, text/plain;note="unfinished',
    f'{_JSON}, text/plain;note="unfinished\\"',
    f'{_JSON}, text/plain;note="unfinished\\',
    f"{_JSON}, text/plain, image",
    f"{_JSON}, text/plain, image/",
    f"{_JSON}, text/plain, *",
    f"{_JSON}, text/plain, image/png q=bad",
    f"{_JSON}, text/plain, image/png\tq=0.5",
    f"{_JSON} q=1, {_GEOJSON}, text/plain",
    f"{_JSON}, q=0.5, text/plain",
    # A malformed weight, on any entry, settles nothing.
    *(
        header.format(weight)
        for weight in (
            "q",
            "q 0.1",
            "q:0.1",
            "q0.1",
            "q=",
            "q=high",
            "q=nan",
            "q=inf",
            "q=1e-1",
            "q=-0",
            "q=-1",
            "q=+1",
            "q=.5",
            "q=1.1",
            "q=2",
            "q=00",
            "q=0,5",
            "q=0.1234",
            "q=1_0",
            'q="0"',
            "q=0 0",
            "q==0",
            "q =0",
            "q= 0",
            "q=0;q=0",
            "q=\xb2",
            "q=\xa00",
        )
        for header in (
            f"{_JSON};{{}}, text/plain",
            f"{_JSON}, text/plain;{{}}",
            f"{_JSON}, text/plain, image/png;{{}}",
        )
    ),
]


def _ranked_pairs() -> list[tuple[str, str]]:
    """Every weight pair, in both orders, for both JSON types."""
    cases = []
    for media_type, json_q, text_q, is_json_first in product(
        (_JSON, _GEOJSON), _WEIGHTS, _WEIGHTS, (True, False)
    ):
        entries = [
            name if weight is None else f"{name};q={weight}"
            for name, weight in ((media_type, json_q), ("text/plain", text_q))
        ]
        json_weight, text_weight = float(json_q or 1), float(text_q or 1)
        is_geojson = (
            text_weight == 0
            or json_weight > text_weight
            or (json_weight == text_weight and is_json_first)
        )
        header = ", ".join(entries if is_json_first else reversed(entries))
        cases.append((header, "geojson" if is_geojson else "wkt"))
    return cases


ACCEPT_CASES: list[tuple[str, str]] = [
    *((header, "geojson") for header in _GEOJSON_CASES),
    *((header, "wkt") for header in _WKT_CASES),
    *_ranked_pairs(),
]
