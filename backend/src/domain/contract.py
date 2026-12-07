"""Input contract for 巡演座位分区对比."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-theater-seat-contrast'
TITLE = '巡演座位分区对比'
METHOD = 'Helmert 对比编码 + 混响斜率部分池化'
TEAM = '巡演团队的三人声场联调组'
WORKFLOW = '卸车后按座区登记语音清晰度，前沿、中场、后沿和侧楼层各有缺席测点。原表以任意基准区比较，基线一换差值命名就错，房间衰减对后区的作用又被主效应掩盖。'
DOWNSTREAM = '交接 Helmert 座区对比、混响交互项、各区与前序座区的平均差、单区误差线交付结论和稀疏测点复核名单。'
RESOURCE = 'seat-speech-probes'
SAMPLE_FILE = 'tour-venue-speech-v25.csv'
NEXT_STOP_SAMPLE_FILE = 'tour-venue-next-stop-sparse.csv'
MIN_ROWS = 35

PRIMARY_OUTPUT = 'zone_mean_gap_db'

#: 校准版本：统一斜率稳但抹平后区变陡；独立斜率保留差异但被少量散点放大；
#: 选定版用信息加权部分池化在两者之间取可交接的折中。
CALIBRATION_POOLED = 'pooled_rear_slope'
CALIBRATION_UNIFIED = 'unified_common_slope'
CALIBRATION_SEPARATE = 'separate_zone_slopes'
CALIBRATION_LEGACY = 'legacy_helmert_ridge'
CALIBRATION_VERSIONS = (
    CALIBRATION_POOLED,
    CALIBRATION_UNIFIED,
    CALIBRATION_SEPARATE,
    CALIBRATION_LEGACY,
)
DEFAULT_CALIBRATION = CALIBRATION_POOLED
CALIBRATION_VERSION_KIND = Literal[
    'pooled_rear_slope',
    'unified_common_slope',
    'separate_zone_slopes',
    'legacy_helmert_ridge',
]


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    seat_zone: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    decay_s: float = Field(ge=0.1, le=8)
    clarity_db: float = Field(ge=-30, le=40)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    minimum_zone_size: int = Field(8, ge=3, le=30)
    #: 本批次选用的校准版本；默认即交接选定的部分池化版。
    calibration_version: CALIBRATION_VERSION_KIND = DEFAULT_CALIBRATION
    #: 单区误差线置信水平（t 分位数），误差半宽超过 max_zone_error_db 的座区不交付。
    error_bar_confidence: float = Field(0.95, ge=0.8, le=0.999)
    max_zone_error_db: float = Field(1.0, ge=0.1, le=5.0)
    #: 座区间混响斜率差异的先验尺度（dB/s）；核心区估不出异质性时作为收缩先验。
    slope_prior_sd: float = Field(0.5, ge=0.05, le=2.0)
    #: 交接就绪至少需要通过单区误差线的座区数（后区急交接时核心三区应达标）。
    min_delivered_zones: int = Field(3, ge=1, le=4)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
