"""Pydantic 请求与响应模型（/docs 中展示的字段说明）。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------- 批次 ----------
class BatchCreate(BaseModel):
    batch_no: str = Field(..., min_length=1, max_length=64, description="批次号，批次内唯一")
    note: str | None = Field(None, description="备注")

    @field_validator("batch_no")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("批次号不能为空")
        return value


class BatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_no: str
    note: str | None
    state_version: int = Field(..., description="当前已入账状态版本，随每次成套/排除递增")
    created_at: str


# ---------- 壶身 ----------
class BodyCreate(BaseModel):
    piece_no: str = Field(..., min_length=1, max_length=64, description="壶身件号，批次内唯一")
    min_caliber: float = Field(..., gt=0, description="可接受的最小盖口径（含）")
    max_caliber: float = Field(..., gt=0, description="可接受的最大盖口径（含）")

    @field_validator("piece_no")
    @classmethod
    def _strip_piece(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("件号不能为空")
        return value


class BodyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    piece_no: str
    min_caliber: float
    max_caliber: float
    is_matched: bool = Field(..., description="是否已成套")
    matched_lid_piece_no: str | None = Field(None, description="已成套时配对的盖件号")
    status: str = Field(
        ..., description="active=在用余件/成套件；scrapped=已报损（不再参与配盖）"
    )
    scrap_id: int | None = Field(None, description="已报损时对应的报损回执号")


# ---------- 盖 ----------
class LidCreate(BaseModel):
    piece_no: str = Field(..., min_length=1, max_length=64, description="盖件号，批次内唯一")
    caliber: float = Field(..., gt=0, description="实测口径")

    @field_validator("piece_no")
    @classmethod
    def _strip_piece(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("件号不能为空")
        return value


class LidOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    piece_no: str
    caliber: float
    is_matched: bool = Field(..., description="是否已成套")
    matched_body_piece_no: str | None = Field(None, description="已成套时配对的壶身件号")
    status: str = Field(
        ..., description="active=在用余件/成套件；scrapped=已报损（不再参与配盖）"
    )
    scrap_id: int | None = Field(None, description="已报损时对应的报损回执号")


# ---------- 配盖查询 ----------
class PairOut(BaseModel):
    body_piece_no: str
    lid_piece_no: str
    body_caliber_range: str = Field(..., description="壶身可接受口径范围，如 8.0~9.0")
    lid_caliber: float


class MatchingResultOut(BaseModel):
    batch_no: str
    state_version: int
    total_bodies: int
    total_lids: int
    free_bodies: int = Field(..., description="尚未成套且未报损的壶身数")
    free_lids: int = Field(..., description="尚未成套且未报损的盖数")
    scrapped_bodies: int = Field(..., description="已报损壶身数（配盖建议跳过）")
    scrapped_lids: int = Field(..., description="已报损盖数（配盖建议跳过）")
    max_sets: int = Field(..., description="余件能配出的最多套数（不含报损件）")
    pairs: list[PairOut] = Field(..., description="达到最多套数的一种最优配对")
    matched_sets: list[PairOut] = Field(..., description="已经登记成套的配对")
    exclusion_count: int = Field(..., description="已排除配对累计数")


# ---------- 试配登记 ----------
class AttemptCreate(BaseModel):
    body_piece_no: str = Field(..., min_length=1, description="试配壶身件号")
    lid_piece_no: str = Field(..., min_length=1, description="试配盖件号")
    fit_ok: bool = Field(
        ...,
        description="师傅实测结果：true=试合，false=试不合（排除这一对，两件仍可各自另配）",
    )
    expected_version: int | None = Field(
        None,
        description="旧单回报时携带的查询版本；服务端始终按最新已入账状态判定，仅比对版本是否过期",
    )

    @field_validator("body_piece_no", "lid_piece_no")
    @classmethod
    def _strip_piece(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("件号不能为空")
        return value


class AttemptOut(BaseModel):
    id: int
    batch_no: str
    body_piece_no: str
    lid_piece_no: str
    fit_ok: bool
    outcome: str = Field(
        ...,
        description="matched=登记成套；excluded=已排除；rejected=拒绝（保留原记录，未改动任何件）"
    )
    reason_code: str | None
    reason: str | None
    expected_version: int | None
    observed_version: int = Field(..., description="判定时依据的最新已入账版本")
    version_stale: bool = Field(..., description="回报版本是否落后于最新已入账版本")
    max_sets_before: int | None
    max_sets_if_done: int | None
    created_at: str


# ---------- 成套件报损 ----------
class ScrapCreate(BaseModel):
    reference_attempt_id: int = Field(
        ..., description="该件曾经配成成套的试配回执号（attempts 流水 id），用于按回执找实物"
    )
    piece_kind: str = Field(
        ...,
        description="报损件类型：body=壶身，lid=盖",
        pattern="^(body|lid)$",
    )
    expected_version: int | None = Field(
        None,
        description="可选：师傅查看状态时的版本号；服务端始终按最新已入账状态判定",
    )


class ScrapOut(BaseModel):
    id: int = Field(..., description="报损回执号")
    batch_no: str
    piece_kind: str = Field(..., description="body=壶身，lid=盖")
    piece_no: str = Field(..., description="实际报损的件号（按回执定位得到）")
    reference_attempt_id: int = Field(..., description="师傅填写的成套回执号")
    reference_body_piece_no: str
    reference_lid_piece_no: str
    set_was_broken: bool = Field(
        ..., description="报损时该件是否仍在成套中（true=拆开当前套并退回搭档）"
    )
    broken_set_attempt_id: int | None = Field(
        None, description="被拆开的当前成套对应的试配回执号（可能与参考回执不同）"
    )
    returned_piece: "ScrapReturnedPiece | None" = Field(
        ..., description="被退回余件的搭档；报损时本就没有搭档则为 null"
    )
    state_version: int = Field(..., description="报损入账后的状态版本")
    duplicate: bool = Field(
        ..., description="true=该件此前已报损，本回执仅复述首次处置结果，未再改动状态"
    )
    created_at: str


class ScrapReturnedPiece(BaseModel):
    piece_kind: str
    piece_no: str


class ScrapListOut(ScrapOut):
    """列表项与单条回执结构一致。"""


# ---------- 错误 ----------
class ErrorOut(BaseModel):
    detail: object
    reason_code: str | None = None
    state_version: int | None = None
    receipt: "AttemptOut | None" = Field(
        None, description="试配被拒绝时的完整回报回执（审计记录已入账）"
    )
    scrap_receipt: "ScrapOut | None" = Field(
        None, description="重复报损被拒绝时，首次报损的完整处置回执"
    )
