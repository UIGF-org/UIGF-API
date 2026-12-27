from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from api_config import ACCEPTED_LANGUAGES


# ------------------------------------------------------------------------
# Pydantic Schemas for Requests/Responses
# ------------------------------------------------------------------------
class TranslateRequest(BaseModel):
    type: Literal["reverse", "normal"] = Field(
        description="查询方向。reverse 用 item_id 查名称，normal 用 item_name 查 ID。",
        examples=["reverse"],
    )
    lang: Literal[*ACCEPTED_LANGUAGES] = Field(
        description="语言代码，可使用短代码或对应的区域代码。",
        examples=["chs"],
    )
    game: Literal["genshin", "starrail", "zzz", "ugc", "genshinfull"] = Field(
        description="数据包名称。genshinfull 会在请求时合并 genshin 和 ugc。",
        examples=["genshin"],
    )
    item_name: Optional[str] = Field(
        default=None,
        description="normal 查询使用的名称。批量查询时传入 JSON 数组字符串。",
        examples=["神里绫华", '["神里绫华", "胡桃"]'],
    )
    item_id: Optional[str] = Field(
        default=None,
        description="reverse 查询使用的条目 ID。批量查询时传入 JSON 数组字符串。",
        examples=["10000002", '["10000002", "10000046"]'],
    )


class TranslateResponse(BaseModel):
    item_id: Optional[Any] = Field(
        default=None,
        description="匹配到的条目 ID。单条请求返回一个值，批量请求返回数组。",
    )
    item_name: Optional[Any] = Field(
        default=None,
        description="匹配到的本地化名称。单条请求返回一个字符串，批量请求返回数组。",
    )

    @field_validator("item_name", mode="before")
    def process_item_name(cls, value):
        if value is not None and isinstance(value, str):
            return value.replace("\\'", "'")
        return value


class IdentifyMatch(BaseModel):
    item_id: Any = Field(description="命中的条目 ID。")
    matched_langs: list[str] = Field(
        description="与查询文本完全匹配的语言代码。"
    )


class IdentifyResponse(BaseModel):
    count: int = Field(description="命中的条目数量。")
    matched: list[IdentifyMatch] = Field(description="命中的条目列表。")
