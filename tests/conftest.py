import hashlib
import io
import zipfile
from pathlib import Path
from urllib.request import urlopen

import pytest

SAMPLES_DIR = Path(__file__).parent / "data"
SAMPLES_URL = "https://downloads.sourceforge.net/project/matroska/test_files/matroska_test_w1_1.zip"
SAMPLES_SHA256 = "d86f96e165e695e6cf5324ebca184f2df723872f02965b565820d265b53004eb"


@pytest.fixture(scope="session")
def samples():
    """Directory of the official Matroska test files, downloaded on first use"""
    names = [f"test{i}.mkv" for i in range(1, 9)]
    if not all((SAMPLES_DIR / name).exists() for name in names):
        with urlopen(SAMPLES_URL, timeout=60) as response:
            archive = response.read()
        assert hashlib.sha256(archive).hexdigest() == SAMPLES_SHA256
        with zipfile.ZipFile(io.BytesIO(archive)) as f:
            f.extractall(SAMPLES_DIR, names)
    return SAMPLES_DIR
