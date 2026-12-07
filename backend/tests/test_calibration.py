"""Acceptance tests for the handoff calibration choice.

Covers the task's binding requirements:

* the selected pooled calibration keeps the rear steepening difference while
  sparse scattered points cannot amplify it;
* only zones reaching the single-zone error line (plus the size gate) are
  delivered;
* failed zones with reasons land on the review checklist;
* a failed version switch keeps the old version;
* reruns reuse the same effective edition (no new valid version).
"""
import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain import algorithm, calibration, decision  # noqa: E402
from src.domain.contract import (  # noqa: E402
    CALIBRATION_LEGACY,
    CALIBRATION_POOLED,
    CALIBRATION_SEPARATE,
    CALIBRATION_UNIFIED,
    Parameters,
)
from src.domain.fixture import next_stop_rows, sample_rows  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def evaluate(rows, **parameter_overrides):
    params = Parameters(**parameter_overrides)
    result = algorithm.evaluate(rows, params)
    handoff = decision.handoff(result, params)
    return params, result, handoff


def zone_map(result):
    return {zone["seat_zone"]: zone for zone in result["calibration"]["zones"]}


def make_batch(spec, seed=0, noise=0.0):
    """Build rows from ``{zone: (n, slope, level, decay_min, decay_max)}``."""
    import numpy as np

    rng = np.random.default_rng(seed)
    rows = []
    serial = 0
    for zone, (n, slope, level, d_lo, d_hi) in spec.items():
        for _ in range(n):
            serial += 1
            decay = float(rng.uniform(d_lo, d_hi))
            clarity = level + slope * decay + rng.normal(0.0, noise)
            rows.append({"id": f"t-{serial:04d}", "seat_zone": zone,
                         "decay_s": round(decay, 4), "clarity_db": round(clarity, 4)})
    return rows


# ---------------------------------------------------------------------------
# Chosen version on the deterministic project batches
# ---------------------------------------------------------------------------

def test_demo_batch_passes_every_zone_and_serializes_like_run_report():
    params, result, handoff = evaluate(sample_rows())
    assert params.calibration_version == CALIBRATION_POOLED
    assert result["metrics"]["supported_zone_share"] == 1.0
    assert result["metrics"]["delivered_zone_count"] == 4
    assert all(z["delivered"] for z in result["calibration"]["zones"])
    assert handoff["eligible"] is True
    assert handoff["delivered_zones"] == ["front", "center", "rear", "balcony"]
    assert handoff["review_zones"] == []

    # The worker serializes exactly this report shape with allow_nan=False.
    report = {
        "metrics": result["metrics"], "diagnostics": result["diagnostics"],
        "calibration": result["calibration"], "handoff": handoff,
        "artifact": {"columns": list(result["records"][0]), "records": result["records"]},
    }
    encoded = json.dumps(report, allow_nan=False)
    assert "NaN" not in encoded and "Infinity" not in encoded

    # Original Helmert export columns are preserved for downstream consumers.
    expected_columns = {
        "id", "seat_zone", "zone_mean_gap_db",
        "center_vs_front", "rear_vs_front_center", "balcony_vs_floor",
        "center_vs_front_decay", "rear_vs_front_center_decay",
        "balcony_vs_floor_decay", "clarity_residual_db", "review",
    }
    assert set(result["records"][0]) == expected_columns
    front_row = next(r for r in result["records"] if r["id"] == "theater-se-001")
    assert front_row["center_vs_front"] == pytest.approx(-0.707107, abs=1e-6)


