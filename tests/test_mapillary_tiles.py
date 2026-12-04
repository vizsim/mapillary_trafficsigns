"""Tests fuer mapillary_tiles - ohne Netz, ohne echten Parser.

Jeder Test hier beschreibt einen Fall, der real vorgekommen ist oder direkt
aus dem Vorfall vom 26.08.2026 folgt (Antworten ohne MVT-Inhalt wurden still
verworfen, der Export lief trotzdem).
"""

import logging
import threading
import time

import mercantile
import pytest

import mapillary_tiles as mt

TILE = mercantile.Tile(x=8472, y=5422, z=14)
COVERAGE, LAYER = mt.COVERAGE_TRAFFIC_SIGNS
MVT_HEADERS = {"Content-Type": "application/x-protobuf", "Content-Encoding": "gzip"}
GARBAGE = b"\x1a\xff\xff\xff\xff"  # beginnt wie ein MVT, ist aber keins
GOOD = b"\x1a\x00"


class FakeResponse:
    def __init__(self, status=200, content=b"", headers=None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}


class FakeSession:
    """Liefert die Antworten der Reihe nach; die letzte wiederholt sich."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls = 0

    def get(self, url, timeout=None):
        self.calls += 1
        response = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(mt.time, "sleep", lambda seconds: None)


@pytest.fixture
def session(monkeypatch):
    def install(*responses):
        fake = FakeSession(*responses)
        monkeypatch.setattr(mt, "get_session", lambda: fake)
        return fake

    return install


@pytest.fixture
def parser(monkeypatch):
    """Ersetzt vt_bytes_to_geojson: GARBAGE wirft, alles andere liefert Features."""

    def install(features):
        def parse(raw, x, y, z, layer=None):
            if raw == GARBAGE:
                raise ValueError("Error parsing message with type 'vector_tile.tile'")
            return {"features": features}

        monkeypatch.setattr(mt, "vt_bytes_to_geojson", parse)

    return install


# --- Body-Validierung vor dem Parser ---------------------------------------


def test_leerer_body_ist_leeres_tile_kein_fehler(session):
    session(FakeResponse(200, b"", MVT_HEADERS))
    features, error = mt.load_tile(TILE, "t", COVERAGE, LAYER)
    assert features == [] and error is None


def test_html_body_wird_erkannt_und_nie_geparst(session, monkeypatch):
    session(FakeResponse(200, b"<html><body>Access denied</body></html>", {"Content-Type": "text/html"}))
    monkeypatch.setattr(mt, "vt_bytes_to_geojson", lambda *a, **k: pytest.fail("Parser darf HTML nie sehen"))
    _, error = mt.load_tile(TILE, "t", COVERAGE, LAYER, attempts=1)
    assert error.kind == "kein MVT (Content-Type text/html)"
    assert "Access denied" in error.detail


def test_json_fehler_hinter_protobuf_header(session):
    # Header behauptet MVT, Body ist eine JSON-Fehlermeldung
    session(FakeResponse(200, b'{"message":"Application request limit reached"}', MVT_HEADERS))
    _, error = mt.load_tile(TILE, "t", COVERAGE, LAYER, attempts=1)
    assert error.kind == "kein MVT (JSON-Fehlerantwort)"
    assert "request limit" in error.detail


def test_http_fehler_traegt_status_im_kind(session):
    session(FakeResponse(429, b"", {"Content-Type": "text/plain"}))
    _, error = mt.load_tile(TILE, "t", COVERAGE, LAYER, attempts=1)
    assert error.kind == "HTTP 429"
    assert error.detail  # nie leer - das war der alte Zustand


def test_abgeschnittene_antwort(session):
    session(FakeResponse(200, b"\x1a" * 10, {"Content-Type": "application/x-protobuf", "Content-Length": "100"}))
    _, error = mt.load_tile(TILE, "t", COVERAGE, LAYER, attempts=1)
    assert error.kind == "abgeschnittene Antwort"
    assert "10 von 100" in error.detail


# --- Wiederholung -----------------------------------------------------------


def test_parsefehler_wird_wiederholt_dann_erfolg(session, parser):
    fake = session(FakeResponse(200, GARBAGE, MVT_HEADERS), FakeResponse(200, GOOD, MVT_HEADERS))
    parser([{"type": "Feature"}])
    features, error = mt.load_tile(TILE, "t", COVERAGE, LAYER)
    assert error is None and len(features) == 1
    assert fake.calls == 2


def test_nach_allen_versuchen_fehler_mit_diagnose(session, parser):
    fake = session(FakeResponse(200, GARBAGE, MVT_HEADERS))
    parser([])
    features, error = mt.load_tile(TILE, "t", COVERAGE, LAYER, attempts=4)
    assert features is None
    assert error.kind == "MVT-Parsefehler"
    assert "vector_tile.tile" in error.detail and "erste Bytes" in error.detail
    assert fake.calls == 4


def test_netzwerkfehler_wird_klassifiziert(session):
    session(mt.requests.ConnectionError("Connection reset by peer"))
    _, error = mt.load_tile(TILE, "t", COVERAGE, LAYER, attempts=2)
    assert error.kind == "ConnectionError"


# --- Token in Meldungen -----------------------------------------------------

# Aufgebaut wie ein echter Token, URL-kodiert wie in den Meldungen von requests.
GEHEIM = "0123456789abcdef0123456789abcdef"
TOKEN_IN_URL = f"MLY%7C1234567890%7C{GEHEIM}"


def _meldung_mit_url():
    """So meldet requests einen gescheiterten Abruf. Der Token steht um Zeichen
    160-215 - eine Kuerzung auf 200 Zeichen schnitte mitten hinein."""
    return (
        "HTTPSConnectionPool(host='tiles.mapillary.com', port=443): Max retries exceeded with url: "
        f"/maps/vtp/mly_map_feature_traffic_sign/2/14/8472/5422?access_token={TOKEN_IN_URL} "
        "(Caused by SSLError(SSLEOFError(8, 'EOF occurred in violation of protocol')))"
    )


def test_token_steht_nicht_in_der_fehlermeldung(session):
    """Ueber solche Meldungen in committeten Notebook-Ausgaben stand der Token
    bis April 2026 in der oeffentlichen History."""
    session(mt.requests.ConnectionError(_meldung_mit_url()))
    _, error = mt.load_tile(TILE, "t", COVERAGE, LAYER, attempts=1)

    assert error.kind == "ConnectionError"
    assert "access_token=***" in error.detail
    assert GEHEIM[:8] not in str(error)


def test_token_im_fehlerbody_wird_geschwaerzt(session):
    body = f"<html>403 Forbidden: /maps/vtp/x/2/14/1/1?access_token={TOKEN_IN_URL}</html>".encode()
    session(FakeResponse(403, body, {"Content-Type": "text/html"}))
    _, error = mt.load_tile(TILE, "t", COVERAGE, LAYER, attempts=1)

    assert error.kind == "HTTP 403"
    assert GEHEIM[:8] not in error.detail


def test_unerwartete_ausnahme_ohne_token(monkeypatch):
    def kaputt(tile, *args, **kwargs):
        raise RuntimeError(_meldung_mit_url())

    monkeypatch.setattr(mt, "load_tile", kaputt)
    batch = mt.fetch_tiles([TILE], "t", COVERAGE, LAYER, max_workers=1, emit=lambda *a: None)

    assert GEHEIM[:8] not in next(iter(batch.samples.values()))
    assert GEHEIM[:8] not in str(batch.failed[0][1])


def test_urllib3_wiederholung_protokolliert_ohne_token(caplog):
    """urllib3 meldet jede Wiederholung mit der vollen URL; im Notebook landet
    das ueber stderr in der Ausgabe."""
    with caplog.at_level(logging.WARNING):
        logging.getLogger("urllib3.connectionpool").warning(
            "Retrying (%r) after connection broken by '%r': %s",
            "Retry(total=4)",
            "SSLError()",
            f"/maps/vtp/x/2/14/1/1?access_token={TOKEN_IN_URL}",
        )

    assert "access_token=***" in caplog.text
    assert GEHEIM[:8] not in caplog.text


# --- Features -> GeoDataFrame ----------------------------------------------


def test_ids_bleiben_ueber_2_hoch_53_exakt_und_datum_wird_string():
    big = 2**53 + 1  # rundet als float64 auf 2**53
    features = [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [9.0, 48.0]},
         "properties": {"id": big, "first_seen_at": 1_700_000_000_000, "last_seen_at": 1_700_086_400_000}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [9.1, 48.1]},
         "properties": {"id": 7, "first_seen_at": None, "last_seen_at": 1_700_000_000_000}},
    ]
    gdf = mt.tile_features_to_gdf(features, TILE)
    assert str(gdf["id"].dtype) == "Int64"
    assert int(gdf["id"].iloc[0]) == big
    assert gdf["first_seen_at"].iloc[0] == "2023-11-14"
    assert gdf["last_seen_at"].iloc[0] == "2023-11-15"
    assert gdf["first_seen_at"].isna().iloc[1]  # None darf den Batch nicht abbrechen
    assert (gdf["tile_x"] == TILE.x).all() and (gdf["tile_y"] == TILE.y).all()


# --- Batch ------------------------------------------------------------------


def _tiles(n):
    return [mercantile.Tile(x=8000 + i, y=5000, z=14) for i in range(n)]


def test_fetch_tiles_klassifiziert_daten_leer_fehler(monkeypatch):
    tiles = _tiles(3)
    outcomes = {
        tiles[0]: ([{"type": "Feature", "geometry": {"type": "Point", "coordinates": [1, 2]}, "properties": {"id": 1}}], None),
        tiles[1]: ([], None),
        tiles[2]: (None, mt.TileError("MVT-Parsefehler", "Muell")),
    }
    monkeypatch.setattr(mt, "load_tile", lambda tile, *a, **k: outcomes[tile])

    batch = mt.fetch_tiles(tiles, "t", COVERAGE, LAYER, max_workers=2)

    assert batch.total == 3 and len(batch.gdfs) == 1 and batch.empty == 1
    assert [t for t, _ in batch.failed] == [tiles[2]]
    assert batch.errors == {"MVT-Parsefehler": 1}
    assert batch.samples["MVT-Parsefehler"] == "Muell"
    assert batch.fail_ratio == pytest.approx(1 / 3)


def test_nachlauf_holt_gescheiterte_tiles_nach(monkeypatch):
    tiles = _tiles(4)
    rounds = []

    def fake_fetch(subset, token, coverage, layer, max_workers=3, desc="", **kwargs):
        rounds.append(list(subset))
        batch = mt.TileBatch(total=len(subset))
        if len(rounds) == 1:
            batch.gdfs.append("gdf-a")
            batch.empty = 1
            batch.failed = [(subset[2], mt.TileError("HTTP 503", "")), (subset[3], mt.TileError("HTTP 503", ""))]
            batch.errors = {"HTTP 503": 2}
        else:
            batch.gdfs.extend(["gdf-c", "gdf-d"])
        return batch

    monkeypatch.setattr(mt, "fetch_tiles", fake_fetch)
    log = []

    batch = mt.fetch_tiles_with_retry(tiles, "t", COVERAGE, LAYER, retry_rounds=1, retry_pause=0, emit=log.append)

    assert rounds[1] == tiles[2:]  # nur die gescheiterten werden erneut geholt
    assert batch.failed == [] and batch.recovered == 2 and batch.rounds == 2
    assert sorted(batch.gdfs) == ["gdf-a", "gdf-c", "gdf-d"]
    assert batch.errors == {"HTTP 503": 2}  # Diagnose des ersten Durchlaufs bleibt
    assert any("Nachlauf 1/1" in line for line in log)


def _feature(i):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [9.0, 48.0]}, "properties": {"id": i}}


def test_with_a_sink_the_tiles_go_there_in_tile_order(monkeypatch):
    # mapillary_pipeline.ParquetStream: a state is never in memory at once.
    tiles = _tiles(4)
    monkeypatch.setattr(mt, "load_tile", lambda tile, *a, **k: ([], None) if tile == tiles[2] else ([_feature(tile.x)], None))
    got = []

    batch = mt.fetch_tiles(tiles, "t", COVERAGE, LAYER, max_workers=3, sink=got.append)

    assert [int(gdf["tile_x"].iloc[0]) for gdf in got] == [tiles[0].x, tiles[1].x, tiles[3].x]
    assert batch.gdfs == [] and batch.streamed == 3 and batch.empty == 1


def test_the_retry_round_feeds_the_same_sink(monkeypatch):
    tiles = _tiles(3)
    seen = []

    def load(tile, *a, **k):
        seen.append(tile)
        # the last tile fails the first time only
        if tile == tiles[2] and seen.count(tile) == 1:
            return None, mt.TileError("HTTP 503", "")
        return [_feature(tile.x)], None

    monkeypatch.setattr(mt, "load_tile", load)
    got = []

    batch = mt.fetch_tiles_with_retry(tiles, "t", COVERAGE, LAYER, max_workers=1, retry_pause=0,
                                      emit=lambda *a: None, sink=got.append)

    assert [int(gdf["tile_x"].iloc[0]) for gdf in got] == [t.x for t in tiles]
    assert batch.streamed == 3 and batch.failed == [] and batch.recovered == 1


def test_a_failing_sink_stops_the_state_without_fetching_the_rest(monkeypatch):
    tiles = _tiles(40)
    fetched = []
    never = threading.Event()

    def load(tile, *a, **k):
        # Not timing-based (time.sleep is off here): past the first tile the one
        # worker blocks for half a second, as a slow real tile would. Meanwhile the
        # main thread records the first tile, the sink fails and the queued tiles
        # are cancelled before the worker could start any of them.
        if tile != tiles[0]:
            never.wait(timeout=0.5)
        fetched.append(tile)
        return [_feature(tile.x)], None

    def sink(gdf):
        raise ValueError("column not in the first chunk")

    monkeypatch.setattr(mt, "load_tile", load)
    with pytest.raises(ValueError):
        mt.fetch_tiles(tiles, "t", COVERAGE, LAYER, max_workers=1, sink=sink)
    # The first tile and the one in progress; leaving the pool would otherwise
    # have fetched all 40.
    assert len(fetched) <= 2


def test_nachlauf_ueberspringt_wenn_nichts_offen(monkeypatch):
    calls = []
    monkeypatch.setattr(mt, "fetch_tiles", lambda *a, **k: calls.append(1) or mt.TileBatch(total=1))
    mt.fetch_tiles_with_retry(_tiles(1), "t", COVERAGE, LAYER, retry_rounds=2, retry_pause=0)
    assert len(calls) == 1


def test_report_ist_ein_bericht_kein_zeilenstrom():
    batch = mt.TileBatch(total=100, gdfs=["x"] * 90, empty=5, recovered=3)
    batch.failed = [(TILE, mt.TileError("HTTP 500", ""))] * 5
    batch.errors = {"HTTP 500": 8}
    batch.samples = {"HTTP 500": "<html>Bad Gateway"}
    lines = []
    batch.report(lines.append)
    assert lines[0] == "   100 Tiles | 90 mit Daten | 5 leer | 5 fehlgeschlagen (5.0%) | 3 im Nachlauf erholt"
    assert len(lines) == 3 and "Bad Gateway" in lines[2]


# --- Abbruch bei Fehlerserie ------------------------------------------------


def _slow_block(tile, *a, **k):
    # kurze echte Wartezeit, damit der Hauptthread die Fehlerserie sieht, bevor
    # der Pool alle Tiles durch hat (time.sleep ist in den Tests abgeschaltet)
    t = time.perf_counter()
    while time.perf_counter() - t < 0.003:
        pass
    return None, mt.TileError("kein MVT (Content-Type text/html)", "<!DOCTYPE html> ...")


def test_abbruch_nach_fehlern_in_folge_statt_stundenlangem_kriechen(monkeypatch):
    # Trifft ein Fehlerzustand jede Tile, wuerden 4 Versuche mit Backoff pro Tile
    # den Lauf um Groessenordnungen verlaengern. Jetzt: nach 10 Fehlern in Folge Schluss.
    tiles = _tiles(200)
    attempted = []
    # Deterministic instead of timing-based: after 20 tiles the workers wait
    # until the abort message has been emitted. A busy-wait per tile used to
    # decide this, and on a loaded CI runner the workers sometimes got through
    # all 200 tiles before the main thread could abort (failed 9 of 60 runs
    # locally under full CPU load).
    gate = threading.Event()

    def blocking(tile, *a, **k):
        attempted.append(tile)
        if len(attempted) > 20:
            gate.wait(10)
        return None, mt.TileError("kein MVT (Content-Type text/html)", "<!DOCTYPE html> ...")

    monkeypatch.setattr(mt, "load_tile", blocking)
    log = []

    def emit(line):
        log.append(line)
        if "🛑" in line:
            gate.set()

    batch = mt.fetch_tiles(tiles, "t", COVERAGE, LAYER, max_workers=2, emit=emit, abort_after=10)

    assert "10 Fehler in Folge (kein MVT (Content-Type text/html))" in batch.aborted
    assert len(attempted) < 200  # der Rest wurde gar nicht erst angefragt
    assert len(batch.failed) == 200 and batch.fail_ratio == 1.0  # aber alles als fehlend verbucht
    assert len(batch.gdfs) + batch.empty + len(batch.failed) == batch.total
    assert any("🛑" in line and "nicht mehr versucht" in line for line in log)
    assert batch.samples["kein MVT (Content-Type text/html)"].startswith("<!DOCTYPE html>")


def test_erfolg_setzt_die_fehlerserie_zurueck(monkeypatch):
    tiles = _tiles(40)
    ok = ([{"type": "Feature", "geometry": {"type": "Point", "coordinates": [1, 2]}, "properties": {"id": 1}}], None)
    bad = (None, mt.TileError("HTTP 503", ""))
    monkeypatch.setattr(mt, "load_tile", lambda tile, *a, **k: bad if tile.x % 2 else ok)

    batch = mt.fetch_tiles(tiles, "t", COVERAGE, LAYER, max_workers=1, abort_after=3)

    assert batch.aborted == ""
    assert len(batch.gdfs) == 20 and len(batch.failed) == 20


def test_nachlauf_bricht_ab_wenn_fehlerserie_bleibt(monkeypatch):
    tiles = _tiles(50)
    monkeypatch.setattr(mt, "load_tile", _slow_block)
    log = []

    batch = mt.fetch_tiles_with_retry(
        tiles, "t", COVERAGE, LAYER, max_workers=2, retry_rounds=3, retry_pause=0, emit=log.append
    )

    assert batch.aborted.startswith("auch im Nachlauf 1:")
    assert batch.rounds == 2  # nach dem ersten erfolglosen Nachlauf ist Schluss, nicht erst nach drei
    assert batch.recovered == 0 and len(batch.failed) == 50


# --- VPN neu verbinden ------------------------------------------------------


def test_reconnect_vpn_ohne_konfiguration_ist_noop(monkeypatch):
    monkeypatch.delenv("GLUETUN_CONTROL_URL", raising=False)
    monkeypatch.delenv("GLUETUN_API_KEY", raising=False)
    monkeypatch.setattr(mt.requests, "put", lambda *a, **k: pytest.fail("darf ohne Konfiguration nichts senden"))
    assert mt.reconnect_vpn(emit=lambda m: None) is False


def test_reconnect_vpn_wartet_auf_anderen_exit(monkeypatch):
    monkeypatch.setenv("GLUETUN_CONTROL_URL", "http://gluetun:8000")
    monkeypatch.setenv("GLUETUN_API_KEY", "geheim")
    calls = []
    state = {"ip": "1.1.1.1"}

    class Resp:
        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

    def fake_put(url, json=None, headers=None, timeout=None):
        calls.append((url, json["status"], headers["X-API-Key"]))
        if json["status"] == "running":
            state["ip"] = "2.2.2.2"  # neuer Exit nach dem Neustart
        return Resp({})

    def fake_get(url, headers=None, timeout=None):
        assert headers["X-API-Key"] == "geheim"
        return Resp({"public_ip": state["ip"]})

    monkeypatch.setattr(mt.requests, "put", fake_put)
    monkeypatch.setattr(mt.requests, "get", fake_get)
    log = []

    assert mt.reconnect_vpn(emit=log.append, timeout=30) is True
    assert [c[1] for c in calls] == ["stopped", "running"]
    assert all(c[0].endswith("/v1/vpn/status") and c[2] == "geheim" for c in calls)
    assert any("1.1.1.1 -> 2.2.2.2" in line for line in log)


def test_nachlauf_verbindet_neu_wenn_antworten_ungueltig_waren(monkeypatch):
    tiles = _tiles(20)
    rounds = []
    reconnects = []

    def fake_fetch(subset, token, coverage, layer, max_workers=3, desc="", **kwargs):
        rounds.append(len(subset))
        batch = mt.TileBatch(total=len(subset))
        if len(rounds) == 1:
            batch.aborted = "30 Fehler in Folge (kein MVT (Content-Type text/html)) - 0 Tiles nicht mehr versucht"
            batch.failed = [(t, mt.TileError("kein MVT (Content-Type text/html)", "")) for t in subset]
        else:
            batch.gdfs = ["gdf"] * len(subset)
        return batch

    monkeypatch.setattr(mt, "fetch_tiles", fake_fetch)
    monkeypatch.setattr(mt, "reconnect_vpn", lambda emit=print, timeout=180: reconnects.append(1) or True)

    batch = mt.fetch_tiles_with_retry(tiles, "t", COVERAGE, LAYER, retry_rounds=1, retry_pause=0)

    assert reconnects == [1]  # genau einmal, vor dem Nachlauf
    assert batch.failed == [] and batch.recovered == 20


def test_nachlauf_verbindet_nicht_neu_bei_einzelfehlern(monkeypatch):
    tiles = _tiles(5)
    reconnects = []

    def fake_fetch(subset, token, coverage, layer, max_workers=3, desc="", **kwargs):
        batch = mt.TileBatch(total=len(subset))
        batch.failed = [(subset[0], mt.TileError("HTTP 404", ""))] if len(subset) == 5 else []
        batch.gdfs = ["gdf"] * (len(subset) - len(batch.failed))
        return batch

    monkeypatch.setattr(mt, "fetch_tiles", fake_fetch)
    monkeypatch.setattr(mt, "reconnect_vpn", lambda emit=print, timeout=180: reconnects.append(1))

    mt.fetch_tiles_with_retry(tiles, "t", COVERAGE, LAYER, retry_rounds=1, retry_pause=0)

    assert reconnects == []  # ein einzelnes 404 ist kein Grund, den Tunnel umzuwerfen
