"""Execute the public checkout handoff against the real private profile guard.

Run by the promoter even when the implementation is already green. This test
uses real temporary Git commits and the genuine archived planning fixture with
synthetic future execution identities. It calls no model, ASR or media provider.
The private guard is imported unchanged from the promoter's implementation
checkout; it is neither copied into this repository nor mocked.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
IMPLEMENTATION_ROOT = None


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("NATIVE_HANDOFF_TEST_MODULE_MISSING:" + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def checkout_shell():
    """Read the exact Actions run block; expand only its SHA expression."""
    workflow = ROOT / ".github/workflows/tayvoriq-deliver-video-now.yml"
    lines = workflow.read_text(encoding="utf-8").splitlines()
    marker = "      - name: Verify immutable implementation checkout"
    if lines.count(marker) != 1:
        raise RuntimeError("NATIVE_HANDOFF_TEST_CHECKOUT_STEP_AMBIGUOUS")
    start = lines.index(marker) + 1
    end = next((i for i in range(start, len(lines))
                if lines[i].startswith("      - ")), len(lines))
    step = lines[start:end]
    run = step.index("        run: |") + 1
    shell = []
    for line in step[run:]:
        if line and not line.startswith("          "):
            raise RuntimeError("NATIVE_HANDOFF_TEST_UNEXPECTED_RUN_INDENT")
        shell.append(line[10:] if line else "")
    return "\n".join(shell) + "\n"


class NativeImplementationHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if IMPLEMENTATION_ROOT is None:
            raise RuntimeError("NATIVE_HANDOFF_TEST_PRIVATE_CHECKOUT_REQUIRED")
        private_root = IMPLEMENTATION_ROOT.resolve(strict=True)
        cls.native = load_module("native_handoff_actual_runtime",
            private_root / "tools/tayvoriq_native_profile_runtime_v1.py")
        cls.factory = load_module("native_handoff_authentic_fixture",
            ROOT / "tests/test_tayvoriq_calibrated_native_delivery_v1.py")
        cls.shell = checkout_shell()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-handoff-")
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.checkout = self.workspace / "implementation"
        self.checkout.mkdir()
        self.command(["git", "init", "-q"], cwd=self.checkout)
        (self.checkout / "fixture.txt").write_text("local identity test only\n")
        self.command(["git", "add", "fixture.txt"], cwd=self.checkout)
        self.command(["git", "-c", "user.name=Native handoff test",
            "-c", "user.email=native-handoff@example.invalid", "commit", "-q",
            "-m", "Local implementation identity fixture"], cwd=self.checkout)
        self.actual = self.command(["git", "rev-parse", "HEAD"],
            cwd=self.checkout).stdout.strip()
        request, proof, green = self.factory.fixture()
        green["implementation_sha"] = self.actual
        self.delivery = {**self.factory.proposed(request, proof, green),
            "controller_run_id": self.factory.NEXT_CONTROLLER,
            "worker_run_id": self.factory.NEXT_WORKER, "state": "DISPATCHED"}
        self.packages = {platform: row["text_package"] for platform, row in
            self.delivery["calibrated_compiled_plan"]["variants"].items()}
        self.environment = dict(os.environ)
        self.environment.pop("TAYVORIQ_IMPLEMENTATION_SHA", None)
        self.environment.update(GITHUB_RUN_ID=str(self.factory.NEXT_WORKER),
            GITHUB_RUN_ATTEMPT="1", GITHUB_ENV=str(self.workspace / "github-env"))

    @staticmethod
    def command(args, *, cwd):
        return subprocess.run(args, cwd=cwd, check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)

    def run_checkout_step(self, expected):
        expression = "${{ steps.production_green.outputs.implementation_sha }}"
        self.assertEqual(self.shell.count(expression), 1)
        shell = self.shell.replace(expression, expected)
        self.assertNotIn("${{", shell)
        return subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o",
            "pipefail", "-c", shell], cwd=self.workspace, env=self.environment,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)

    def inherited_environment(self):
        path = Path(self.environment["GITHUB_ENV"])
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        inherited = dict(self.environment)
        for line in lines:
            key, separator, value = line.partition("=")
            self.assertEqual(separator, "=")
            self.assertEqual(key, "TAYVORIQ_IMPLEMENTATION_SHA")
            inherited[key] = value
        return inherited, lines

    def assert_profile_rejects(self, environment):
        with patch.dict(os.environ, environment, clear=True):
            with self.assertRaisesRegex(ValueError, "^NATIVE_PROFILE_ACTUAL_EXECUTION_CHANGED$"):
                with self.native.native_profile_scope(self.delivery, self.packages["youtube_shorts"]):
                    self.fail("A mismatched implementation entered the native profile")
            self.assertIsNone(self.native.active_profile())

    def test_verified_checkout_environment_enters_the_real_profile_on_both_platforms(self):
        result = self.run_checkout_step(self.actual)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        inherited, lines = self.inherited_environment()
        self.assertEqual(lines, ["TAYVORIQ_IMPLEMENTATION_SHA=" + self.actual])
        for platform, package in self.packages.items():
            with self.subTest(platform=platform), patch.dict(os.environ, inherited, clear=True):
                before = dict(os.environ)
                with self.native.native_profile_scope(self.delivery, package) as context:
                    self.assertEqual(context["binding"]["decision_key"], self.delivery["decision_key"])
                    self.assertEqual(context["binding"]["platform"], platform)
                    self.assertEqual(context["spoken_text"], package["editorial_spoken_text"])
                    self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")
                    self.assertIsNotNone(self.native.active_profile())
                self.assertIsNone(self.native.active_profile())
                self.assertEqual(dict(os.environ), before)

    def test_wrong_checkout_fails_before_export_and_cannot_enter_the_profile(self):
        result = self.run_checkout_step("0" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("IMMUTABLE_IMPLEMENTATION_CHECKOUT_FAILED", result.stdout)
        inherited, lines = self.inherited_environment()
        self.assertEqual(lines, [])
        self.assertNotIn("TAYVORIQ_IMPLEMENTATION_SHA", inherited)
        self.assert_profile_rejects(inherited)

    def test_verified_checkout_without_inheriting_github_env_still_fails(self):
        result = self.run_checkout_step(self.actual)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.inherited_environment()[1],
            ["TAYVORIQ_IMPLEMENTATION_SHA=" + self.actual])
        self.assertNotIn("TAYVORIQ_IMPLEMENTATION_SHA", self.environment)
        self.assert_profile_rejects(self.environment)

    def test_changed_inherited_sha_still_fails(self):
        result = self.run_checkout_step(self.actual)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        inherited, _ = self.inherited_environment()
        inherited["TAYVORIQ_IMPLEMENTATION_SHA"] = "0" * 40
        self.assert_profile_rejects(inherited)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--implementation-root", type=Path, required=True)
    args = parser.parse_args()
    IMPLEMENTATION_ROOT = args.implementation_root
    unittest.main(argv=[sys.argv[0]], verbosity=2)
