"""core.config: defaults, agentos.json merge, env overrides, root discovery. Offline, temp dirs only."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core import config  # noqa: E402

ENV_KEYS = ("AGENTOS_ROOT", "AGENTOS_CONFIG", "AGENTOS_PACK", "AGENTOS_PACK_DIR",
            "AGENTOS_STATE_DIR", "AGENTOS_RUNNER")


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentos-config-test-")).resolve()
        self._env = {k: os.environ.pop(k, None) for k in ENV_KEYS}

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_cfg(self, data):
        (self.tmp / "agentos.json").write_text(json.dumps(data))

    def test_defaults_without_config_file(self):
        cfg = config.load(self.tmp)
        self.assertEqual(cfg.pack, "example")
        self.assertEqual(cfg.runner, "auto")
        self.assertEqual(cfg.state_dir, self.tmp / ".agentos")
        self.assertEqual(cfg.pack_dir, self.tmp / "packs" / "example")
        self.assertEqual(cfg.raw["resource_hold"]["max_running_total"], 4)

    def test_file_values_override_defaults(self):
        self.write_cfg({"pack": "mine", "runner": "mock", "state_dir": "st"})
        cfg = config.load(self.tmp)
        self.assertEqual((cfg.pack, cfg.runner), ("mine", "mock"))
        self.assertEqual(cfg.state_dir, self.tmp / "st")

    def test_resource_hold_merges_instead_of_replacing(self):
        self.write_cfg({"resource_hold": {"max_load": 3}})
        hold = config.load(self.tmp).raw["resource_hold"]
        self.assertEqual(hold["max_load"], 3)
        self.assertEqual(hold["min_free_disk_gb"], 50)
        self.assertEqual(hold["pressure_hold_level"], 2)

    def test_non_dict_resource_hold_replaces_wholesale(self):
        self.write_cfg({"resource_hold": None})
        self.assertIsNone(config.load(self.tmp).raw["resource_hold"])

    def test_load_does_not_mutate_module_defaults(self):
        self.write_cfg({"resource_hold": {"max_load": 1}, "pack": "other"})
        config.load(self.tmp)
        self.assertEqual(config.DEFAULTS["resource_hold"]["max_load"], 12)
        self.assertEqual(config.DEFAULTS["pack"], "example")

    def test_env_overrides_file(self):
        self.write_cfg({"pack": "mine", "runner": "mock", "state_dir": "st"})
        abs_state = self.tmp / "elsewhere"
        os.environ.update(AGENTOS_PACK="envpack", AGENTOS_RUNNER="codex",
                          AGENTOS_STATE_DIR=str(abs_state))
        cfg = config.load(self.tmp)
        self.assertEqual((cfg.pack, cfg.runner), ("envpack", "codex"))
        self.assertEqual(cfg.state_dir, abs_state)

    def test_relative_env_state_dir_resolves_under_root(self):
        os.environ["AGENTOS_STATE_DIR"] = "relstate"
        self.assertEqual(config.load(self.tmp).state_dir, self.tmp / "relstate")

    def test_agentos_config_env_points_at_another_file(self):
        other = self.tmp / "other.json"
        other.write_text(json.dumps({"pack": "viaenv"}))
        self.write_cfg({"pack": "ignored"})
        os.environ["AGENTOS_CONFIG"] = str(other)
        self.assertEqual(config.load(self.tmp).pack, "viaenv")

    def test_missing_agentos_config_target_falls_back_to_defaults(self):
        os.environ["AGENTOS_CONFIG"] = str(self.tmp / "nope.json")
        self.assertEqual(config.load(self.tmp).pack, "example")

    def test_malformed_config_raises(self):
        (self.tmp / "agentos.json").write_text("{not json")
        with self.assertRaises(json.JSONDecodeError):
            config.load(self.tmp)

    def test_pack_dir_env_override(self):
        cfg = config.load(self.tmp)
        os.environ["AGENTOS_PACK_DIR"] = str(self.tmp / "custom-pack")
        self.assertEqual(cfg.pack_dir, self.tmp / "custom-pack")

    def test_find_root_prefers_env(self):
        os.environ["AGENTOS_ROOT"] = str(self.tmp)
        self.assertEqual(config.find_root(Path("/")), self.tmp)

    def test_find_root_walks_up_to_agentos_json(self):
        (self.tmp / "agentos.json").write_text("{}")
        deep = self.tmp / "a" / "b"
        deep.mkdir(parents=True)
        self.assertEqual(config.find_root(deep), self.tmp)

    def test_find_root_walks_up_to_core_package(self):
        (self.tmp / "core").mkdir()
        (self.tmp / "core" / "__init__.py").write_text("")
        deep = self.tmp / "x"
        deep.mkdir()
        self.assertEqual(config.find_root(deep), self.tmp)


if __name__ == "__main__":
    unittest.main()