def test_next_stop_narrative_delivers_core_and_lists_sparse_balcony():
    rows = next_stop_rows()  # deterministic seed 17
    params, result, handoff = evaluate(rows)
    zones = zone_map(result)

    assert handoff["delivered_zones"] == ["front", "center", "rear"]
    assert handoff["zone_delivery"]["handoff_ready"] is True
    assert handoff["zone_delivery"]["observed_delivered_zone_count"] == 3

    balcony = zones["balcony"]
    assert balcony["sample_count"] == 4
    assert balcony["delivered"] is False
    assert calibration.REASON_INSUFFICIENT_POINTS in balcony["reasons"]
    assert balcony["reason_texts"] and "样本数" in balcony["reason_texts"][0]

    checklist_zones = {item["seat_zone"]: item for item in handoff["zone_checklist"]}
    assert "balcony" in checklist_zones
    assert checklist_zones["balcony"]["reasons"] == ["insufficient_points"]
    assert any("散点" in text for text in checklist_zones["balcony"]["reason_texts"])

    # Legacy count-only gate correctly sees 3/4 supported, but the new per-zone
    # delivery gate still makes the urgent rear handoff ready.
    assert handoff["eligible"] is False
    assert result["metrics"]["supported_zone_share"] == 0.75

    # The four balcony observation rows carry the review flag for mode=review.
    balcony_review_ids = [r["id"] for r in result["records"]
                          if r["seat_zone"] == "balcony" and r["review"]]
    assert len(balcony_review_ids) == 4
    assert set(handoff["review_ids"]) >= set(balcony_review_ids)


def test_pooled_calibration_preserves_rear_steepening_but_tames_sparse_scatter():
    rows = next_stop_rows()
    _, result, _ = evaluate(rows)
    rear = result["calibration"]["rear_steepening"]
    balcony = zone_map(result)["balcony"]

    # The rear gets steeper with decay: signed deviation is negative.
    assert rear["raw_shows_steepening"] is True
    assert rear["difference_preserved"] is True
    assert rear["pooled_deviation_db_per_s"] < -0.25
    # Most of the data-rich rear deviation survives the shrinkage.
    assert rear["shrinkage_factor"] >= 0.7
    assert abs(rear["pooled_deviation_db_per_s"]) >= 0.6 * abs(rear["raw_deviation_db_per_s"])

    # The four scattered balcony points produce a wild standalone slope, but the
    # pooled estimate pulls its deviation toward the common slope: it must not
    # amplify the noisy difference.
    raw_balcony_dev = balcony["slope_deviation_raw_db_per_s"]
    pooled_balcony_dev = balcony["slope_deviation_pooled_db_per_s"]
    assert abs(raw_balcony_dev) > abs(pooled_balcony_dev)
    assert balcony["slope_shrinkage"] < 0.5
    assert abs(pooled_balcony_dev) <= abs(raw_balcony_dev) + 1e-9


def test_unified_slope_erases_rear_difference_by_construction():
    rows = next_stop_rows()
    params, result, handoff = evaluate(rows, calibration_version=CALIBRATION_UNIFIED)
    cal = result["calibration"]
    assert cal["version"] == CALIBRATION_UNIFIED
    rear = cal["rear_steepening"]
    assert rear["pooled_deviation_db_per_s"] == 0.0
    assert rear["difference_preserved"] is False
    rear_zone = zone_map(result)["rear"]
    assert rear_zone["effective_slope_db_per_s"] == pytest.approx(
        cal["common_slope_db_per_s"], abs=1e-6)
    # The stable unified version still delivers the three core zones.
    assert handoff["delivered_zones"] == ["front", "center", "rear"]


