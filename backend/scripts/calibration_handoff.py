"""Produce the calibration handoff package for a seat-speech batch.

Runs the selected calibration version (default: information-pooled rear slope)
and prints the per-zone delivery table plus the review checklist.  Optionally
writes the full JSON report (same shape as a run report's handoff/calibration
blocks) with ``--out``.

Examples
--------
python scripts/calibration_handoff.py --built-in next-stop
python scripts/calibration_handoff.py --csv /path/to/tour-venue.csv --out handoff.json
python scripts/calibration_handoff.py --built-in demo --version unified_common_slope
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from src.domain import algorithm, decision  # noqa: E402
from src.domain.contract import (  # noqa: E402
    CALIBRATION_VERSIONS,
    DEFAULT_CALIBRATION,
    Parameters,
)
from src.domain.fixture import next_stop_rows, sample_rows  # noqa: E402


def load_csv(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for line, raw in enumerate(csv.DictReader(handle), start=2):
            try:
                rows.append({
                    "id": raw["id"].strip(),
                    "seat_zone": raw["seat_zone"].strip(),
                    "decay_s": float(raw["decay_s"]),
                    "clarity_db": float(raw["clarity_db"]),
                })
            except (KeyError, TypeError, ValueError) as error:
                raise SystemExit(f"CSV line {line} is invalid: {error}") from None
    if not rows:
        raise SystemExit("CSV contains no observations.")
    return rows


def build_rows(source: str, csv_path: Path | None) -> tuple[list[dict], str]:
    if source == "csv":
        if csv_path is None:
            raise SystemExit("--csv is required when --source csv.")
        return load_csv(csv_path), str(csv_path)
    if source == "demo":
        return sample_rows(), "built-in tour-venue-speech-v25 (seed 757)"
    return next_stop_rows(), "built-in tour-venue-next-stop-sparse (seed 17)"


def render_text(result: dict, handoff: dict, source_label: str) -> str:
    cal = result["calibration"]
    lines = [
        "=" * 96,
        f"校准交接包 | 数据来源: {source_label}",
        f"选定校准版本: {cal['version']} ({cal['version_label']})",
        f"版本内容哈希: {cal['spec_hash'][:16]}…  基准混响: {cal['baseline_decay_seconds']}s",
        f"公共混响斜率: {cal['common_slope_db_per_s']} dB/s | "
        f"残差 σ={cal['residual_sigma_db']} dB (df={cal['residual_df']}) | "
        f"误差线置信度 {cal['error_bar_confidence']}",
        "-" * 96,
        f"{'座区':<9}{'点数':>5}{'OLS斜率':>10}{'收缩k':>8}{'采用斜率':>10}"
        f"{'平均差dB':>10}{'95%误差线':>10}{'交付':>6}  原因",
    ]
    for zone in cal["zones"]:
        k = zone["slope_shrinkage"]
        eb = zone["delivery_error_bar_db"]
        reasons = "；".join(zone["reason_texts"]) if zone["reasons"] else "达到单区误差线，交付"
        lines.append(
            f"{zone['seat_zone']:<9}{zone['sample_count']:>5}"
            f"{(zone['ols_slope_db_per_s'] if zone['ols_slope_db_per_s'] is not None else float('nan')):>10.3f}"
            f"{(k if k is not None else float('nan')):>8.2f}"
            f"{(zone['effective_slope_db_per_s'] if zone['effective_slope_db_per_s'] is not None else float('nan')):>10.3f}"
            f"{zone['zone_mean_gap_db']:>10.3f}"
            f"{(eb if eb is not None else float('nan')):>10.3f}"
            f"{('是' if zone['delivered'] else '否'):>6}  {reasons}"
        )
    rear = cal.get("rear_steepening")
    if rear:
        lines += [
            "-" * 96,
            "后区混响变陡差异:",
            f"  原始斜率偏差 {rear['raw_deviation_db_per_s']:+.3f} dB/s "
            f"(95% 误差半宽 {rear['raw_deviation_error_bar_db_per_s']})",
            f"  池化后偏差 {rear['pooled_deviation_db_per_s']:+.3f} dB/s "
            f"| 收缩保留率 k={rear['shrinkage_factor']:.2f} "
            f"| 差异保留: {'是' if rear['difference_preserved'] else '否'}",
            f"  说明: {rear['interpretation']}",
        ]
    lines += [
        "-" * 96,
        f"批次支持率 supported_zone_share={handoff['observed']:.2f} (旧门槛 >=0.8, eligible={handoff['eligible']})",
        f"单区误差线交接就绪: {handoff['zone_delivery']['handoff_ready']} "
        f"(交付 {len(handoff['delivered_zones'])}/{handoff['zone_delivery']['required_delivered_zone_count']} 个核心区)",
        f"交付座区: {', '.join(handoff['delivered_zones']) or '无'}",
        "复核清单（未达标座区及原因）:",
    ]
    if handoff["review_zones"]:
        for item in handoff["review_zones"]:
            lines.append(f"  - {item['seat_zone']} (n={item['sample_count']}): {'；'.join(item['reason_texts'])}")
    else:
        lines.append("  - 无")
    lines.append("=" * 96)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("built-in", "csv"), default="built-in")
    parser.add_argument("--built-in", choices=("next-stop", "demo"), default="next-stop",
                        help="Built-in batch when --source built-in (default: next-stop).")
    parser.add_argument("--csv", type=Path, default=None)
    parser.add_argument("--version", choices=CALIBRATION_VERSIONS, default=DEFAULT_CALIBRATION)
    parser.add_argument("--min-zone-size", type=int, default=8)
    parser.add_argument("--max-error-db", type=float, default=1.0)
    parser.add_argument("--confidence", type=float, default=0.95)
    parser.add_argument("--prior-sd", type=float, default=0.5)
    parser.add_argument("--min-delivered-zones", type=int, default=3)
    parser.add_argument("--out", type=Path, default=None, help="Write full JSON report here.")
    args = parser.parse_args(argv)

    source = "csv" if args.source == "csv" else args.built_in
    rows, label = build_rows(source, args.csv)
    params = Parameters(
        calibration_version=args.version,
        minimum_zone_size=args.min_zone_size,
        max_zone_error_db=args.max_error_db,
        error_bar_confidence=args.confidence,
        slope_prior_sd=args.prior_sd,
        min_delivered_zones=args.min_delivered_zones,
    )
    result = algorithm.evaluate(rows, params)
    handoff = decision.handoff(result, params)
    print(render_text(result, handoff, label))

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "source": label,
            "parameters": params.model_dump(),
            "metrics": result["metrics"],
            "calibration": result["calibration"],
            "handoff": handoff,
        }
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                            encoding="utf-8")
        print(f"\nJSON report written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
