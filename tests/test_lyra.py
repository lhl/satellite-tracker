"""Backend unit and integration tests for LYRA Orbital Guard."""

from __future__ import annotations

import math

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import main
from app.burn import apply_tangential_burn
from app.catalog import ecef_to_geodetic
from app.pc import (
    hard_body_radius_km,
    pc_risk_band,
    probability_of_collision,
    probability_of_collision_batch,
)
from app.screening import _cluster_hits, refine_conjunction, timeline_histogram
from app.tle import modify_tle_mean_motion, parse_tle_lines, tle_checksum, tle_epoch_jd, tle_to_satrec


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as test_client:
        yield test_client


@pytest.fixture(scope="module")
def room(client):
    return main.STATE.room


def test_tle_checksums_parsing_and_modification(room):
    line1 = room.catalog.line1s[room.catalog.fleet_indices[0]]
    line2 = room.catalog.line2s[room.catalog.fleet_indices[0]]

    assert tle_checksum(line1) == int(line1[68])
    assert tle_checksum(line2) == int(line2[68])
    records = parse_tle_lines([line1, line2])
    assert len(records) == 1
    assert records[0].line1 == line1 and records[0].line2 == line2

    sat = tle_to_satrec(line1, line2)
    assert sat.error == 0

    burn_jd = tle_epoch_jd(line1) + 0.25
    new_line1, new_line2 = modify_tle_mean_motion(
        line1,
        line2,
        delta_mean_motion_rev_day=0.002,
        burn_jd=burn_jd,
        epoch_jd=tle_epoch_jd(line1),
    )
    assert new_line1 == line1
    assert new_line2 != line2
    assert tle_checksum(new_line2) == int(new_line2[68])
    assert tle_to_satrec(new_line1, new_line2).error == 0


def test_catalog_ingestion_and_propagation(room):
    catalog = room.catalog
    assert len(catalog) == 28040
    assert len(catalog.fleet_indices) == 40
    assert catalog.summary["total_count"] == 28040
    assert catalog.summary["fleet_count"] == 40

    e, r, v = catalog.state_with_error(int(catalog.fleet_indices[0]), room.t0_jd)
    assert e == 0
    assert np.all(np.isfinite(r)) and np.all(np.isfinite(v))
    assert 6300.0 < np.linalg.norm(r) < 45000.0

    ecef, invalid = room.positions_at(0.0)
    assert invalid == 0
    assert ecef.shape == (len(catalog), 3)
    assert np.isfinite(ecef[::997]).all()

    lat, lon, alt = ecef_to_geodetic(np.array([6378.137, 0.0, 0.0]))
    assert lat == pytest.approx(0.0, abs=1e-6)
    assert lon == pytest.approx(0.0, abs=1e-6)
    assert alt == pytest.approx(0.0, abs=1e-3)

    info = room.position_info(0, 0.0)
    assert info["index"] == 0
    assert {"lat", "lon", "alt_km"} <= set(info["geodetic"])
    assert info["speed_km_s"] > 0


def test_probability_of_collision_and_batch_consistency():
    sigma2 = 0.01  # km^2 isotropic 2-D covariance
    cov = np.eye(3) * sigma2
    v_rel = np.array([0.0, 7.5, 0.0])
    hbr = 0.005  # km
    r_rel = np.zeros(3)
    pc = probability_of_collision(r_rel, v_rel, cov, hbr)
    expected = 1.0 - math.exp(-(hbr**2) / (2.0 * sigma2))
    assert pc == pytest.approx(expected, rel=1e-3)

    batch = probability_of_collision_batch(
        np.stack([r_rel, np.array([50.0, 0.0, 0.0])]),
        np.stack([v_rel, v_rel]),
        np.stack([cov, cov]),
        np.array([hbr, hbr]),
    )
    assert batch[0] == pytest.approx(pc, rel=1e-6)
    assert batch[1] < 1e-12

    assert probability_of_collision(r_rel, v_rel, cov, 0.0) == 0.0
    assert pc_risk_band(1e-3) == "critical"
    assert pc_risk_band(1e-4) == "high"
    assert pc_risk_band(1e-5) == "elevated"
    assert pc_risk_band(1e-6) == "moderate"
    assert pc_risk_band(1e-7) == "low"

    radius = hard_body_radius_km(1.0, 1.0, fleet1=True, fleet2=False)
    assert radius == pytest.approx((2.0 + 1.0) / 1000.0)


