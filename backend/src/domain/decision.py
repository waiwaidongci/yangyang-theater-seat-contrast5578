"""Handoff criterion for 巡演座位分区对比.

The batch-level Helmert support rule (``supported_zone_share >= 0.8``) remains
the team's original acceptance gate.  The calibration work adds a per-zone
delivery gate built from the single-zone error bars: zones that pass the
minimum-size and error-line checks are delivered; every other zone is listed
on the review checklist with stable reason codes and Chinese explanations.
"""


RULE = {"metric": 'supported_zone_share', "operator": '>=', "threshold": 0.8,
        "success_action": 'publish_seat_zone_contrasts', "fallback_action": 'remeasure_sparse_seating_zones'}


ZONE_DELIVERY_RULE = {
    "metric": "single_zone_error_bar_95_half_width_db",
    "operator": "<=",
    "threshold_parameter": "max_zone_error_db",
    "size_parameter": "minimum_zone_size",
    "min_delivered_parameter": "min_delivered_zones",
    "success_action": "deliver_qualified_seat_zones",
    "fallback_action": "review_failed_zones_with_reasons",
}


def _zone_checklist(result):
    checklist = []
    for zone in result.get("zone_reports", []):
        if zone["delivered"]:
            continue
        checklist.append({
            "seat_zone": zone["seat_zone"],
            "sample_count": zone["sample_count"],
            "delivered": False,
            "reasons": list(zone["reasons"]),
            "reason_texts": list(zone["reason_texts"]),
            "zone_mean_gap_db": zone["zone_mean_gap_db"],
            "delivery_error_bar_db": zone["delivery_error_bar_db"],
            "reference_error_bar_db": zone["reference_error_bar_db"],
            "ols_slope_db_per_s": zone["ols_slope_db_per_s"],
            "effective_slope_db_per_s": zone["effective_slope_db_per_s"],
            "slope_shrinkage": zone["slope_shrinkage"],
        })
    return checklist


def handoff(result, params=None):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    checklist = _zone_checklist(result)
    delivered_zones = [zone["seat_zone"] for zone in result.get("zone_reports", []) if zone["delivered"]]
    review_zones = [
        {"seat_zone": item["seat_zone"], "reasons": item["reasons"],
         "reason_texts": item["reason_texts"],
         "sample_count": item["sample_count"],
         "delivery_error_bar_db": item["delivery_error_bar_db"]}
        for item in checklist
    ]
    min_delivered = getattr(params, "min_delivered_zones", 3) if params is not None else 3
    zone_delivery = {
        **ZONE_DELIVERY_RULE,
        "observed_delivered_zone_count": len(delivered_zones),
        "required_delivered_zone_count": min_delivered,
        "delivered_zones": delivered_zones,
        "review_zones": review_zones,
        # The urgent rear handoff may proceed once the required core zones pass
        # their single-zone error lines; failed zones travel on the checklist.
        "handoff_ready": len(delivered_zones) >= min_delivered,
    }
    calibration = result.get("calibration", {})
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
        "calibration_version": result.get("diagnostics", {}).get("calibration_version"),
        "calibration_version_label": result.get("diagnostics", {}).get("calibration_version_label"),
        "calibration_spec_hash": result.get("diagnostics", {}).get("calibration_spec_hash"),
        "zone_delivery": zone_delivery,
        "delivered_zones": delivered_zones,
        "review_zones": review_zones,
        "zone_checklist": checklist,
        "rear_steepening": result.get("diagnostics", {}).get("rear_steepening"),
    }
