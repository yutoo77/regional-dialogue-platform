"""Explicit, read-only V1 contract for the preserved Codex pilot tooling.

The historical core and saved outputs stay byte-for-byte unchanged. This adapter
does not reinterpret their results as current product observations. A fresh
process can use ``python -m evaluation.compatibility plan|verify|report ...``;
new generation and preparation are deliberately unavailable through this route.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Literal
import sys

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Evidence(StrictModel):
    message_id: str
    quote: str = Field(min_length=1, max_length=8000)


class ConfirmationPoint(StrictModel):
    kind: Literal["location", "contradiction", "detail", "classification", "uncertainty"]
    question: str = Field(min_length=1, max_length=1000)
    evidence: list[Evidence] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def nonblank_question(self):
        if not self.question.strip():
            raise ValueError("確認事項は空白だけにはできません")
        return self


Value = StrictStr | StrictInt | StrictFloat | StrictBool


class CandidateProposal(StrictModel):
    item_id: str
    category: str = Field(min_length=1, max_length=100)
    value: Value
    summary: str = Field(min_length=1, max_length=2000)
    location: str | None = Field(default=None, max_length=500)
    sentiment: Literal["positive", "negative", "neutral", "mixed"] = "neutral"
    evidence: list[Evidence] = Field(min_length=1, max_length=20)
    needs_confirmation: bool = True
    suggested_category: str | None = Field(default=None, max_length=100)
    confirmation_points: list[ConfirmationPoint] = Field(default_factory=list, max_length=20)


class Extraction(StrictModel):
    candidates: list[CandidateProposal] = Field(max_length=100)
    warnings: list[str] = Field(default_factory=list, max_length=100)


@contextmanager
def codex_v1_contract():
    """Bind only the historical module, in a dedicated single-threaded operation.

    Current application models/providers are never replaced. The binding is
    restored even when validation fails. It is not an automatic migration.
    """
    from evaluation.codex_cli import core
    current = core.Extraction
    core.Extraction = Extraction
    try:
        yield core
    finally:
        core.Extraction = current


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in {"plan", "verify", "report"}:
        print("旧CLI契約の履歴参照専用です。plan / verify / report を指定してください。生成・再準備は実行しません。", file=sys.stderr)
        return 2
    with codex_v1_contract():
        from evaluation.codex_cli.cli import main as historical_main
        return historical_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
