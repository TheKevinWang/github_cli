"""Repository identification and common settings results."""

import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from .accounts import USERNAME
from .errors import fail


@dataclass(frozen=True)
class RepositorySettingsResult:
    repository: str
    operation: str
    changed: bool
    values: dict[str, Any]


def repository_name(value: str) -> str:
    owner, separator, repo = value.partition("/")
    if (
        not separator
        or not USERNAME.fullmatch(owner)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", repo)
        or repo in (".", "..")
    ):
        raise fail("INVALID_INPUT", "Provide a repository as OWNER/REPOSITORY.")
    return value


class RepositoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repository: str

    @field_validator("repository")
    @classmethod
    def validate_repository(cls, value: str) -> str:
        return repository_name(value)
