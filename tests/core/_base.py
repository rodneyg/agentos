import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core import config  # noqa: E402
from core.pack import load_pack  # noqa: E402


class CoreCase(unittest.TestCase):
    """Each test gets a throwaway root with core/ and the example pack, and no other files."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentos-core-test-"))
        shutil.copytree(ROOT / "packs" / "example", self.tmp / "packs" / "example")
        self._env = {k: os.environ.get(k) for k in ("AGENTOS_ROOT", "AGENTOS_RUNNER", "AGENTOS_FAKE_SWAP_MB",
                                                     "AGENTOS_PACK_DIR", "AGENTOS_STATE_DIR", "AGENTOS_PACK",
                                                     "AGENTOS_CONFIG", "AGENTOS_FAKE_PRESSURE",
                                                     "AGENTOS_FAKE_LOAD", "AGENTOS_FAKE_DISK_GB",
                                                     "AGENTOS_FAKE_RAM_MB", "AGENTOS_FAKE_SWAP_FREE_MB",
                                                     "AGENTOS_FAKE_SWAP_TOTAL_MB",
                                                     "AGENTOS_IGNORE_RESOURCE_HOLD")}
        for k in self._env:
            os.environ.pop(k, None)
        os.environ["AGENTOS_ROOT"] = str(self.tmp)
        os.environ["AGENTOS_RUNNER"] = "mock"
        os.environ["AGENTOS_FAKE_SWAP_MB"] = "0"
        os.environ["AGENTOS_FAKE_PRESSURE"] = "normal"
        os.environ["AGENTOS_FAKE_LOAD"] = "1"
        os.environ["AGENTOS_FAKE_DISK_GB"] = "200"
        self.cfg = config.load(self.tmp)
        self.pack = load_pack(self.cfg.pack_dir)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)
