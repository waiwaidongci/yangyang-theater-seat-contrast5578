from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CalibrationSwitchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: Literal[
        "pooled_rear_slope",
        "unified_common_slope",
        "separate_zone_slopes",
        "legacy_helmert_ridge",
    ]
    #: Optional batch used to dry-run the candidate before moving the pointer.
    #: When omitted the version is accepted as a registered, code-valid variant.
    dataset_id: UUID | None = None


class CalibrationVersionItem(BaseModel):
    slug: str
    label: str
    chosen: bool
    active: bool
    summary: str
    rear_steepening: str
    sparse_amplification: str


class CalibrationState(BaseModel):
    active_version: str
    versions: list[CalibrationVersionItem]
    updated_at: datetime | None = None


class CalibrationSwitchResult(BaseModel):
    ok: bool
    previous_version: str | None
    active_version: str
    requested_version: str
    reason_code: str | None = None
    detail: str | None = None
    delivered_zones: list[str] = Field(default_factory=list)
    review_zones: list[dict[str, Any]] = Field(default_factory=list)
    switch_id: int | None = None
    created_at: datetime | None = None
