"""Packaging consistency tests for requirements.lock, requirements.txt, pyproject.toml, and install.bat."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tomllib
import unittest

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _norm_pkg(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _extract_req_name(line: str) -> str:
    base = line.split(";", 1)[0].strip()
    m = re.match(r"^([A-Za-z0-9_.-]+)", base)
    return _norm_pkg(m.group(1)) if m else ""


class PackagingAndDepsTests(unittest.TestCase):
    def test_requirements_lock_is_clean_and_strictly_pinned(self) -> None:
        lock_path = PROJECT_ROOT / "requirements.lock"
        self.assertTrue(lock_path.is_file(), "requirements.lock is missing")

        entries = [
            ln.strip()
            for ln in lock_path.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        self.assertGreaterEqual(len(entries), 40)
        for line in entries:
            self.assertFalse(line.startswith("-e "), f"Editable entry leaked into lockfile: {line}")
            self.assertNotIn("@ file://", line, f"Local file URL leaked into lockfile: {line}")
            self.assertFalse(line.lower().startswith("ruff=="), "Dev-only ruff must not be in lockfile")
            self.assertRegex(line, r"^[A-Za-z0-9_.-]+==[^\s]+$", f"Non-pinned entry: {line}")

    def test_requirements_txt_and_pyproject_are_synchronized(self) -> None:
        req_lines = [
            ln.strip()
            for ln in (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        req_names = {_extract_req_name(ln) for ln in req_lines}
        req_names.discard("")

        pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        proj_specs: list[str] = list(pyproject["project"]["dependencies"])
        for group, items in pyproject["project"]["optional-dependencies"].items():
            if group == "dev":
                continue
            proj_specs.extend(items)

        pyproject_names = {
            _extract_req_name(spec)
            for spec in proj_specs
            if not spec.strip().lower().startswith("friday[")
        }
        pyproject_names.discard("")

        missing_in_pyproject = sorted(req_names - pyproject_names)
        self.assertEqual(
            missing_in_pyproject,
            [],
            f"Packages in requirements.txt missing from pyproject.toml: {missing_in_pyproject}",
        )

    def test_install_bat_exists_and_protects_user_env(self) -> None:
        install_path = PROJECT_ROOT / "install.bat"
        self.assertTrue(install_path.is_file(), "install.bat is missing")
        txt = install_path.read_text(encoding="utf-8")
        self.assertIn("3.11", txt)
        self.assertIn("requirements.lock", txt)
        self.assertIn("requirements.txt", txt)
        self.assertIn('if not exist ".env"', txt)
        self.assertIn("--selftest", txt)

    def test_core_imports_survive_without_optional_dependencies(self) -> None:
        script = (
            "import importlib, sys\n"
            "OPTIONAL = {\n"
            "    'mcp', 'googleapiclient', 'google_auth_oauthlib', 'google_auth_httplib2',\n"
            "    'sherpa_onnx', 'openwakeword', 'onnxruntime', 'pedalboard', 'scipy',\n"
            "    'sklearn', 'joblib', 'pyaudiowpatch', 'webview', 'pytgcalls', 'aec_audio_processing',\n"
            "}\n"
            "class Blocker:\n"
            "    def find_spec(self, name, path, target=None):\n"
            "        if name.split('.')[0] in OPTIONAL:\n"
            "            raise ImportError(f'blocked optional: {name}')\n"
            "        return None\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "for mod in ('friday.main', 'friday.selftest', 'friday.core.agent', "
            "'friday.voice.listener', 'friday.voice.speaker', 'friday.ui.web_panel'):\n"
            "    importlib.import_module(mod)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(PROJECT_ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Core imports failed without optional packages:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
