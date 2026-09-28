import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.helpers import make_samples  # noqa: E402


@pytest.fixture(scope="session")
def samples(tmp_path_factory) -> dict:
    return make_samples(str(tmp_path_factory.mktemp("samples")))
