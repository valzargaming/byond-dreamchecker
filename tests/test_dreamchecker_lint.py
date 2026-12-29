"""Unit tests for the standalone BYOND DreamChecker runner and ratchet."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import dreamchecker_lint as dc

LOG = (
    "\x1b[1mParsing game.dme...\x1b[0m\n"
    "\n"
    "code\\modules\\a.dm, line 12, column 5:\n"
    "error: if condition is always false\n"
    "\n"
    "code/modules/b.dm, line 3, column 66:\n"
    'warning: field access requires static type: "len"\n'
    "- add a type annotation\n"
    "\n"
    "code/modules/b.dm, line 40, column 1:\n"
    'warning: field access requires static type: "len"\n'
    "\n"
    "code/processes/_process.dm, line 401, column 9:\n"
    'error: bad keyword argument "e_src" to /world/proc/Error\n'
    "\n"
    "Found 4 diagnostics\n"
)


class ParseAndDetectTests(unittest.TestCase):
    def test_parse_strips_colour_normalises_paths_and_reads_total(self):
        diagnostics, total = dc.parse(LOG)
        self.assertEqual(total, 4)
        self.assertEqual(
            [(d["path"], d["line"], d["column"], d["severity"]) for d in diagnostics],
            [
                ("code/modules/a.dm", 12, 5, "error"),
                ("code/modules/b.dm", 3, 66, "warning"),
                ("code/modules/b.dm", 40, 1, "warning"),
                ("code/processes/_process.dm", 401, 9, "error"),
            ],
        )
        summary = dc.summarise(diagnostics)
        self.assertEqual(summary["by_severity"]["error"], 2)
        self.assertEqual(summary["by_severity"]["warning"], 2)
        self.assertEqual(summary["by_category"]['warning: field access requires static type: "len"'], 2)

    def test_detect_environment_prefers_spacemandmm_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.dme").write_text("", encoding="utf-8")
            (root / "b.dme").write_text("", encoding="utf-8")
            (root / "SpacemanDMM.toml").write_text('environment = "b.dme"\n', encoding="utf-8")
            self.assertEqual(dc.detect_environment(root), "b.dme")

    def test_detect_environment_falls_back_to_single_dme(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mygame.dme").write_text("", encoding="utf-8")
            self.assertEqual(dc.detect_environment(root), "mygame.dme")

    def test_detect_environment_errors_on_ambiguous_or_missing_dme(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                dc.detect_environment(root)
            (root / "a.dme").write_text("", encoding="utf-8")
            (root / "b.dme").write_text("", encoding="utf-8")
            with self.assertRaises(ValueError):
                dc.detect_environment(root)


class ModeAndRatchetTests(unittest.TestCase):
    def setUp(self):
        diagnostics, _ = dc.parse(LOG)
        self.summary = dc.summarise(diagnostics)
        self.receipt = dict(
            release="suite-1.12",
            environment="game.dme",
            exit_code=0,
            reported_total=4,
            summary=self.summary,
            diagnostics=diagnostics,
        )

    def test_zero_mode_passes_on_clean_receipt_and_fails_on_diagnostics(self):
        lines = []
        clean = dict(
            release="suite-1.12",
            environment="game.dme",
            exit_code=0,
            reported_total=0,
            summary=dc.summarise([]),
            diagnostics=[],
        )
        self.assertEqual(dc.check(clean, mode="zero", out=lines.append), 0)
        self.assertEqual(dc.check(self.receipt, mode="zero", out=lines.append), 1)

    def test_ratchet_round_trip_and_max_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline = Path(tmp) / "baseline.json"
            lines = []
            self.assertEqual(dc.check(self.receipt, baseline, write=True, head="abc", out=lines.append), 0)
            self.assertEqual(dc.check(self.receipt, baseline, out=lines.append), 0)
            self.assertEqual(dc.check(self.receipt, baseline, max_errors=0, out=lines.append), 1)
            self.receipt["summary"]["by_category"]["error: if condition is always false"] += 1
            self.assertEqual(dc.check(self.receipt, baseline, out=lines.append), 1)

    def test_download_verifies_sha256_and_size(self):
        payload = b"fake-dreamchecker-binary"
        pin = {
            "release": "test-1.0",
            "linux": {"url": "https://example.invalid/dc", "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()},
            "windows": {"url": "https://example.invalid/dc.exe", "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()},
        }
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "dc"
            out = dc.download(target, platform="linux", pin=pin, opener=lambda url, timeout=60: io.BytesIO(payload))
            self.assertEqual(out.read_bytes(), payload)

    def test_oneshot_lint_with_mocked_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "game.dme").write_text("", encoding="utf-8")
            fake_bin = root / "dc"
            fake_bin.write_bytes(b"bin")
            lines = []

            def fake_runner(cmd, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, stdout="Found 0 diagnostics\n", stderr="")

            rc = dc.lint(
                output=root / ".ci",
                root=root,
                binary=fake_bin,
                runner=fake_runner,
                out=lines.append,
            )
            self.assertEqual(rc, 0)


class PinContractTests(unittest.TestCase):
    def test_pin_has_valid_linux_and_windows_entries(self):
        pin = dc.load_pin()
        self.assertEqual(pin["release"], "suite-1.12")
        for key in ("linux", "windows"):
            binding = pin[key]
            self.assertTrue(binding["url"].startswith("https://github.com/SpaceManiac/SpacemanDMM/releases/download/"))
            self.assertRegex(binding["sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(binding["bytes"], 1_000_000)


if __name__ == "__main__":
    unittest.main()
