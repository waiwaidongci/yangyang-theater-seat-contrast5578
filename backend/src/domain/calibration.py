"""Calibration versions for the touring seat-zone speech pipeline.

The handoff problem is a bias/variance choice around the decay (reverberation)
slope of the rear zone:

* ``unified_common_slope`` fits one slope for every seat zone.  It is stable
  when only a few scattered side-floor probes arrive, but the common slope
  smooths away the rear zone's extra steepening as decay time grows.
* ``separate_zone_slopes`` gives every zone its own OLS slope.  The rear
  steepening is kept, but a slope estimated from a handful of points (or a
  narrow decay spread) has a huge standard error and produces an exaggerated
  difference.
* ``pooled_rear_slope`` -- the version selected for handoff -- performs
  information-aware partial pooling.  Each zone slope is shrunk toward the
  precision-weighted common slope with

      kappa_z = tau^2 / (tau^2 + SE(s_z)^2)

  A data-rich rear zone keeps almost all of its genuine deviation (kappa near
  one); a sparse scattered zone with a large slope standard error is pulled
  back toward the common slope (kappa near zero), so its noise can never
  amplify the rear-vs-common difference.

Each zone also receives a single-zone error bar for the delivered gap against
the preceding zones.  A zone is delivered only when it has enough observations,
an identifiable decay spread and its 95% error-bar half-width is within
``max_zone_error_db``.  Every non-delivered zone carries stable reason codes and
Chinese explanations for the review checklist.

The :class:`CalibrationRegistry` adds the version-switch safety semantics: a
candidate version is dry-run fitted before the active pointer moves, so a failed
switch keeps the previous version; a content-addressed edition ledger makes
reruns reuse the same effective version instead of minting a new one.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy import stats
from scipy.linalg import helmert
from sklearn.linear_model import Ridge

from src.domain.contract import (
    CALIBRATION_LEGACY,
    CALIBRATION_POOLED,
    CALIBRATION_SEPARATE,
    CALIBRATION_UNIFIED,
    DEFAULT_CALIBRATION,
)
from src.domain.numeric import number

ZONES = ("front", "center", "rear", "balcony")
INDEX = {zone: i for i, zone in enumerate(ZONES)}
REAR_ZONE = "rear"

#: Reason codes emitted on the per-zone review checklist.
REASON_NO_OBSERVATIONS = "no_observations"
REASON_INSUFFICIENT_POINTS = "insufficient_points"
REASON_DECAY_SPREAD = "decay_spread_insufficient"
REASON_ERROR_BAR = "error_bar_exceeds_limit"
REASON_NON_FINITE = "statistic_non_finite"

REASON_TEXT: dict[str, str] = {
    REASON_NO_OBSERVATIONS: "该座区本批次没有任何测点，无法交付。",
    REASON_INSUFFICIENT_POINTS: "测点数量少于单区最小样本数，散点不足以稳定估计座区差值。",
    REASON_DECAY_SPREAD: "混响时间取值范围过窄或无变化，斜率与基准衰减点外推不可识别。",
    REASON_ERROR_BAR: "单区误差线（95% 半宽）超过交接允许上限，差值不确定度过大。",
    REASON_NON_FINITE: "校准统计出现非有限值，该座区结果不可用。",
}

VERSION_INFO: dict[str, dict[str, Any]] = {
    CALIBRATION_POOLED: {
        "slug": CALIBRATION_POOLED,
        "label": "信息加权部分池化（选定交接版）",
        "chosen": True,
        "summary": "公共混响斜率 + 各区按自身信息量收缩的斜率偏差；后区变陡保留，少量散点不能放大。",
        "rear_steepening": "retained_with_shrinkage",
        "sparse_amplification": "suppressed_by_information_shrinkage",
    },
    CALIBRATION_UNIFIED: {
        "slug": CALIBRATION_UNIFIED,
        "label": "统一混响斜率（稳定基线版）",
        "chosen": False,
        "summary": "四区共用一条衰减斜率，最稳定，但后区随混响变陡的差异被抹平。",
        "rear_steepening": "erased_by_common_slope",
        "sparse_amplification": "none",
    },
    CALIBRATION_SEPARATE: {
        "slug": CALIBRATION_SEPARATE,
        "label": "各区独立斜率（无收缩版）",
        "chosen": False,
        "summary": "每区单独拟合斜率，后区差异完整保留，但少量散点会估出夸张差值。",
        "rear_steepening": "kept_unshrunk",
        "sparse_amplification": "high_variance_extrapolation",
    },
    CALIBRATION_LEGACY: {
        "slug": CALIBRATION_LEGACY,
        "label": "Helmert-Ridge 交互（仓库旧版）",
        "chosen": False,
        "summary": "Helmert 对比加全部混响交互项的 Ridge(alpha=0.25) 拟合，保留原仓库行为。",
        "rear_steepening": "ridge_interaction",
        "sparse_amplification": "partially_regularized_globally",
    },
}

#: Below this centered decay sum of squares a zone slope is treated as
#: unidentified (units: seconds^2).  It is far below any realistic 8-point
#: spread while still catching a handful of identical decay readings.
MIN_SXX = 1e-6
EPS_SLOPE = 1e-3


class CalibrationError(ValueError):
    """Raised when a calibration version cannot be applied to a batch."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass
