"""Stage 7 hygiene and release contract tests."""

from __future__ import annotations

import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch


class HygieneAndReleaseTests(unittest.TestCase):
    def test_release_scripts_and_versions_clean(self) -> None:
        ps1 = Path("scripts/build_release.ps1").read_text(encoding="utf-8")
        self.assertNotIn("jora", ps1.lower())

        spec = Path("scripts/friday.spec").read_text(encoding="utf-8")
        self.assertNotIn('"webrtcvad"', spec)
        self.assertNotIn('"pynput"', spec)

        pyproject = Path("pyproject.toml").read_text(encoding="utf-8")
        cargo = Path("desktop_app/Cargo.toml").read_text(encoding="utf-8")
        iss = Path("scripts/friday_setup.iss").read_text(encoding="utf-8")
        self.assertIn('version = "0.5.0-beta"', pyproject)
        self.assertIn('version = "0.5.0-beta"', cargo)
        self.assertIn('#define MyAppVersion "0.5.0-beta"', iss)

    def test_dead_patterns_removed_and_engineer_builtin_error_key(self) -> None:
        from friday.core import engineer as eng_mod
        from friday.tools import system_tools as st_mod

        self.assertFalse(hasattr(st_mod, "_DANGEROUS_PATTERNS"))

        with (
            patch("friday.core.openai_compat.is_openai_compat_configured", return_value=False),
            patch("friday.config.get_api_key", return_value=""),
            patch("friday.config.get_groq_api_key", return_value=""),
        ):
            res = eng_mod.test_engineer_backend("builtin")
        self.assertFalse(res["ok"])
        self.assertTrue(bool(res.get("error")))

    def test_autostart_command_handles_apostrophe_paths(self) -> None:
        from friday.tools import autostart as au_mod

        evil_root = Path(r"C:\Users\O'Connor\friday")
        with patch.object(au_mod, "PROJECT_ROOT", evil_root):
            cmd = au_mod.get_autostart_command()
        m = re.search(r'-c\s+"(.+?)"\s+--minimized$', cmd)
        self.assertIsNotNone(m, msg=f"Unexpected autostart cmd format: {cmd!r}")
        py_snippet = m.group(1)
        compile(py_snippet, "<autostart>", "exec")
        captured: list[str] = []
        fake_os = type("_Os", (), {"chdir": staticmethod(lambda p: captured.append(("chdir", p)))})()
        fake_sys = type("_Sys", (), {"path": []})()
        fake_runpy = type("_Runpy", (), {"run_module": staticmethod(lambda *a, **kw: None)})()
        ns = {
            "__builtins__": {
                "__import__": lambda name, *a, **kw: {"os": fake_os, "sys": fake_sys, "runpy": fake_runpy}[name]
            }
        }
        exec(py_snippet, ns, ns)
        self.assertEqual(captured, [("chdir", str(evil_root))])
        self.assertEqual(fake_sys.path[0], str(evil_root))

    def test_ui_polish_selectors_and_en_onboarding_translations(self) -> None:
        from friday.ui.web_panel import _build_panel_js_bundle

        bundle = _build_panel_js_bundle().decode("utf-8")
        self.assertNotIn("heroSpotify", bundle)
        self.assertNotIn("heroBridges", bundle)
        self.assertNotIn("#memoriesList", bundle)
        self.assertNotIn("#imap_password", bundle)
        self.assertIn("#memoryList", bundle)
        self.assertIn("#imap_pass", bundle)
        self.assertIn("#tg_mission_contact", bundle)
        self.assertIn(".eng-live-card", bundle)
        self.assertIn("d.warning", bundle)

        en_data = json.loads(Path("friday/i18n/en.json").read_text(encoding="utf-8"))
        tmap = en_data["ui"]["text_map"]
        self.assertEqual(tmap.get("Мастер настройки"), "Setup Wizard")
        self.assertIn("Добро пожаловать", tmap)
        self.assertIn("Проверить сеть", tmap)


if __name__ == "__main__":
    unittest.main()
