"""Conversation memory keeps original provenance; it is never legal evidence."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, StrictInt, StrictStr, model_validator

from .contracts import Contract, Text

FactKey = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")]
MemoryValue = Annotated[Text, Field(max_length=2000)]


class OriginalRecord(Contract):
    message_id: UUID
    conversation_id: UUID
    role: Literal["user", "assistant"]
    payload: dict[str, JsonValue] = Field(repr=False)


class MemorySource(Contract):
    message_id: UUID
    role: Literal["user", "assistant"]
    path: tuple[StrictStr | StrictInt, ...] = Field(min_length=1, max_length=8)
    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)
    quote: Text = Field(max_length=2000, repr=False)

    @model_validator(mode="after")
    def exact_span(self) -> Self:
        if self.end - self.start != len(self.quote):
            raise ValueError("memory source length mismatch")
        if any(
            (isinstance(key, int) and key < 0)
            or (isinstance(key, str) and not 1 <= len(key) <= 128)
            for key in self.path
        ):
            raise ValueError("invalid memory source path")
        return self


class MemoryVersion(Contract):
    memory_id: UUID
    conversation_id: UUID
    fact_key: FactKey
    version: int = Field(ge=1, strict=True)
    supersedes_version: int | None = Field(default=None, ge=1, strict=True)
    kind: Literal["unconfirmed_information", "model_inference", "confirmed_fact"]
    status: Literal["unconfirmed", "confirmed", "retracted"]
    value: MemoryValue = Field(repr=False)
    source: MemorySource
    confirmed_by_message_id: UUID | None = None
    created_at: AwareDatetime

    @model_validator(mode="after")
    def confirmation_and_version(self) -> Self:
        if self.supersedes_version != (self.version - 1 if self.version > 1 else None):
            raise ValueError("memory version must follow its predecessor")
        if self.status in {"confirmed", "retracted"} and not self.confirmed_by_message_id:
            raise ValueError("explicit user confirmation is required")
        if self.status == "unconfirmed" and self.confirmed_by_message_id is not None:
            raise ValueError("unconfirmed information cannot claim user confirmation")
        if (self.kind == "confirmed_fact") != (
            self.status == "confirmed"
        ) and self.status != "retracted":
            raise ValueError("memory kind and confirmation state disagree")
        if self.kind == "model_inference" and self.source.role != "assistant":
            raise ValueError("model inference must retain its model source")
        if self.kind == "unconfirmed_information" and self.source.role != "user":
            raise ValueError("unconfirmed information must retain its user source")
        return self


def verify_original(memory: MemoryVersion, original: OriginalRecord) -> str:
    source = memory.source
    if (
        original.message_id != source.message_id
        or original.conversation_id != memory.conversation_id
        or original.role != source.role
    ):
        raise ValueError("memory source belongs to another record")
    value: JsonValue = original.payload
    try:
        for key in source.path:
            if isinstance(value, dict) and isinstance(key, str):
                value = value[key]
            elif isinstance(value, list) and isinstance(key, int):
                value = value[key]
            else:
                raise ValueError
        if not isinstance(value, str) or value[source.start : source.end] != source.quote:
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise ValueError("memory source does not match the original") from None

    return value