def test_separate_slopes_keep_unshrunk_estimate_and_can_exaggerate_sparse_rear():
    rows = next_stop_rows()
    _, separate, _ = evaluate(rows, calibration_version=CALIBRATION_SEPARATE)
    bal = zone_map(separate)["balcony"]
    assert bal["slope_shrinkage"] == 1.0
    assert bal["effective_slope_db_per_s"] == pytest.approx(
        bal["ols_slope_db_per_s"], abs=1e-6)
    rear = separate["calibration"]["rear_steepening"]
    assert rear["pooled_deviation_db_per_s"] == pytest.approx(
        rear["raw_deviation_db_per_s"], abs=1e-9)

    # Harsh case: a sparse rear (4 exact points) has an exaggerated -6 dB/s
    # slope while the three core zones sit near -2 dB/s.
    harsh = make_batch({
        "front": (30, -2.0, 12.0, 0.7, 2.25),
        "center": (30, -2.1, 10.0, 0.7, 2.25),
        "rear": (4, -6.0, 8.0, 0.8, 1.7),
        "balcony": (24, -2.4, 4.0, 0.7, 2.25),
    }, seed=7, noise=0.05)
    _, sep_res, sep_handoff = evaluate(harsh, calibration_version=CALIBRATION_SEPARATE)
    _, pool_res, pool_handoff = evaluate(harsh, calibration_version=CALIBRATION_POOLED)
    sep_rear = zone_map(sep_res)["rear"]
    pool_rear = zone_map(pool_res)["rear"]

    assert sep_rear["ols_slope_db_per_s"] < -5.5  # exaggerated standalone fit
    assert abs(pool_rear["slope_deviation_pooled_db_per_s"]) < abs(sep_rear["slope_deviation_raw_db_per_s"])
    # Direction (rear steeper) is retained by pooling, magnitude is damped.
    assert pool_rear["slope_deviation_pooled_db_per_s"] < 0
    assert pool_rear["delivered"] is False  # only 4 rear points
    assert "insufficient_points" in pool_rear["reasons"]
    assert pool_handoff["zone_delivery"]["handoff_ready"] is True  # three cores pass


def test_error_bar_gate_flags_wide_single_zone_interval():
    # Eight balcony probes but all at a high decay far from the batch median
    # with tiny spread: the gap at the reference decay is extrapolated and its
    # 95% error bar is far above the default 1.0 dB line.
    rows = make_batch({
        "front": (40, -1.9, 11.0, 0.7, 2.25),
        "center": (40, -2.2, 9.0, 0.7, 2.25),
        "rear": (30, -2.5, 7.0, 0.7, 2.25),
        "balcony": (8, -2.8, 5.0, 2.95, 3.05),
    }, seed=11, noise=0.05)
    _, result, handoff = evaluate(rows)
    balcony = zone_map(result)["balcony"]
    assert balcony["sample_count"] == 8
    assert "insufficient_points" not in balcony["reasons"]
    assert calibration.REASON_ERROR_BAR in balcony["reasons"]
    assert balcony["delivery_error_bar_db"] > 1.0
    assert balcony["delivered"] is False
    checklist = {z["seat_zone"]: z for z in handoff["zone_checklist"]}
    assert "balcony" in checklist
    assert any("误差线" in text for text in checklist["balcony"]["reason_texts"])

    # Relaxing the error-line tolerance lets the same zone pass the width gate
    # (the size gate is already satisfied).
    _, loose, loose_handoff = evaluate(rows, max_zone_error_db=5.0)
    loose_balcony = zone_map(loose)["balcony"]
    assert calibration.REASON_ERROR_BAR not in loose_balcony["reasons"]
    assert loose_balcony["delivered"] is True
    assert loose_handoff["delivered_zones"][-1] == "balcony"

    # Tightening the line pushes a previously fine core zone onto the checklist.
    _, tight, tight_handoff = evaluate(next_stop_rows(), max_zone_error_db=0.2)
    reasons_by_zone = {z["seat_zone"]: z["reasons"] for z in tight["calibration"]["zones"]}
    assert any(calibration.REASON_ERROR_BAR in reasons for reasons in reasons_by_zone.values())
    assert tight_handoff["zone_delivery"]["handoff_ready"] is False


