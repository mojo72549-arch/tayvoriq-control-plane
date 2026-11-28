"""Execute the real checkout-verification step; no remote checkout or provider."""
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
ACTUAL_IMPLEMENTATION = "4eb101a0c6268a841efee10867b633a0626d2cf0"
CONTROLLER = "46184954716"
WORKER = "46184987193"


def checkout_step(workflow):
    block = workflow.split("      - name: Verify immutable implementation checkout\n", 1)[1]
    block = block.split("\n      - name:", 1)[0]
    return textwrap.dedent(block.split("        run: |\n", 1)[1]).replace(
        "${{ steps.production_green.outputs.implementation_sha }}", ACTUAL_IMPLEMENTATION)


def run_checkout_step(directory, *, workflow=None, actual=ACTUAL_IMPLEMENTATION, inherited=None):
    directory = Path(directory)
    tools = directory / "bin"
    tools.mkdir()
    # Only the external git observation is a fixture. The actual workflow shell,
    # equality check and GitHub environment-file protocol execute unchanged.
    git = tools / "git"
    git.write_text('#!/bin/sh\n[ "$*" = "-C implementation rev-parse HEAD" ] || exit 99\nprintf "%s\\n" "$FIXTURE_CHECKOUT_SHA"\n')
    git.chmod(0o755)
    environment_file = directory / "github-env"
    env = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"],
           "FIXTURE_CHECKOUT_SHA": actual, "GITHUB_ENV": str(environment_file),
           "TAYVORIQ_PRODUCTION_RUN_ID": CONTROLLER, "GITHUB_RUN_ID": WORKER,
           "GITHUB_RUN_ATTEMPT": "1"}
    env.pop("TAYVORIQ_IMPLEMENTATION_SHA", None)
    if inherited is not None:
        env["TAYVORIQ_IMPLEMENTATION_SHA"] = inherited
    if workflow is None:
        workflow = (ROOT / ".github/workflows/tayvoriq-deliver-video-now.yml").read_text()
    result = subprocess.run(["bash", "-c", checkout_step(workflow)], cwd=directory,
                            env=env, capture_output=True, text=True, timeout=10)
    exports = dict(line.split("=", 1) for line in environment_file.read_text().splitlines()) if environment_file.exists() else {}
    return result, exports, env


class ImmutableCheckoutEnvironmentTests(unittest.TestCase):
    def test_verified_checkout_exports_actual_sha_without_replacing_worker_or_controller(self):
        with tempfile.TemporaryDirectory() as directory:
            result, exports, env = run_checkout_step(directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(exports, {"TAYVORIQ_IMPLEMENTATION_SHA": ACTUAL_IMPLEMENTATION})
        next_step = {**env, **exports}
        self.assertEqual(next_step["GITHUB_RUN_ID"], WORKER)
        self.assertEqual(next_step["TAYVORIQ_PRODUCTION_RUN_ID"], CONTROLLER)
        self.assertEqual(next_step["GITHUB_RUN_ATTEMPT"], "1")

    def test_foreign_checkout_is_rejected_before_any_runtime_identity_export(self):
        with tempfile.TemporaryDirectory() as directory:
            result, exports, _ = run_checkout_step(directory, actual="b" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("IMMUTABLE_IMPLEMENTATION_CHECKOUT_FAILED", result.stdout)
        self.assertEqual(exports, {})

    def test_inherited_sha_cannot_override_the_verified_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            result, exports, _ = run_checkout_step(directory, inherited="b" * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(exports["TAYVORIQ_IMPLEMENTATION_SHA"], ACTUAL_IMPLEMENTATION)


if __name__ == "__main__":
    unittest.main()
