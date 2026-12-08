"""UI <-> Backend contract tests, .env.example sync checks, and onboarding JS harness."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class UiAndEnvContractTests(unittest.TestCase):
    def test_panel_html_uses_x_friday_token_not_csrf(self) -> None:
        html = (PROJECT_ROOT / "friday" / "ui" / "static" / "panel.html").read_text(encoding="utf-8")
        self.assertIn("'X-Friday-Token': window.__FRIDAY_TOKEN__", html)
        self.assertNotIn("X-Friday-CSRF", html)
        self.assertNotIn("__FRIDAY_CSRF__", html)

    def test_env_example_keys_exist_and_russian_defaults(self) -> None:
        env_txt = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        keys = re.findall(r"^#?\s*([A-Z][A-Z0-9_]{2,})=", env_txt, re.M)
        self.assertGreater(len(keys), 20)

        py_src = "\n".join(
            p.read_text(encoding="utf-8", errors="ignore")
            for p in (PROJECT_ROOT / "friday").rglob("*.py")
        )
        missing = [k for k in keys if k not in py_src]
        self.assertEqual(missing, [], f"Phantom keys in .env.example: {missing}")

        vals: dict[str, str] = {}
        for line in env_txt.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            vals[k.strip()] = v.split("#", 1)[0].strip()

        self.assertEqual(vals.get("FRIDAY_UI_LANGUAGE"), "ru")
        self.assertEqual(vals.get("FRIDAY_NAME"), "Пятница")
        self.assertIn(vals.get("FRIDAY_TTS_ENGINE"), {"edge", "gemini", "fish"})
        self.assertNotRegex(env_txt, re.compile(r"^#?\s*OPENAI_COMPAT_", re.M))
        self.assertNotRegex(env_txt, re.compile(r"^#?\s*FRIDAY_ASSISTANT_", re.M))
        self.assertNotRegex(env_txt, re.compile(r"^#?\s*TELEGRAM_OWNER_ID=", re.M))

    def test_onboarding_key_test_explicit_empty_proxy_and_models_count(self) -> None:
        import httpx2
        from friday.core import openai_compat
        from friday.ui.panel_routes import state_settings

        panel_stub = SimpleNamespace(voice=None, agent=None, speaker=None)
        captured_kwargs: list[dict] = []

        class _FakeClient:
            def __init__(self, **kwargs):
                captured_kwargs.append(kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **kwargs):
                return SimpleNamespace(
                    status_code=200,
                    content=b'{"models":[{"name":"m1"}],"data":[{"id":"a"},{"id":"b"}]}',
                    text="",
                    json=lambda: {"models": [{"name": "m1"}], "data": [{"id": "a"}, {"id": "b"}]},
                )

        with (
            patch.object(state_settings, "get_proxy_url", return_value="socks5://127.0.0.1:1080"),
            patch.object(httpx2, "Client", _FakeClient),
        ):
            gem_res = state_settings.handle_post(
                panel_stub,
                "/api/onboarding/test_key",
                {"provider": "gemini", "api_key": "AIza-test", "proxy": ""},
            )
            self.assertTrue(gem_res["ok"])
            self.assertNotIn("proxy", captured_kwargs[-1])

            compat_res = state_settings.handle_post(
                panel_stub,
                "/api/onboarding/test_key",
                {
                    "provider": "openai_compat",
                    "api_key": "sk-or-test",
                    "base_url": "https://openrouter.ai/api/v1",
                    "proxy": "",
                },
            )
            self.assertTrue(compat_res["ok"])
            self.assertEqual(compat_res["models_count"], 2)
            self.assertNotIn("proxy", captured_kwargs[-1])

        fake_resp = SimpleNamespace(
            status_code=200,
            text="",
            json=lambda: {"data": [{"id": "qwen2.5:14b"}, {"id": "qwen3:8b"}, {"id": "llama3.1:8b"}]},
        )
        fake_client = SimpleNamespace(get=lambda *a, **kw: fake_resp)
        with patch.object(openai_compat, "_get_client", return_value=fake_client):
            res = openai_compat.openai_compat_test_connection(
                base_url="http://127.0.0.1:11434/v1",
                api_key="ollama",
                model="qwen2.5:14b",
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["models_count"], len(res["models"]))
        self.assertEqual(res["models_count"], 3)

    def test_all_js_api_routes_exist_on_backend(self) -> None:
        js_dir = PROJECT_ROOT / "friday" / "ui" / "static" / "js"
        routes_dir = PROJECT_ROOT / "friday" / "ui" / "panel_routes"
        backend_src = (PROJECT_ROOT / "friday" / "ui" / "web_panel.py").read_text(encoding="utf-8")
        for py in routes_dir.glob("*.py"):
            backend_src += "\n" + py.read_text(encoding="utf-8")

        called_paths: set[str] = set()
        for js_file in js_dir.glob("*.js"):
            txt = js_file.read_text(encoding="utf-8")
            for m in re.finditer(r"(?:apiGet|apiPost|fetch)\(\s*['\"`](/api/[a-z0-9_/\-]+)", txt):
                ep = m.group(1).split("?")[0]
                called_paths.add(ep)

        self.assertGreater(len(called_paths), 20)
        missing = [ep for ep in sorted(called_paths) if ep not in backend_src]
        self.assertEqual(missing, [], f"JS calls missing backend routes: {missing}")

    def test_403_and_404_api_json_without_connection_abort(self) -> None:
        from friday.ui.web_panel import WebControlPanel

        panel = WebControlPanel(host="127.0.0.1", port=0)
        panel.start()
        self.assertIsNotNone(panel._server)
        port = panel._server.server_address[1]
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(
                    "POST",
                    "/api/settings",
                    body=b'{"ui_sounds":true}' * 20,
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": f"http://127.0.0.1:{port}",
                        "X-Friday-Token": "wrong-token",
                        "Content-Type": "application/json",
                    },
                )
                resp = conn.getresponse()
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 403)
                self.assertFalse(body["ok"])
            finally:
                conn.close()

            conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn2.request("GET", "/api/nonexistent_endpoint", headers={"Host": f"127.0.0.1:{port}"})
                resp2 = conn2.getresponse()
                body2 = json.loads(resp2.read().decode("utf-8"))
                self.assertEqual(resp2.status, 404)
                self.assertFalse(body2["ok"])
            finally:
                conn2.close()
        finally:
            panel.stop()

    def test_js_bundle_syntax_and_open_onboarding_wizard_with_dict_backends(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed in PATH")

        from friday.ui.panel_routes import state_settings
        from friday.ui.web_panel import _build_panel_js_bundle

        bundle = _build_panel_js_bundle().decode("utf-8")
        chk = subprocess.run([node, "--check"], input=bundle, text=True, encoding="utf-8", capture_output=True, timeout=20)
        self.assertEqual(chk.returncode, 0, f"JS bundle syntax error: {chk.stderr}")

        panel_stub = SimpleNamespace(
            voice=None,
            agent=None,
            speaker=None,
            _find_native_gui_exe=lambda: None,
            _has_pywebview=lambda: False,
        )
        fake_engineer = {
            "configured": "auto",
            "effective": "claude_code",
            "backends": {
                "builtin": {"id": "builtin", "label": "Встроенный агент Пятницы", "available": True},
                "claude_code": {"id": "claude_code", "label": "Claude Code CLI", "available": True},
                "codex": {"id": "codex", "label": "OpenAI Codex CLI", "available": False},
            },
        }
        with (
            patch.object(state_settings, "is_onboarding_done", return_value=False),
            patch.object(state_settings, "get_engineer_status", return_value=fake_engineer),
            patch.object(state_settings, "google_auth_status", return_value={"authenticated": False}),
            patch.object(state_settings, "list_imap_accounts", return_value=[]),
            patch.object(state_settings, "is_spicetify_connected", return_value=False),
            patch.object(state_settings, "get_music_hub_state", return_value={"priority": ["spotify"]}),
            patch.object(state_settings, "ayugram_status", return_value={"connected_count": 0}),
            patch.object(state_settings, "telegram_bot_status", return_value={"running": False}),
            patch.object(state_settings, "tg_call_status", return_value={}),
            patch.object(state_settings, "list_installed_mcp", return_value={"count": 0, "connected_count": 0}),
            patch.object(state_settings, "list_plugins_status", return_value=[]),
            patch.object(state_settings, "list_input_devices", return_value=[]),
        ):
            state_payload = state_settings._build_state_payload(panel_stub)

        state_json = json.dumps(state_payload, ensure_ascii=False)
        node_harness = r"""
