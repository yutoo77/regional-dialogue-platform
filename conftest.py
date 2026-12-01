"""Keep frozen pilot tests on their original contract as product models evolve."""
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def historical_cli_contract_only(request):
    # The preserved test sources cannot be changed to import a new application
    # contract. Apply the explicit read-only adapter only while these tests run.
    folder = Path(__file__).resolve().parent / "evaluation" / "codex_cli" / "tests"
    if Path(str(request.node.path)).is_relative_to(folder):
        from evaluation.compatibility import codex_v1_contract
        with codex_v1_contract():
            yield
    else:
        yield