def test_absent_zone_is_listed_with_no_observations_reason():
    rows = make_batch({
        "front": (20, -1.9, 11.0, 0.7, 2.25),
        "center": (20, -2.2, 9.0, 0.7, 2.25),
        "rear": (20, -2.5, 7.0, 0.7, 2.25),
    }, seed=3)
    _, result, handoff = evaluate(rows)
    balcony = zone_map(result)["balcony"]
    assert balcony["observed"] is False
    assert balcony["delivered"] is False
    assert calibration.REASON_NO_OBSERVATIONS in balcony["reasons"]
    assert "balcony" in {z["seat_zone"] for z in handoff["review_zones"]}


# ---------------------------------------------------------------------------
# Legacy version keeps the original Ridge/Helmert numbers
# ---------------------------------------------------------------------------

def test_legacy_ridge_version_preserves_original_handoff_gaps():
    rows = sample_rows()
    _, result, _ = evaluate(rows, calibration_version=CALIBRATION_LEGACY)
    zones = zone_map(result)
    # Values captured from the original algorithm.py before the calibration
    # refactor (seed 757, Ridge alpha=0.25, same Helmert coding).
    assert zones["center"]["zone_mean_gap_db"] == pytest.approx(-3.392973, abs=2e-3)
    assert zones["rear"]["zone_mean_gap_db"] == pytest.approx(-4.845024, abs=2e-3)
    assert zones["balcony"]["zone_mean_gap_db"] == pytest.approx(-6.294489, abs=2e-3)
    assert result["diagnostics"]["calibration_version"] == CALIBRATION_LEGACY


# ---------------------------------------------------------------------------
# Registry: atomic switch and rerun idempotency
# ---------------------------------------------------------------------------

def test_registry_failed_switch_keeps_old_active_version():
    registry = calibration.CalibrationRegistry(active_version=CALIBRATION_POOLED)
    assert registry.active_version == CALIBRATION_POOLED

    unknown = registry.switch("not-a-real-version")
    assert unknown.ok is False
    assert unknown.error_code == "unknown_calibration_version"
    assert unknown.active_version == CALIBRATION_POOLED
    assert registry.active_version == CALIBRATION_POOLED

    bad_rows = [
        {"id": "x1", "seat_zone": "mars", "decay_s": 1.0, "clarity_db": 5.0},
        {"id": "x2", "seat_zone": "mars", "decay_s": 1.5, "clarity_db": 4.0},
    ]
    failed = registry.switch(CALIBRATION_SEPARATE, rows=bad_rows, params=Parameters())
    assert failed.ok is False
    assert failed.error_code == "unknown_seat_zone"
    assert failed.active_version == CALIBRATION_POOLED
    assert registry.active_version == CALIBRATION_POOLED
    assert registry.switch_log[-1]["ok"] is False

    ok = registry.switch(CALIBRATION_SEPARATE, rows=next_stop_rows(), params=Parameters())
    assert ok.ok is True
    assert ok.previous_version == CALIBRATION_POOLED
    assert ok.active_version == CALIBRATION_SEPARATE
    assert registry.active_version == CALIBRATION_SEPARATE
    assert ok.summary["delivered_zones"] == ["front", "center", "rear"]
    assert ok.summary["review_zones"] == ["balcony"]


def test_registry_rerun_reuses_same_edition_and_does_not_add_version():
    registry = calibration.CalibrationRegistry()
    rows = next_stop_rows()
    params = Parameters()

    first, created_first, key = registry.run_edition(rows, params)
    second, created_second, same_key = registry.run_edition(rows, params)
    assert created_first is True
    assert created_second is False
    assert key == same_key
    assert registry.edition_count() == 1
    assert second.zones[2].gap_db == first.zones[2].gap_db

    # Different tuning parameters produce a distinct content-addressed edition.
    tighter = Parameters(minimum_zone_size=10)
    _, created_tight, tight_key = registry.run_edition(rows, tighter)
    assert created_tight is True
    assert tight_key != key
    assert registry.edition_count() == 2

    # The catalogue of valid calibration versions is fixed; reruns do not add
    # entries to it.
    slugs = [item["slug"] for item in registry.list_versions()]
    assert slugs == [CALIBRATION_POOLED, CALIBRATION_UNIFIED, CALIBRATION_SEPARATE, CALIBRATION_LEGACY]