class ZoneFit:
    """Per-zone regression and delivery assessment."""

    seat_zone: str
    sample_count: int
    observed: bool
    x_mean: float
    sxx: float
    ols_slope: float | None
    ols_intercept_at_reference: float | None
    slope_se: float | None
    effective_slope: float | None
    reference_clarity_db: float | None
    gap_db: float
    reference_error_bar_db: float | None
    gap_error_bar_db: float | None
    delivery_error_bar_db: float | None
    shrinkage: float | None
    slope_deviation_raw: float | None
    slope_deviation_pooled: float | None
    delivered: bool
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = dict(self.__dict__)
        data["reason_texts"] = [REASON_TEXT.get(code, code) for code in self.reasons]
        return data


@dataclass
class CalibrationFit:
    """Result of fitting one calibration version."""

    version: str
    spec_hash: str
    baseline_decay: float
    sigma_db: float
    residual_df: int
    confidence: float
    tcrit: float
    common_slope: float | None
    heterogeneity_sd: float | None
    shrinkage_factors: dict[str, float]
    zones: list[ZoneFit]
    rear_steepening: dict[str, Any] | None
    fitted: np.ndarray
    review_residual_gap: float

    def zone_by_name(self, zone: str) -> ZoneFit | None:
        return next((item for item in self.zones if item.seat_zone == zone), None)

    def public_report(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "version_label": VERSION_INFO[self.version]["label"],
            "chosen_version": self.version == DEFAULT_CALIBRATION,
            "spec_hash": self.spec_hash,
            "baseline_decay_seconds": number(self.baseline_decay),
            "residual_sigma_db": number(self.sigma_db),
            "residual_df": int(self.residual_df),
            "error_bar_confidence": self.confidence,
            "error_bar_tcrit": number(self.tcrit),
            "common_slope_db_per_s": number(self.common_slope) if self.common_slope is not None else None,
            "slope_heterogeneity_sd": number(self.heterogeneity_sd) if self.heterogeneity_sd is not None else None,
            "slope_shrinkage": {z: number(k) for z, k in self.shrinkage_factors.items()},
            "zones": [_jsonable_zone(z) for z in self.zones],
            "rear_steepening": _jsonable_rear(self.rear_steepening),
            "review_residual_db": number(self.review_residual_gap),
        }


