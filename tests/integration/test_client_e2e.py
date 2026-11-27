"""``fao_geoid.Client`` against a real server: offline mint == online registration.

Uses the ``live_server`` uvicorn fixture (its own thread and loop, anonymous
settings), so these tests must not touch ``geoid.db`` from the test thread.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from fao_geoid import APIError, Client, InvalidGeometryError, mint

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
_VECTORS = json.loads((ROOT / "scripts/data/dedup_golden_vectors_v2.json").read_text())["vectors"]
_HASH_VECTORS = [v["geojson"] for v in _VECTORS if v["expect"] == "hash"]
_CROSSED = {"type": "Polygon", "coordinates": [[[0, 0], [4, 0], [0, 3], [3, 3], [0, 0]]]}
_BAD = {"type": "Point", "coordinates": [0, 95]}


def _point(x: float) -> dict:
    return {"type": "Point", "coordinates": [x, 33.25]}


@pytest.fixture
def client(live_server):
    with httpx.Client(trust_env=False) as http:
        yield Client(live_server, http_client=http, chunk_size=3)


def test_every_golden_vector_registers_to_its_offline_geoid(client):
    report = client.register_many(_HASH_VECTORS)

    assert report["rejected"] == []
    assert [row["index"] for row in report["accepted"]] == list(range(len(_HASH_VECTORS)))
    assert [row["geoid"] for row in report["accepted"]] == [str(mint(g)) for g in _HASH_VECTORS]
    assert client.register(_HASH_VECTORS[0])["geoid"] == str(mint(_HASH_VECTORS[0]))


def test_register_many_keeps_indices_across_chunks_with_a_local_reject(client):
    values = [_point(1), _point(2), _BAD, _point(4), _point(5), _point(6), _point(7)]

    report = client.register_many(values)

    assert report["summary"] == {"received": 7, "accepted": 6, "rejected": 1}
    assert [r["index"] for r in report["accepted"]] == [0, 1, 3, 4, 5, 6]
    assert [r["geoid"] for r in report["accepted"]] == [
        str(mint(values[i])) for i in (0, 1, 3, 4, 5, 6)
    ]
    assert report["rejected"][0]["index"] == 2
    resolved = client.resolve_many([r["geoid"] for r in report["accepted"]])
    assert resolved["not_found"] == []


def test_topology_is_checked_by_the_server_and_by_check_valid_only(client):
    assert mint(_CROSSED)
    with pytest.raises(InvalidGeometryError):
        mint(_CROSSED, check_valid=True)
    with pytest.raises(APIError) as info:
        client.register(_CROSSED)
    assert info.value.status == 422


def test_resolve_returns_what_was_registered(client):
    geoid = client.register(_point(8), external_id="e2e-8")["geoid"]

    assert client.resolve(geoid)["geometry"] == _point(8)
    assert client.resolve(geoid, format="wkt").startswith("POINT")


def test_second_chunk_failure_carries_offset_and_a_committed_partial(client, monkeypatch):
    from geoid.services import registry_service

    real = registry_service.create_places_bulk
    calls = []

    async def fail_second_call(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("injected bulk failure")
        return await real(*args, **kwargs)

    monkeypatch.setattr(registry_service, "create_places_bulk", fail_second_call)
    values = [_point(x) for x in (11, 12, 13, 14, 15)]

    with pytest.raises(APIError) as info:
        client.register_many(values)
    monkeypatch.undo()

    assert info.value.status == 500
    assert info.value.offset == 3
    committed = [row["geoid"] for row in info.value.partial["accepted"]]
    assert committed == [str(mint(v)) for v in values[:3]]
    assert client.resolve_many(committed)["not_found"] == []


_HTTP_ONLY_SCRIPT = """
import importlib.util, json, sys
assert importlib.util.find_spec("shapely") is None, "shapely must not be installed"
import httpx, fao_geoid
sent = []
http = httpx.Client(trust_env=False, event_hooks={"request": [lambda r: sent.append(r.read())]})
client = fao_geoid.Client(sys.argv[1], http_client=http)
single = client.register("POLYGON((20 20,21 20,21 21,20 21,20 20))", external_id="w1")
bulk = client.register_many(["POINT (22 22)", "POINT (23 23)"])
print(json.dumps({"single": single, "bulk": bulk, "sent": [json.loads(b) for b in sent]}))
"""


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build the wheel")
def test_wkt_registration_works_from_an_http_only_install(live_server, tmp_path):
    subprocess.run(
        ["uv", "build", "--package", "fao-geoid", "--wheel", "--out-dir", str(tmp_path / "dist")],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    wheel = next((tmp_path / "dist").glob("fao_geoid-*.whl"))
    venv = tmp_path / "venv"
    subprocess.run(["uv", "venv", "-q", "--python", sys.executable, str(venv)], check=True)
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    subprocess.run(
        ["uv", "pip", "install", "-q", "--python", str(python), f"fao-geoid[http] @ {wheel}"],
        check=True,
    )

    out = subprocess.run(
        [str(python), "-I", "-c", _HTTP_ONLY_SCRIPT, live_server],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    result = json.loads(out)

    assert result["sent"] == [
        {"type": "Feature", "geometry": "POLYGON((20 20,21 20,21 21,20 21,20 20))", "id": "w1"},
        {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "geometry": "POINT (22 22)"},
                {"type": "Feature", "geometry": "POINT (23 23)"},
            ],
        },
    ]
    assert result["single"]["geoid"] == str(mint("POLYGON((20 20,21 20,21 21,20 21,20 20))"))
    assert [r["geoid"] for r in result["bulk"]["accepted"]] == [
        str(mint("POINT (22 22)")),
        str(mint("POINT (23 23)")),
    ]