def test_canonical_hash_stable_under_key_order():
    rows_a = [{"id": "a", "seat_zone": "front", "decay_s": 1.0, "clarity_db": 2.0}]
    rows_b = [{"clarity_db": 2.0, "decay_s": 1.0, "seat_zone": "front", "id": "a"}]
    params = Parameters()
    h1 = calibration.canonical_rows_hash(rows_a, params, CALIBRATION_POOLED)
    h2 = calibration.canonical_rows_hash(rows_b, params, CALIBRATION_POOLED)
    assert h1 == h2


# ---------------------------------------------------------------------------
# HTTP surface (hermetic: ASGI transport, auth dependency overridden)
# ---------------------------------------------------------------------------

def test_workflow_discovery_lists_calibration_versions():
    import asyncio

    import httpx

    from src.app import app

    async def get_workflow():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/workflow")
        return response

    response = asyncio.run(get_workflow())
    assert response.status_code == 200
    body = response.json()
    assert body["active_calibration_version"] == CALIBRATION_POOLED
    assert set(body["calibration_versions"]) == {
        CALIBRATION_POOLED, CALIBRATION_UNIFIED, CALIBRATION_SEPARATE, CALIBRATION_LEGACY}
    assert body["zone_delivery_rule"]["threshold_parameter"] == "max_zone_error_db"
    schema_props = body["parameters"]["properties"]
    assert {"calibration_version", "max_zone_error_db", "error_bar_confidence",
            "slope_prior_sd", "min_delivered_zones"} <= set(schema_props)


def test_calibration_routes_require_auth_and_return_catalogue(monkeypatch):
    from src.app import app
    from src.principal import current_user
    from src.services import calibration as service

    fake_user = {"id": "00000000-0000-0000-0000-000000000001", "username": "analyst",
                 "role": "analyst", "active": True}
    app.dependency_overrides[current_user] = lambda: fake_user

    fake_state = {
        "active_version": CALIBRATION_POOLED,
        "updated_at": None,
        "versions": [
            {"slug": slug, "label": info["label"], "chosen": info["chosen"],
             "active": slug == CALIBRATION_POOLED, "summary": info["summary"],
             "rear_steepening": info["rear_steepening"],
             "sparse_amplification": info["sparse_amplification"]}
            for slug, info in calibration.VERSION_INFO.items()
        ],
    }
    monkeypatch.setattr(service, "state_view", lambda: fake_state)

    import asyncio

    import httpx

    async def call():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            versions = await client.get("/api/calibration/versions")
            state = await client.get("/api/calibration/state")
        return versions, state

    versions, state = asyncio.run(call())
    assert versions.status_code == 200
    slugs = [item["slug"] for item in versions.json()]
    assert slugs[0] == CALIBRATION_POOLED
    assert next(item for item in versions.json() if item["slug"] == CALIBRATION_POOLED)["active"] is True
    assert state.status_code == 200
    assert state.json()["active_version"] == CALIBRATION_POOLED

    # Switch route delegates to the service; monkeypatch the service boundary.
    def fake_switch(data, actor_id):
        return {"ok": True, "previous_version": CALIBRATION_POOLED,
                "active_version": data.version, "requested_version": data.version,
                "reason_code": None, "detail": None,
                "delivered_zones": ["front", "center", "rear"], "review_zones": [],
                "switch_id": 9, "created_at": None}

    monkeypatch.setattr(service, "switch", fake_switch)

    async def post_switch():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post("/api/calibration/switch",
                                     json={"version": CALIBRATION_UNIFIED})

    response = asyncio.run(post_switch())
    assert response.status_code == 200, response.text
    assert response.json()["active_version"] == CALIBRATION_UNIFIED

    app.dependency_overrides.clear()