def test_screening_cluster_refine_and_histogram(room):
    # Synthetic hits: one close pair, one too-fast/static pair, and a cluster.
    i = np.array([0, 0, 0, 1], dtype=np.int32)
    j = np.array([1, 1, 1, 2], dtype=np.int32)
    t = np.array([100.0, 110.0, 500.0, 100.0])
    d = np.array([0.8, 0.2, 0.5, 0.9])
    v = np.array([5.0, 5.0, 5.0, 3.0])
    clusters = _cluster_hits((i, j, t, d, v), n_sats=4, cluster_gap_s=30.0)
    assert len(clusters) == 3
    # The 100/110 s pair is merged and keeps the closest approach (0.2 km).
    assert clusters[0][:2] == (0, 1)
    assert clusters[0][3] == pytest.approx(0.2)
    # The isolated hit at 500 s is a separate cluster, as is the other pair.
    assert clusters[1][:2] == (0, 1)
    assert clusters[1][2] == pytest.approx(500.0)
    assert clusters[2][:2] == (1, 2)

    ev = room.events[0]
    refined = refine_conjunction(
        room.catalog,
        int(ev["i"]),
        int(ev["j"]),
        room.t0_jd + float(ev["tca_s"]) / 86400.0,
        window_s=4.0,
    )
    assert refined is not None
    assert math.isfinite(refined["miss_km"])
    assert refined["miss_km"] >= 0.0
    assert refined["vrel_km_s"] > 0.0

    hist = timeline_histogram(room.events, days=7)
    assert hist["bin_seconds"] == pytest.approx(7200.0)
    assert hist["bins"] == 84
    assert len(hist["catalog"]) == 84
    assert len(hist["fleet"]) == 84
    assert sum(hist["catalog"]) + sum(hist["fleet"]) > 0


def test_burn_application_preview_and_cache_integrity(room):
    assert len(room.plans) == 41
    assert all(p.get("verified") for p in room.plans.values())
    assert room.verification["no_new_conjunctions"] is True
    assert room.verification["new_conjunctions"] == []
    assert room.verification["new_high_risk_conjunctions"] == []

    fleet_index = int(room.catalog.fleet_indices[0])
    line1 = room.catalog.line1s[fleet_index]
    line2 = room.catalog.line2s[fleet_index]
    burn_jd = room.t0_jd + 0.1
    mod = apply_tangential_burn(
        line1=line1,
        line2=line2,
        burn_jd=burn_jd,
        delta_v_t_km_s=-0.0002,
    )
    assert mod["satrec"].error == 0
    assert mod["delta_n_rev_day"] != 0.0
    assert tle_checksum(mod["line2"]) == int(mod["line2"][68])

    event = next(e for e in room.events if e.get("requires_maneuver"))
    plan = room.plans[event["id"]]
    preview = room.preview_burn(
        event["id"],
        plan["direction"],
        abs(float(plan["delta_v_m_s"])),
        plan.get("lead_time_s"),
    )
    assert preview["event_id"] == event["id"]
    assert preview["direction"] == plan["direction"]
    assert preview["mitigated"] is True
    assert preview["after"]["pc"] < 1e-6
    assert preview["after"]["miss_km"] > 0.5
    assert preview["tle_after"]["line1"].startswith("1 ")
    assert preview["tle_after"]["line2"].startswith("2 ")

    detail = room.get_event(event["id"])
    assert detail is not None
    assert detail["burn_plan"]["verified"] is True
    assert detail["geometry"]["object1_orbit_ecef_km"]
    assert detail["geometry"]["object2_orbit_ecef_km"]
    assert detail["geometry"]["b_plane_miss_km"]


