from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


@pytest.fixture(autouse=True)
def isolated_directory():
    with TemporaryDirectory(dir=Path.cwd()) as work, pytest.MonkeyPatch.context() as patch:
        patch.chdir(work)
        yield


@pytest.fixture
def write_csv():
    def write(name, rows, header="timestamp,value"):
        path = Path(f"{name}.csv")
        path.write_text(f"{header}\n{rows}\n", encoding="utf-8")
        return path

    return write