const elements = new Map();
function makeEl(tag, id = '') {
  const classes = new Set();
  const children = [];
  let _innerHTML = '';
  const el = {
    tagName: String(tag || 'DIV').toUpperCase(),
    id,
    value: '',
    checked: false,
    disabled: false,
    textContent: '',
    placeholder: '',
    title: '',
    options: children,
    children,
    style: { setProperty() {}, display: '', visibility: '', width: '' },
    dataset: {},
    attributes: {},
    classList: {
      add: (...xs) => xs.forEach((x) => classes.add(x)),
      remove: (...xs) => xs.forEach((x) => classes.delete(x)),
      toggle: (x, f) => (f === undefined ? (classes.has(x) ? classes.delete(x) : classes.add(x)) : (f ? classes.add(x) : classes.delete(x))),
      contains: (x) => classes.has(x),
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] ?? null; },
    addEventListener() {},
    removeEventListener() {},
    appendChild(c) { children.push(c); return c; },
    append(...cs) { cs.forEach((c) => children.push(c)); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    closest() { return null; },
    focus() {},
    set innerHTML(v) { _innerHTML = String(v); if (v === '') children.length = 0; },
    get innerHTML() { return _innerHTML; },
  };
  return el;
}
function ensureId(id) {
  if (!elements.has(id)) elements.set(id, makeEl('div', id));
  return elements.get(id);
}
const docEl = makeEl('html');
const bodyEl = makeEl('body');
global.NodeFilter = { SHOW_TEXT: 4 };
global.document = {
  documentElement: docEl,
  body: bodyEl,
  head: makeEl('head'),
  hidden: false,
  getElementById: (id) => ensureId(id),
  createElement: (tag) => makeEl(tag),
  createTreeWalker: () => ({ nextNode: () => null }),
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener() {},
};
global.window = {
  __FRIDAY_TOKEN__: 'tok',
  addEventListener() {},
  matchMedia: () => ({ matches: false }),
};
global.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
global.sessionStorage = { getItem: () => null, setItem() {}, removeItem() {} };
const payload = JSON.parse(process.env.STATE_JSON);
global.fetch = async (url) => ({
  ok: true,
  status: 200,
  json: async () => (String(url).includes('/api/state') ? payload : { ok: true }),
});
global.setInterval = () => 1;
global.setTimeout = () => 1;
global.clearTimeout = () => {};

