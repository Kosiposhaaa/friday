"""Test package initialization — isolate plugin state from user's live data/plugins_state.json."""

from __future__ import annotations

import atexit
import os
from pathlib import Path
import shutil
import tempfile

if "FRIDAY_PLUGINS_STATE_PATH" not in os.environ:
    _TEST_PLUGIN_TMP = tempfile.mkdtemp(prefix="friday_test_plugins_")
    os.environ["FRIDAY_PLUGINS_STATE_PATH"] = str(Path(_TEST_PLUGIN_TMP) / "plugins_state.json")
    atexit.register(lambda d=_TEST_PLUGIN_TMP: shutil.rmtree(d, ignore_errors=True))
