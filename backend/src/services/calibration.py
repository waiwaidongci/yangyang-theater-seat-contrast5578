"""Calibration version listing and atomic switch service.

The switch rule mirrors the domain registry: the candidate version is dry-run
fitted against the optional batch before the active pointer is moved.  A
validation failure is written to the switch ledger as ``ok=false`` and the
previous active version remains the pointer.  Successful switches are recorded
with the delivered/review zone summary for the handoff audit trail.
"""
import logging

from src.database import pool
from src.domain import calibration as domain
from src.domain.contract import Parameters
from src.errors import Problem
from src.models import audit, calibration as state_model, datasets

logger = logging.getLogger(__name__)


def _versions_view(active_version: str) -> list[dict]:
    return [
        {
            "slug": info["slug"],
            "label": info["label"],
            "chosen": bool(info["chosen"]),
            "active": info["slug"] == active_version,
            "summary": info["summary"],
            "rear_steepening": info["rear_steepening"],
            "sparse_amplification": info["sparse_amplification"],
        }
        for info in domain.VERSION_INFO.values()
    ]


def state_view():
    with pool.connection() as conn:
        state = state_model.get_state(conn)
        active = state["active_version"] if state else domain.DEFAULT_CALIBRATION
        updated_at = state["updated_at"] if state else None
    return {"active_version": active, "versions": _versions_view(active), "updated_at": updated_at}


def switches_view(limit: int = 20):
    with pool.connection() as conn:
        return state_model.recent_switches(conn, limit=limit)


def _dry_run(version: str, dataset_id):
    """Validate the candidate on the supplied batch; return the fit summary."""
    if dataset_id is None:
        return None
    with pool.connection() as conn:
        dataset = datasets.retrieve(conn, dataset_id)
    if dataset is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    try:
        fit = domain.fit_calibration(dataset["rows"], Parameters(calibration_version=version))
    except domain.CalibrationError as error:
        raise Problem(422, "calibration_switch_failed", error.detail) from None
    except ValueError as error:
        raise Problem(422, "calibration_switch_failed", str(error)[:300]) from None
    return {
        "delivered_zones": [z.seat_zone for z in fit.zones if z.delivered],
        "review_zones": [
            {"seat_zone": z.seat_zone, "reasons": z.reasons,
             "reason_texts": [domain.REASON_TEXT.get(code, code) for code in z.reasons]}
            for z in fit.zones if not z.delivered
        ],
    }


def switch(data, actor_id):
    requested = data.version
    with pool.connection() as conn:
        current = state_model.get_state(conn)
    previous = current["active_version"] if current else domain.DEFAULT_CALIBRATION

    try:
        summary = _dry_run(requested, data.dataset_id)
    except Problem as exc:
        # Persist the failed attempt; the pointer and the old version stay put.
        record_failed_switch(requested, previous, exc.code, exc.detail, actor_id)
        raise

    with pool.connection() as conn:
        if previous == requested:
            # Idempotent switch: keep the pointer and record the no-op request.
            row = state_model.record_switch(
                conn, from_version=previous, to_version=requested, ok=True,
                reason_code="already_active",
                detail="Requested version is already active; pointer unchanged.",
                delivered_zones=summary["delivered_zones"] if summary else None,
                review_zones=summary["review_zones"] if summary else None,
                actor_id=actor_id,
            )
            audit.record(conn, actor_id, "calibration.switch", requested,
                          {"already_active": True})
            domain.registry.switch(requested)
            return _result(row, previous, requested, summary)

        # Validation already succeeded above; move the pointer atomically.
        state_model.set_active(conn, requested)
        row = state_model.record_switch(
            conn, from_version=previous, to_version=requested, ok=True,
            delivered_zones=summary["delivered_zones"] if summary else None,
            review_zones=summary["review_zones"] if summary else None, actor_id=actor_id,
        )
        audit.record(conn, actor_id, "calibration.switched", requested,
                     {"from": previous, "dataset_id": str(data.dataset_id) if data.dataset_id else None})

    # Keep the API process's in-process registry consistent with the DB pointer.
    domain.registry.switch(requested)
    return _result(row, previous, requested, summary)


def record_failed_switch(requested: str, previous: str, code: str, detail: str, actor_id):
    """Persist a failed switch without moving the active pointer."""
    with pool.connection() as conn:
        row = state_model.record_switch(
            conn, from_version=previous, to_version=requested, ok=False,
            reason_code=code, detail=detail[:600], actor_id=actor_id,
        )
        audit.record(conn, actor_id, "calibration.switch_failed", requested,
                     {"code": code, "detail": detail[:300], "kept_active": previous})
    logger.warning("Calibration switch to %s failed (%s); kept %s", requested, code, previous)
    return row


def _result(row, previous, requested, summary):
    return {
        "ok": bool(row["ok"]),
        "previous_version": previous,
        "active_version": requested if row["ok"] else previous,
        "requested_version": requested,
        "reason_code": row["reason_code"],
        "detail": row["detail"],
        "delivered_zones": (summary or {}).get("delivered_zones", []),
        "review_zones": (summary or {}).get("review_zones", []),
        "switch_id": row["id"],
        "created_at": row["created_at"],
    }