def test_http_api_endpoints(client, room):
    health = client.get("/api/health")
    assert health.status_code == 200
    h = health.json()
    assert h["status"] == "ok"
    assert h["catalog_objects"] == 28040
    assert h["fleet_objects"] == 40
    assert h["plans_verified"] == 41
    assert h["plans_total"] == 41

    state = client.get("/api/state").json()
    assert state["type"] == "snapshot"
    assert len(state["events"]) > 0
    assert len(state["fleet_events"]) == 41
    assert state["catalog"]["summary"]["total_count"] == 28040

    events = client.get("/api/events", params={"requires_maneuver": "true", "limit": 5}).json()
    assert events["total"] == 41
    assert len(events["events"]) == 5
    assert all(e["requires_maneuver"] for e in events["events"])

    catalog_events = client.get(
        "/api/events",
        params={"requires_maneuver": "false", "limit": 5, "q": "STARLINK"},
    ).json()
    assert catalog_events["total"] > 0
    assert all("STARLINK" in (e["object1"]["name"] + e["object2"]["name"]).upper() for e in catalog_events["events"])

    event_id = events["events"][0]["id"]
    detail = client.get(f"/api/events/{event_id}")
    assert detail.status_code == 200
    assert detail.json()["id"] == event_id
    assert client.get("/api/events/does-not-exist").status_code == 404

    positions = client.get("/api/positions", params={"t_s": 0.0})
    assert positions.status_code == 200
    assert len(positions.content) == 8 + 3 * 4 * len(room.catalog)
    header = np.frombuffer(positions.content[:8], dtype="<f4")
    assert header[0] == pytest.approx(1.0)
    assert header[1] == pytest.approx(0.0)

    obj = client.get("/api/object/0", params={"t_s": 0.0})
    assert obj.status_code == 200
    assert obj.json()["index"] == 0
    assert "geodetic" in obj.json()

    index = client.get("/")
    assert index.status_code == 200
    assert "LYRA" in index.text


def test_websocket_stream_and_commands(client):
    room = main.STATE.room
    event = next(e for e in room.events if e.get("requires_maneuver"))
    with client.websocket_connect("/ws") as ws:
        snapshot = ws.receive_json()
        assert snapshot["type"] == "snapshot"
        assert snapshot["catalog"]["summary"]["total_count"] == 28040

        positions = ws.receive_bytes()
        assert len(positions) == 8 + 3 * 4 * len(room.catalog)
        header = np.frombuffer(positions[:8], dtype="<f4")
        assert header[0] == pytest.approx(1.0)

        time_msg = ws.receive_json()
        assert time_msg["type"] == "time"
        assert time_msg["live"] is True

        ws.send_json({"type": "set_live", "enabled": False})
        paused = ws.receive_json()
        assert paused["type"] == "time" and paused["live"] is False

        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"

        ws.send_json({"type": "get_event", "event_id": event["id"]})
        detail_msg = ws.receive_json()
        assert detail_msg["type"] == "event_detail"
        assert detail_msg["event"]["id"] == event["id"]
        assert detail_msg["event"]["geometry"]["tca_ecef_km"]

        ws.send_json({"type": "set_time", "t_s": 120.0})
        scrub_positions = ws.receive_bytes()
        assert len(scrub_positions) == 8 + 3 * 4 * len(room.catalog)
        scrub_header = np.frombuffer(scrub_positions[:8], dtype="<f4")
        assert scrub_header[1] == pytest.approx(120.0, abs=0.01)
        scrub_time = ws.receive_json()
        assert scrub_time["type"] == "time"
        assert scrub_time["t_s"] == pytest.approx(120.0, abs=0.01)
        assert scrub_time["live"] is False
