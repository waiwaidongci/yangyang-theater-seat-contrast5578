"""Calibration version catalogue and safe version switching."""
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from src.enums import Role
from src.principal import current_user, require
from src.schemas.calibration import (
    CalibrationState,
    CalibrationSwitchInput,
    CalibrationSwitchResult,
    CalibrationVersionItem,
)
from src.services import calibration as calibration_service

router = APIRouter(prefix="/calibration", tags=["Calibration versions"])


@router.get("/versions", response_model=list[CalibrationVersionItem])
def list_versions(_user=Depends(current_user)):
    return calibration_service.state_view()["versions"]


@router.get("/state", response_model=CalibrationState)
def state(_user=Depends(current_user)):
    return calibration_service.state_view()


@router.post("/switch", response_model=CalibrationSwitchResult)
def switch_version(
    data: CalibrationSwitchInput,
    user=Depends(require(Role.ANALYST)),
):
    """Dry-run the candidate on an optional batch, then move the active pointer.

    A failed validation records ``ok=false`` and leaves the previous version
    active; the response carries ``ok=false`` style errors via the standard
    problem envelope (HTTP 422) while the old pointer is retained.
    """
    return calibration_service.switch(data, user["id"])


@router.get("/switches")
def switch_ledger(
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    _user=Depends(require(Role.REVIEWER)),
):
    return calibration_service.switches_view(limit)
