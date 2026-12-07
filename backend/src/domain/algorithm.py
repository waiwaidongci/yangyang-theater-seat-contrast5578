"""Encode successive seat-zone contrasts and their reverberation interactions.

The Helmert contrast coding and per-observation export columns are unchanged
from the original handoff.  The slope calibration itself lives in
:mod:`src.domain.calibration` and defaults to the selected information-pooled
version that keeps the rear zone's extra steepening without letting a few
scattered side-floor points amplify it.
"""
from collections import Counter

import numpy as np
from scipy.linalg import helmert

from src.domain import calibration
from src.domain.numeric import number

ZONES = calibration.ZONES
INDEX = calibration.INDEX
CONTRASTS = ("center_vs_front", "rear_vs_front_center", "balcony_vs_floor")


def evaluate(rows, params):
    unknown = sorted({row["seat_zone"] for row in rows} - set(INDEX))
    if unknown:
        raise ValueError(f"Unknown seat zones: {', '.join(unknown[:5])}.")
    zones = [row["seat_zone"] for row in rows]
    counts = Counter(zones)
    observed_zones = [zone for zone in ZONES if counts[zone] > 0]
    if len(observed_zones) < 2:
        raise ValueError("Provide clarity measurements from at least two distinct seat zones.")

    fit = calibration.fit_calibration(rows, params)
    report = fit.public_report()

    # Set positive contrast toward the newly introduced zone (same coding as
    # the original Helmert handoff).
    coding = -helmert(len(ZONES)).T
    seat_matrix = coding[[INDEX[zone] for zone in zones]]
    decay = np.asarray([row["decay_s"] for row in rows], dtype=float)
    # Center at the batch median, so zone gaps describe an actual reference decay time.
    baseline_decay = fit.baseline_decay
    centered_decay = decay - baseline_decay
    clarity = np.asarray([row["clarity_db"] for row in rows], dtype=float)
    errors = clarity - fit.fitted
    review_gap = fit.review_residual_gap

    gap_by_zone = {item.seat_zone: item.gap_db for item in fit.zones}
    delivered_by_zone = {item.seat_zone: item.delivered for item in fit.zones}

    records = []
    for i, row in enumerate(rows):
        zone = row["seat_zone"]
        zone_under_gate = not delivered_by_zone.get(zone, False)
        records.append({
            "id": row["id"], "seat_zone": zone,
            "zone_mean_gap_db": number(gap_by_zone[zone]),
            **dict(zip(CONTRASTS, map(number, seat_matrix[i]))),
            **{f"{key}_decay": number(value * centered_decay[i])
               for key, value in zip(CONTRASTS, seat_matrix[i])},
            "clarity_residual_db": number(errors[i]),
            "review": bool(
                counts[zone] < params.minimum_zone_size
                or zone_under_gate
                or abs(errors[i]) > review_gap
            ),
        })

    supported = sum(counts[z] >= params.minimum_zone_size for z in ZONES)
    delivered_count = sum(1 for item in fit.zones if item.delivered)
    return {
        "metrics": {
            "supported_zone_share": number(supported / len(ZONES)),
            "clarity_fit_mae_db": number(float(np.mean(np.abs(errors)))),
            "delivered_zone_share": number(delivered_count / len(ZONES)),
            "delivered_zone_count": delivered_count,
            "review_zone_count": len(ZONES) - delivered_count,
        },
        "diagnostics": {
            "zone_order": list(ZONES),
            "zone_counts": {zone: counts[zone] for zone in ZONES},
            "contrast_weights": {zone: dict(zip(CONTRASTS, map(number, coding[i])))
                                for i, zone in enumerate(ZONES)},
            "baseline_decay_seconds": number(baseline_decay),
            "reference_clarity_by_zone": {
                zone: number(item.reference_clarity_db)
                for item in fit.zones
                if item.observed and item.reference_clarity_db is not None
            },
            "review_residual_db": number(review_gap),
            "minimum_zone_size": params.minimum_zone_size,
            "calibration_version": fit.version,
            "calibration_version_label": report["version_label"],
            "calibration_spec_hash": fit.spec_hash,
            "zone_calibration": report["zones"],
            "rear_steepening": report["rear_steepening"],
            "common_slope_db_per_s": report["common_slope_db_per_s"],
            "slope_heterogeneity_sd": report["slope_heterogeneity_sd"],
            "error_bar_confidence": params.error_bar_confidence,
            "max_zone_error_db": params.max_zone_error_db,
        },
        # Convenience projection for callers that want the checklist directly.
        "zone_reports": report["zones"],
        "calibration": report,
        "records": records,
    }