def _r(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return number(float(value))


def _jsonable_zone(zone: ZoneFit) -> dict[str, Any]:
    return {
        "seat_zone": zone.seat_zone,
        "sample_count": int(zone.sample_count),
        "observed": bool(zone.observed),
        "ols_slope_db_per_s": _r(zone.ols_slope),
        "slope_se_db_per_s": _r(zone.slope_se),
        "effective_slope_db_per_s": _r(zone.effective_slope),
        "reference_clarity_db": _r(zone.reference_clarity_db),
        "zone_mean_gap_db": number(zone.gap_db),
        "reference_error_bar_db": _r(zone.reference_error_bar_db),
        "gap_error_bar_db": _r(zone.gap_error_bar_db),
        "delivery_error_bar_db": _r(zone.delivery_error_bar_db),
        "slope_shrinkage": _r(zone.shrinkage),
        "slope_deviation_raw_db_per_s": _r(zone.slope_deviation_raw),
        "slope_deviation_pooled_db_per_s": _r(zone.slope_deviation_pooled),
        "delivered": bool(zone.delivered),
        "reasons": list(zone.reasons),
        "reason_texts": [REASON_TEXT.get(code, code) for code in zone.reasons],
    }


def _jsonable_rear(rear: dict[str, Any] | None) -> dict[str, Any] | None:
    if rear is None:
        return None
    return {key: (_r(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value)
            for key, value in rear.items()}


def canonical_rows_hash(rows: list[dict[str, Any]], params: Any, version: str) -> str:
    """Stable content key for (version, observations, tuning parameters)."""
    payload = json.dumps(
        {"version": version, "rows": rows, "parameters": _params_dump(params)},
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _params_dump(params: Any) -> dict[str, Any]:
    if hasattr(params, "model_dump"):
        return params.model_dump()
    if isinstance(params, dict):
        return dict(params)
    return {key: getattr(params, key) for key in (
        "minimum_zone_size", "calibration_version", "error_bar_confidence",
        "max_zone_error_db", "slope_prior_sd", "min_delivered_zones",
    ) if hasattr(params, key)}


def _coerce_options(params: Any, version: str | None) -> dict[str, Any]:
    dump = _params_dump(params) if params is not None else {}
    return {
        "version": version or dump.get("calibration_version") or DEFAULT_CALIBRATION,
        "minimum_zone_size": int(dump.get("minimum_zone_size", 8)),
        "confidence": float(dump.get("error_bar_confidence", 0.95)),
        "max_zone_error_db": float(dump.get("max_zone_error_db", 1.0)),
        "slope_prior_sd": float(dump.get("slope_prior_sd", 0.5)),
        "min_delivered_zones": int(dump.get("min_delivered_zones", 3)),
    }


def _validate_rows(rows: list[dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], np.ndarray, float]:
    unknown = sorted({row["seat_zone"] for row in rows} - set(INDEX))
    if unknown:
        raise CalibrationError("unknown_seat_zone", f"Unknown seat zones: {', '.join(unknown[:5])}.")
    by_zone: dict[str, list[dict[str, Any]]] = {zone: [] for zone in ZONES}
    for row in rows:
        by_zone[row["seat_zone"]].append(row)
    observed = [zone for zone in ZONES if by_zone[zone]]
    if len(observed) < 2:
        raise CalibrationError("insufficient_zones",
                               "Provide clarity measurements from at least two distinct seat zones.")
    decay = np.asarray([row["decay_s"] for row in rows], dtype=float)
    if not np.all(np.isfinite(decay)):
        raise CalibrationError(REASON_NON_FINITE, "Decay observations must be finite.")
    baseline = float(np.median(decay))
    return by_zone, decay, baseline


def _zone_ols(group: list[dict[str, Any]], baseline: float) -> dict[str, Any]:
    """Per-zone OLS clarity = a + s*(decay-baseline), with centroid geometry."""
    n = len(group)
    d = np.asarray([row["decay_s"] for row in group], dtype=float) - baseline
    y = np.asarray([row["clarity_db"] for row in group], dtype=float)
    x_mean = float(d.mean()) if n else 0.0
    y_mean = float(y.mean()) if n else 0.0
    sxx = float(np.sum((d - x_mean) ** 2)) if n else 0.0
    if n >= 2 and sxx > MIN_SXX and np.all(np.isfinite(y)):
        sxy = float(np.sum((d - x_mean) * (y - y_mean)))
        slope = sxy / sxx
        intercept = y_mean - slope * x_mean
        resid = y - (intercept + slope * d)
        return {"n": n, "x_mean": x_mean, "y_mean": y_mean, "sxx": sxx,
                "slope": float(slope), "intercept": float(intercept), "resid": resid,
                "identifiable": True}
    return {"n": n, "x_mean": x_mean, "y_mean": y_mean, "sxx": sxx,
            "slope": None, "intercept": None, "resid": np.asarray([]), "identifiable": False}


def _pooled_scale(ols: dict[str, dict[str, Any]], total_n: int) -> tuple[float, int]:
    rss = 0.0
    used_zones = 0
    used_n = 0
    for fit in ols.values():
        if fit["identifiable"]:
            rss += float(np.sum(fit["resid"] ** 2))
            used_zones += 1
            used_n += fit["n"]
    df = used_n - 2 * used_zones
    if df >= 1 and rss > 0.0:
        return math.sqrt(rss / df), int(df)
    # Tiny or perfectly determined batches: use a conservative scale so error
    # bars stay finite and the count/width gates remain the binding constraint.
    return 0.58, max(1, total_n - 2 * max(1, used_zones))


def _common_slope(ols: dict[str, dict[str, Any]], sigma: float) -> tuple[float | None, dict[str, float], float]:
    """Precision-weighted common slope; weights w_z = Sxx_z / sigma^2."""
    weights: dict[str, float] = {}
    for zone, fit in ols.items():
        if fit["identifiable"] and fit["sxx"] > MIN_SXX:
            weights[zone] = fit["sxx"] / (sigma ** 2)
    total_w = float(sum(weights.values()))
    if total_w <= 0:
        return None, weights, 0.0
    common = sum(weights[z] * ols[z]["slope"] for z in weights) / total_w
    return float(common), weights, total_w


def _shrinkage_tau2(
    ols: dict[str, dict[str, Any]], sigma: float, options: dict[str, Any],
) -> tuple[float, float | None]:
    """Prior variance for genuine zone slope deviations.

    Moment estimate from the information core (zones whose own slope is at
    least as precise as the prior scale), regularized by the configured prior
    variance so a sparse wild slope can never inflate the prior.
    """
    prior_sd = options["slope_prior_sd"]
    prior_var = prior_sd ** 2
    core_slopes: list[float] = []
    core_se2: list[float] = []
    for fit in ols.values():
        if not fit["identifiable"]:
            continue
        se2 = sigma ** 2 / fit["sxx"]
        if math.sqrt(se2) <= prior_sd and fit["n"] >= options["minimum_zone_size"]:
            core_slopes.append(fit["slope"])
            core_se2.append(se2)
    if len(core_slopes) >= 2:
        mom = float(np.var(core_slopes, ddof=1)) - float(np.mean(core_se2))
        tau2 = max(prior_var, max(0.0, mom))
    else:
        tau2 = prior_var
    return tau2, math.sqrt(tau2)


def _build_zone_reports(
    by_zone: dict[str, list[dict[str, Any]]],
    ols: dict[str, dict[str, Any]],
    sigma: float,
    df: int,
    tcrit: float,
    common_slope: float | None,
    options: dict[str, Any],
    version: str,
    effective_slopes: dict[str, float | None],
    reference_levels: dict[str, float | None],
    retention: dict[str, float | None],
) -> tuple[list[ZoneFit], dict[str, Any] | None]:
    reports: list[ZoneFit] = []
    previous_levels: list[tuple[str, float | None]] = []
    weights = {z: (ols[z]["sxx"] / sigma ** 2 if ols[z]["identifiable"] else 0.0) for z in ZONES}
    total_w = sum(weights.values())

    for zone in ZONES:
        group = by_zone[zone]
        fit = ols[zone]
        n = fit["n"]
        observed = n > 0
        reasons: list[str] = []
        if not observed:
            reasons.append(REASON_NO_OBSERVATIONS)

        se_slope = sigma / math.sqrt(fit["sxx"]) if fit["identifiable"] else None

        eff_slope = effective_slopes.get(zone)
        kappa = retention.get(zone)
        raw_dev: float | None = None
        calibrated_dev: float | None = None
        if observed and fit["identifiable"] and common_slope is not None:
            raw_dev = fit["slope"] - common_slope
            if eff_slope is not None:
                calibrated_dev = eff_slope - common_slope
            if kappa is None and calibrated_dev is not None and abs(raw_dev) > EPS_SLOPE:
                # Versions without an explicit shrinkage factor (legacy Ridge):
                # report the realized retention of the calibrated deviation.
                kappa = calibrated_dev / raw_dev

        ref_level = reference_levels.get(zone)
        if ref_level is None and observed and fit["identifiable"] and eff_slope is not None:
            # Keep each calibrated line through the zone centroid.
            ref_level = fit["y_mean"] - eff_slope * fit["x_mean"]
            reference_levels[zone] = ref_level

        # Single-zone error bars for the reference level at baseline decay.
        ref_eb = None
        gap_eb = None
        gap_db = 0.0
        if observed and fit["identifiable"] and math.isfinite(sigma):
            var_ref = 1.0 / n + (fit["x_mean"] ** 2) / fit["sxx"]
            se_ref = sigma * math.sqrt(max(var_ref, 0.0))
            ref_eb = tcrit * se_ref
            # The delivered gap compares against every previous observed zone
            # (same ordering rule as the Helmert handoff), while its variance
            # only counts zones with an identifiable single-zone regression.
            prev_all = [(z, level) for z, level in previous_levels if level is not None]
            prev_var = [(z, level) for z, level in prev_all if ols[z]["identifiable"]]
            if prev_all and ref_level is not None:
                m = len(prev_all)
                gap_db = ref_level - float(np.mean([level for _, level in prev_all]))
                if prev_var:
                    var_gap = var_ref + (1.0 / m ** 2) * sum(
                        1.0 / ols[pz]["n"] + (ols[pz]["x_mean"] ** 2) / ols[pz]["sxx"]
                        for pz, _ in prev_var
                    )
                    gap_eb = tcrit * sigma * math.sqrt(max(var_gap, 0.0))
                else:
                    gap_eb = ref_eb
            else:
                # Anchor zone: the gap is the reference level itself.
                gap_eb = ref_eb

        # The anchor zone is delivered on its own reference error line; every
        # later zone is judged on the error bar of its gap versus predecessors.
        is_anchor = not previous_levels
        delivery_eb = ref_eb if is_anchor else gap_eb

        if observed and n < options["minimum_zone_size"]:
            reasons.append(REASON_INSUFFICIENT_POINTS)
        if observed and (not fit["identifiable"] or fit["sxx"] <= MIN_SXX):
            reasons.append(REASON_DECAY_SPREAD)
        if observed:
            if delivery_eb is None or not math.isfinite(delivery_eb):
                reasons.append(REASON_NON_FINITE)
            elif delivery_eb > options["max_zone_error_db"]:
                reasons.append(REASON_ERROR_BAR)

        delivered = observed and not reasons
        if not delivered and not reasons:
            reasons.append(REASON_NON_FINITE)

        report = ZoneFit(
            seat_zone=zone, sample_count=n, observed=observed,
            x_mean=fit["x_mean"], sxx=fit["sxx"],
            ols_slope=fit["slope"], ols_intercept_at_reference=fit["intercept"],
            slope_se=se_slope, effective_slope=eff_slope,
            reference_clarity_db=ref_level, gap_db=float(gap_db) if math.isfinite(gap_db) else 0.0,
            reference_error_bar_db=ref_eb, gap_error_bar_db=gap_eb,
            delivery_error_bar_db=delivery_eb, shrinkage=kappa,
            slope_deviation_raw=raw_dev, slope_deviation_pooled=calibrated_dev,
            delivered=bool(delivered), reasons=reasons,
        )
        reports.append(report)
        if ref_level is not None:
            previous_levels.append((zone, ref_level))
        else:
            previous_levels.append((zone, None))

    # Rear steepening contrast versus the precision-weighted common slope.
    rear_block = _rear_steepening(reports, ols, sigma, total_w, tcrit, common_slope)
    return reports, rear_block


def _rear_steepening(
    reports: list[ZoneFit], ols: dict[str, dict[str, Any]],
    sigma: float, total_w: float, tcrit: float, common_slope: float | None,
) -> dict[str, Any] | None:
    rear = next((item for item in reports if item.seat_zone == REAR_ZONE), None)
    if rear is None or not rear.observed or rear.ols_slope is None or common_slope is None:
        return None
    fit = ols[REAR_ZONE]
    v_rear = sigma ** 2 / fit["sxx"] if fit["sxx"] > MIN_SXX else float("inf")
    # Var(s_rear - s_common) = v_rear - 1/W for the precision-weighted mean.
    contrast_var = max(1e-12, v_rear - 1.0 / total_w) if total_w > 0 else v_rear
    raw_eb = tcrit * math.sqrt(contrast_var) if math.isfinite(contrast_var) else None
    raw_dev = rear.slope_deviation_raw if rear.slope_deviation_raw is not None else rear.ols_slope - common_slope
    pooled_dev = rear.slope_deviation_pooled
    kappa = rear.shrinkage if rear.shrinkage is not None else 1.0
    # Negative deviation means clarity falls faster as decay grows (steeper).
    raw_steepens = raw_dev < -EPS_SLOPE
    pooled_steepens = pooled_dev is not None and pooled_dev < -EPS_SLOPE
    return {
        "zone": REAR_ZONE,
        "common_slope_db_per_s": common_slope,
        "rear_ols_slope_db_per_s": rear.ols_slope,
        "rear_pooled_slope_db_per_s": rear.effective_slope,
        "raw_deviation_db_per_s": raw_dev,
        "pooled_deviation_db_per_s": pooled_dev,
        "shrinkage_factor": kappa,
        "retained_ratio": kappa,
        "raw_deviation_error_bar_db_per_s": raw_eb,
        "pooled_deviation_error_bar_db_per_s": raw_eb * kappa if raw_eb is not None else None,
        "raw_shows_steepening": bool(raw_steepens),
        "difference_preserved": bool(raw_steepens and pooled_steepens),
        "interpretation": (
            "后区斜率比公共斜率更负，即随混响变长清晰度下降更快；收缩后方向与量级保留。"
            if pooled_steepens else
            "本批后区收缩后未表现出可保留的额外变陡差异。"
        ),
    }


def _fitted_values(
    rows: list[dict[str, Any]], by_zone: dict[str, list[dict[str, Any]]],
    baseline: float, effective_slopes: dict[str, float | None],
    reference_levels: dict[str, float | None], ols: dict[str, dict[str, Any]],
) -> np.ndarray:
    index_by_id = {row["id"]: i for i, row in enumerate(rows)}
    fitted = np.zeros(len(rows), dtype=float)
    for zone, group in by_zone.items():
        slope = effective_slopes.get(zone)
        ref = reference_levels.get(zone)
        if slope is None or ref is None:
            # Last-resort: zone mean (never expected for validated batches).
            mean_y = float(np.mean([r["clarity_db"] for r in group])) if group else 0.0
            for row in group:
                fitted[index_by_id[row["id"]]] = mean_y
            continue
        for row in group:
            x = row["decay_s"] - baseline
            fitted[index_by_id[row["id"]]] = ref + slope * x
    return fitted


def _review_gap(residuals: np.ndarray) -> float:
    center = float(np.median(residuals))
    mad = float(np.median(np.abs(residuals - center)))
    return max(1.6, 2.75 * mad)


def fit_calibration(rows: list[dict[str, Any]], params: Any = None,
                    version: str | None = None) -> CalibrationFit:
    """Fit the requested calibration version and return zone assessments."""
    options = _coerce_options(params, version)
    slug = options["version"]
    if slug not in VERSION_INFO:
        raise CalibrationError("unknown_calibration_version",
                               f"Unknown calibration version: {slug}.")
    by_zone, decay, baseline = _validate_rows(rows)
    total_n = len(rows)
    ols = {zone: _zone_ols(by_zone[zone], baseline) for zone in ZONES}
    sigma, df = _pooled_scale(ols, total_n)
    tcrit = float(stats.t.ppf(0.5 + options["confidence"] / 2.0, df))
    common_slope, weights, total_w = _common_slope(ols, sigma)
    tau2, tau_sd = _shrinkage_tau2(ols, sigma, options)

    effective_slopes: dict[str, float | None] = {}
    reference_levels: dict[str, float | None] = {}
    shrinkage_factors: dict[str, float | None] = {}

    if slug == CALIBRATION_UNIFIED:
        for zone, fit in ols.items():
            if fit["identifiable"] and common_slope is not None:
                effective_slopes[zone] = common_slope
                reference_levels[zone] = fit["y_mean"] - common_slope * fit["x_mean"]
                shrinkage_factors[zone] = 0.0
            elif fit["n"]:
                effective_slopes[zone] = None
                reference_levels[zone] = fit["y_mean"]
    elif slug == CALIBRATION_SEPARATE:
        for zone, fit in ols.items():
            if fit["identifiable"]:
                effective_slopes[zone] = fit["slope"]
                reference_levels[zone] = fit["intercept"]
                shrinkage_factors[zone] = 1.0
            elif fit["n"]:
                reference_levels[zone] = fit["y_mean"]
    elif slug == CALIBRATION_POOLED:
        for zone, fit in ols.items():
            if fit["identifiable"] and common_slope is not None:
                se2 = (sigma ** 2) / fit["sxx"]
                kappa = tau2 / (tau2 + se2)
                shrinkage_factors[zone] = kappa
                pooled_slope = common_slope + kappa * (fit["slope"] - common_slope)
                effective_slopes[zone] = pooled_slope
                reference_levels[zone] = fit["y_mean"] - pooled_slope * fit["x_mean"]
            elif fit["n"]:
                # Unidentifiable slope: fall back to the common slope if known,
                # otherwise the zone mean; the delivery gate will reject it.
                effective_slopes[zone] = common_slope
                reference_levels[zone] = fit["y_mean"]
                shrinkage_factors[zone] = 0.0
    elif slug == CALIBRATION_LEGACY:
        coding = -helmert(len(ZONES)).T  # (4, 3): rows are zones, cols contrasts
        zone_index = [INDEX[row["seat_zone"]] for row in rows]
        seat_matrix = coding[zone_index]
        centered = decay - baseline
        clarity = np.asarray([row["clarity_db"] for row in rows], dtype=float)
        design = np.column_stack([seat_matrix, centered, seat_matrix * centered[:, None]])
        model = Ridge(alpha=0.25).fit(design, clarity)
        fitted_legacy = model.predict(design)
        zone_baselines = model.intercept_ + coding @ model.coef_[:len(ZONES) - 1]
        slope_coef = model.coef_[len(ZONES) - 1]
        zone_slopes = slope_coef + coding @ model.coef_[len(ZONES):]
        for i, zone in enumerate(ZONES):
            reference_levels[zone] = float(zone_baselines[i])
            effective_slopes[zone] = float(zone_slopes[i])
            shrinkage_factors[zone] = None  # type: ignore[assignment]
        fitted = fitted_legacy
        residuals = clarity - fitted
        review_gap = _review_gap(residuals)
        zones, rear_block = _build_zone_reports(
            by_zone, ols, sigma, df, tcrit, common_slope, options, slug,
            effective_slopes, reference_levels, shrinkage_factors,
        )
        fit_obj = CalibrationFit(
            version=slug, spec_hash=canonical_rows_hash(rows, params, slug),
            baseline_decay=baseline, sigma_db=sigma, residual_df=df,
            confidence=options["confidence"], tcrit=tcrit, common_slope=common_slope,
            heterogeneity_sd=tau_sd, shrinkage_factors={z: (k if k is not None else 0.0) for z, k in shrinkage_factors.items()},
            zones=zones, rear_steepening=rear_block, fitted=fitted,
            review_residual_gap=review_gap,
        )
        return fit_obj

    zones, rear_block = _build_zone_reports(
        by_zone, ols, sigma, df, tcrit, common_slope, options, slug,
        effective_slopes, reference_levels, shrinkage_factors,
    )
    fitted = _fitted_values(rows, by_zone, baseline, effective_slopes, reference_levels, ols)
    residuals = np.asarray([row["clarity_db"] for row in rows], dtype=float) - fitted
    review_gap = _review_gap(residuals)

    return CalibrationFit(
        version=slug,
        spec_hash=canonical_rows_hash(rows, params, slug),
        baseline_decay=baseline, sigma_db=sigma, residual_df=df,
        confidence=options["confidence"], tcrit=tcrit,
        common_slope=common_slope, heterogeneity_sd=tau_sd,
        shrinkage_factors=shrinkage_factors, zones=zones,
        rear_steepening=rear_block, fitted=fitted, review_residual_gap=review_gap,
    )


# ---------------------------------------------------------------------------
# Version registry: atomic switching with old-version retention and
# content-addressed rerun idempotency.
# ---------------------------------------------------------------------------

@dataclass
class SwitchOutcome:
    ok: bool
    active_version: str
    previous_version: str | None
    requested_version: str | None
    error_code: str | None = None
    error: str | None = None
    summary: dict[str, Any] | None = None


class CalibrationRegistry:
    """In-process registry of calibration versions and their active pointer.

    The switch is validated with a dry-run fit before the pointer changes.
    A failed or unknown switch returns ``ok=False`` and leaves the previous
    active version in place.  ``run_edition`` keys successful calibrations by
    ``(version, rows hash, parameters hash)``; rerunning the same inputs
    returns the existing edition with ``created=False`` and never registers a
    new effective version.
    """

    def __init__(self, active_version: str = DEFAULT_CALIBRATION):
        if active_version not in VERSION_INFO:
            raise CalibrationError("unknown_calibration_version", active_version)
        self._active = active_version
        self._editions: dict[str, dict[str, Any]] = {}
        self.switch_log: list[dict[str, Any]] = []

    @property
    def active_version(self) -> str:
        return self._active

    def list_versions(self) -> list[dict[str, Any]]:
        return [
            {**info, "active": slug == self._active}
            for slug, info in VERSION_INFO.items()
        ]

    def edition_key(self, rows: list[dict[str, Any]], params: Any, version: str) -> str:
        return canonical_rows_hash(rows, params, version)

    def fit(self, rows: list[dict[str, Any]], params: Any = None,
            version: str | None = None) -> CalibrationFit:
        return fit_calibration(rows, params, version)

    def switch(self, version: str, rows: list[dict[str, Any]] | None = None,
               params: Any = None) -> SwitchOutcome:
        previous = self._active
        if version not in VERSION_INFO:
            outcome = SwitchOutcome(False, previous, previous, version,
                                   "unknown_calibration_version",
                                   f"Unknown calibration version: {version}.")
            self.switch_log.append({"from": previous, "to": version, "ok": False,
                                    "code": outcome.error_code})
            return outcome
        summary = None
        if rows is not None:
            try:
                fit = fit_calibration(rows, params, version)
                summary = {
                    "delivered_zones": [z.seat_zone for z in fit.zones if z.delivered],
                    "review_zones": [z.seat_zone for z in fit.zones if not z.delivered],
                    "rear_steepening_preserved": (fit.rear_steepening or {}).get(
                        "difference_preserved"),
                }
            except (CalibrationError, ValueError, ArithmeticError) as exc:
                code = getattr(exc, "code", "calibration_fit_failed")
                detail = getattr(exc, "detail", str(exc))
                outcome = SwitchOutcome(False, previous, previous, version,
                                        code, detail)
                self.switch_log.append({"from": previous, "to": version, "ok": False,
                                        "code": code, "detail": detail})
                return outcome
        self._active = version
        self.switch_log.append({"from": previous, "to": version, "ok": True})
        return SwitchOutcome(True, version, previous, version, summary=summary)

    def run_edition(self, rows: list[dict[str, Any]], params: Any = None,
                     version: str | None = None) -> tuple[CalibrationFit, bool, str]:
        options = _coerce_options(params, version)
        slug = options["version"]
        key = self.edition_key(rows, params, slug)
        existing = self._editions.get(key)
        if existing is not None:
            return existing["fit"], False, key
        fit = fit_calibration(rows, params, slug)
        self._editions[key] = {"edition_id": key[:16], "key": key,
                               "version": slug, "fit": fit}
        return fit, True, key

    def edition_count(self) -> int:
        return len(self._editions)


#: Process-wide registry used by the API/service layer.  Tests may construct
#: their own :class:`CalibrationRegistry` for isolation.
registry = CalibrationRegistry()
