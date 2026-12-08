import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIXTURES = ROOT / "tests" / "fixtures"


@pytest.fixture
def fixture():
    return lambda name: json.loads((FIXTURES / name).read_text())


@pytest.fixture(scope="session")
def data():
    from agent.mcdata import game_data
    return game_data()
