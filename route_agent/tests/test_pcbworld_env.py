"""PCBWorld install-name contract. These tests do not install Conda or build KiCad."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.pcbworld_env import environment_name


class PCBWorldEnvTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        setup = self.root / "tools/setup/setup_all.sh"
        setup.parent.mkdir(parents=True)
        setup.touch()
        self.manifest = self.root / "environment.yml"
        self.manifest.write_text("name: pcbworld-core\n")
        (self.root / "environment.macos.yml").write_text("name: pcbworld-core\n")

    def test_split(self):
        for platform in ("linux", "darwin"):
            for p in ("core", "dev", "figures", "baselines", "rl", "hosted", "gpu", "full"):
                with self.subTest(platform=platform, profile=p):
                    if platform == "darwin" and p == "gpu":
                        with self.assertRaisesRegex(ValueError, "requires Linux"):
                            environment_name(self.root, platform, p)
                        continue
                    expected = "pcbworld" if p == "full" else f"pcbworld-{p}"
                    self.assertEqual(environment_name(self.root, platform, p), expected)
            self.assertEqual(environment_name(self.root, platform), "pcbworld-core")

    def test_legacy_and_override(self):
        self.manifest.write_text("name: pcbworld\n")
        self.assertEqual(environment_name(self.root, "linux"), "pcbworld")
        self.assertEqual(environment_name(self.root, "linux", "full", "custom"), "custom")
        with self.assertRaisesRegex(ValueError, "no split profiles"):
            environment_name(self.root, "linux", "rl", "custom")
        self.assertEqual(environment_name(self.root, "darwin", "rl", "custom"), "custom")

    def test_unknown_missing_ambiguous(self):
        with self.assertRaisesRegex(ValueError, "unknown PCBWORLD_PROFILE"):
            environment_name(self.root, "linux", "bogus")
        for contents in ("", "  name: pcbworld\n", "name: other\n", "name: pcbworld\nname: pcbworld-core\n"):
            with self.subTest(contents=contents):
                self.manifest.write_text(contents)
                with self.assertRaises(ValueError):
                    environment_name(self.root, "linux")
        self.manifest.unlink()
        with self.assertRaises(FileNotFoundError):
            environment_name(self.root, "linux")
        with self.assertRaisesRegex(ValueError, "installer"):
            environment_name(self.root / "absent", "linux")

    @unittest.skipUnless(sys.platform in ("linux", "darwin"), "POSIX-only upstream installers")
    def test_command_ignores_unrelated_active_env(self):
        script = Path(__file__).resolve().parents[2] / "scripts/pcbworld_env.py"
        result = subprocess.run([sys.executable, str(script), str(self.root)], check=True, text=True,
                                capture_output=True, env={"CONDA_DEFAULT_ENV": "other", "PCBWORLD_PROFILE": "rl",
                                                          "PCBWORLD_ENV": "chosen"})
        self.assertEqual(result.stdout, "chosen\n")
