"""Preserved pilot output is validated as V1, never migrated to product V3."""
import json
from pathlib import Path

from backend.app.models import Extraction as CurrentExtraction
from evaluation.compatibility import codex_v1_contract, main
from evaluation.codex_cli import core


def test_preserved_schema_and_outputs_match_v1_without_changing_live_model():
    folder=Path(__file__).resolve().parents[2]/"docs/evaluation/codex-cli/results/pilot-v2-first-run"
    schema=json.loads((folder/"output-schema.json").read_text(encoding="utf-8"))
    assert core.Extraction is CurrentExtraction
    with codex_v1_contract():
        assert core.strict_schema()==schema
        for case in ("T01","T02","T03"):
            body=(folder/f"{case}.output.json").read_bytes()
            value=json.loads(body)
            core.validate_strict_output(value)
            assert (folder/f"{case}.output.json").read_bytes()==body
            assert "attributes" not in core.Extraction.model_fields["candidates"].annotation.__args__[0].model_fields
    assert core.Extraction is CurrentExtraction
    assert "attributes" in CurrentExtraction.model_fields["candidates"].annotation.__args__[0].model_fields


def test_history_adapter_rejects_generation_and_preparation(capsys):
    for command in ("run","prepare","inspect"):
        assert main([command])==2
    assert "生成・再準備は実行しません" in capsys.readouterr().err