eval(process.env.BUNDLE_JS);

(async () => {
  await window.loadState();
  const modal = ensureId('onboardingModal');
  if (modal.style.display !== 'flex') {
    throw new Error('Expected onboardingModal to auto-open with display=flex, got ' + modal.style.display);
  }
  const engSel = ensureId('ob_engineer_backend');
  const optVals = engSel.options.map((o) => o.value);
  const optTexts = engSel.options.map((o) => o.textContent);
  if (!optVals.includes('auto') || !optVals.includes('builtin') || !optVals.includes('claude_code')) {
    throw new Error('Unexpected engineer options: ' + JSON.stringify(optVals));
  }
  if (engSel.value !== 'auto') {
    throw new Error('Expected configured=auto preserved, got ' + engSel.value);
  }
  if (!optTexts.some((t) => t.includes('Claude Code CLI'))) {
    throw new Error('Expected CLI label in options: ' + JSON.stringify(optTexts));
  }

  // Selecting theme makes saveBar visible; closing without saving discards and hides saveBar
  window.obSelectTheme('frost', '#a78bfa');
  const saveBar = ensureId('saveBar');
  if (!saveBar.classList.contains('visible')) {
    throw new Error('Expected saveBar.visible after obSelectTheme');
  }
  window.closeOnboardingWizard(false);
  if (saveBar.classList.contains('visible')) {
    throw new Error('Expected saveBar hidden after closeOnboardingWizard(false)');
  }
  console.log('HARNESS_OK');
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
"""
        env = {**os.environ, "STATE_JSON": state_json, "BUNDLE_JS": bundle}
        res = subprocess.run([node, "-e", node_harness], env=env, stdin=subprocess.DEVNULL, text=True, encoding="utf-8", capture_output=True, timeout=20)
        self.assertEqual(res.returncode, 0, f"Node harness failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}")
        self.assertIn("HARNESS_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
