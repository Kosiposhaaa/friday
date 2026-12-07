"""External Plugin SDK (PluginAPI) & hot auto-loader for Friday community plugins in plugins/."""

from __future__ import annotations

import importlib.util
import inspect
import json
from pathlib import Path
import re
import sys
import threading
from typing import Any
from collections.abc import Callable, Iterable

from friday.config import PROJECT_ROOT
from friday.core.event_bus import Event, emit as bus_emit, subscribe as bus_subscribe
from friday.core.fast_routes.registry import register_fast_route, unregister_fast_route
from friday.core.plugin_manager import (
    PLUGIN_CATEGORIES,
    PluginManager,
    PluginSpec,
    get_plugin_manager,
)
from friday.core.storage_utils import atomic_write_json
from friday.core.tool_handlers.registry import register_facade_action, unregister_facade_action
from friday.logger import log_event

DEFAULT_PLUGINS_DIR: Path = PROJECT_ROOT / "plugins"
DEFAULT_PLUGIN_CONFIGS_DIR: Path = PROJECT_ROOT / "data" / "plugin_configs"

_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
_VALID_CATEGORIES = {c["id"] for c in PLUGIN_CATEGORIES}


def _default_config_from_schema(schema: list[dict[str, Any]]) -> dict[str, Any]:
    defaults: dict[str, Any] = {}
    for field in schema:
        key = str(field.get("key") or "").strip()
        if not key:
            continue
        defaults[key] = field.get("default")
    return defaults


def _coerce_field_value(raw: Any, field: dict[str, Any]) -> Any:
    ftype = str(field.get("type") or "text").strip().lower()
    if ftype in {"number", "int", "integer"}:
        try:
            val = int(float(raw))
        except (TypeError, ValueError):
            val = int(field.get("default", 0) or 0)
        if "min" in field:
            val = max(int(field["min"]), val)
        if "max" in field:
            val = min(int(field["max"]), val)
        return val
    if ftype == "float":
        try:
            val_f = float(raw)
        except (TypeError, ValueError):
            val_f = float(field.get("default", 0.0) or 0.0)
        if "min" in field:
            val_f = max(float(field["min"]), val_f)
        if "max" in field:
            val_f = min(float(field["max"]), val_f)
        return val_f
    if ftype in {"bool", "boolean", "checkbox"}:
        if isinstance(raw, str):
            return raw.strip().lower() in {"1", "true", "yes", "on"}
        return bool(raw)
    return "" if raw is None else str(raw)


class PluginAPI:
    """Scoped capability API passed into external plugin's register(api) entrypoint."""

    def __init__(
        self,
        *,
        plugin_id: str,
        plugin_dir: Path,
        configs_dir: Path,
        pm: PluginManager,
        schema: list[dict[str, Any]],
    ) -> None:
        self.plugin_id = plugin_id
        self.plugin_dir = plugin_dir
        self.configs_dir = configs_dir
        self._pm = pm
        self._schema = [dict(f) for f in schema]
        self._route_names: list[str] = []
        self._actions: list[tuple[str, str]] = []
        self._unsubs: list[Callable[[], None]] = []
        self._start_fn: Callable[[], Any] | None = None
        self._stop_fn: Callable[[], Any] | None = None
        self._is_running_fn: Callable[[], bool] | None = None

    def register_fast_route(
        self,
        name: str,
        priority: int,
        handler: Callable[..., str | None],
        *,
        description: str = "",
    ) -> str:
        """Register a deterministic fast-path voice/text handler scoped to this plugin."""
        clean_name = (name or "").strip() or "route"
        full_name = f"ext:{self.plugin_id}:{clean_name}"
        try:
            sig_params = inspect.signature(handler).parameters
            accepts_var = any(
                p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
                for p in sig_params.values()
            )
            positional_cnt = sum(
                1
                for p in sig_params.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            )
        except (TypeError, ValueError):
            accepts_var = False
            positional_cnt = 1

        pid = self.plugin_id
        pm = self._pm

        def _wrapped_route(fr: Any, low_no_wake: str, on_step: Any = None) -> str | None:
            if not pm.is_enabled(pid):
                return None
            try:
                if accepts_var or positional_cnt >= 3:
                    return handler(fr, low_no_wake, on_step)
                if positional_cnt == 2:
                    return handler(fr, low_no_wake)
                return handler(low_no_wake)
            except Exception as exc:
                log_event("EXT_PLUGIN_ERR", f"[{pid}] route {clean_name} failed: {exc}")
                return None

        register_fast_route(
            full_name,
            int(priority),
            _wrapped_route,
            plugin_id=self.plugin_id,
            description=description,
        )
        if full_name not in self._route_names:
            self._route_names.append(full_name)
        return full_name

    def register_action(
        self,
        facade: str,
        actions: str | Iterable[str],
        handler: Callable[..., dict[str, Any]],
    ) -> None:
        """Register one or more actions under an existing LLM facade tool."""
        fac = (facade or "").strip().lower()
        act_list = [actions] if isinstance(actions, str) else list(actions)
        pid = self.plugin_id

        def _wrapped_action(_tf: Any, **kwargs: Any) -> dict[str, Any]:
            try:
                res = handler(**kwargs)
                return res if isinstance(res, dict) else {"status": "ok", "result": res}
            except Exception as exc:
                log_event("EXT_PLUGIN_ERR", f"[{pid}] action failed: {exc}")
                return {"status": "error", "error": str(exc)}

        register_facade_action(fac, act_list, _wrapped_action, plugin_id=self.plugin_id)
        for raw_act in act_list:
            act = str(raw_act or "").strip().lower()
            if act and (fac, act) not in self._actions:
                self._actions.append((fac, act))

    def subscribe(self, topic: str, handler: Callable[[Event], None]) -> Callable[[], None]:
        """Subscribe to Friday EventBus with automatic exception isolation and cleanup."""
        pid = self.plugin_id

        def _safe_handler(ev: Event) -> None:
            if not self._pm.is_enabled(pid):
                return
            try:
                handler(ev)
            except Exception as exc:
                log_event("EXT_PLUGIN_ERR", f"[{pid}] bus handler {topic} failed: {exc}")

        unsub = bus_subscribe(topic, _safe_handler)
        self._unsubs.append(unsub)
        return unsub

    def emit(self, topic: str, data: dict[str, Any] | None = None) -> None:
        """Publish an event on Friday EventBus tagged with this plugin as source."""
        bus_emit(topic, dict(data or {}), source=f"plugin:{self.plugin_id}")

    def register_lifecycle(
        self,
        *,
        start: Callable[[], Any] | None = None,
        stop: Callable[[], Any] | None = None,
        is_running: Callable[[], bool] | None = None,
    ) -> None:
        """Register optional start/stop hooks executed inside PluginManager Health Guard."""
        self._start_fn = start
        self._stop_fn = stop
        self._is_running_fn = is_running

    def get_config(self) -> dict[str, Any]:
        """Load persistent plugin configuration merged with schema defaults."""
        cfg = _default_config_from_schema(self._schema)
        cfg_file = self.configs_dir / f"{self.plugin_id}.json"
        if cfg_file.is_file():
            try:
                loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except Exception as exc:
                log_event("WARN", f"ext_plugin_config[{self.plugin_id}]: {exc}")
        return cfg

    def save_config(self, values: dict[str, Any]) -> dict[str, Any]:
        """Validate, merge, and atomically persist plugin configuration."""
        schema_by_key = {
            str(f.get("key") or "").strip(): f
            for f in self._schema
            if str(f.get("key") or "").strip()
        }
        merged = self.get_config()
        for raw_k, raw_v in (values or {}).items():
            key = str(raw_k or "").strip()
            if not key:
                continue
            if key in schema_by_key:
                merged[key] = _coerce_field_value(raw_v, schema_by_key[key])
            else:
                merged[key] = raw_v
        cfg_file = self.configs_dir / f"{self.plugin_id}.json"
        atomic_write_json(cfg_file, merged)
        return merged

    def log(self, message: str) -> None:
        """Write an external plugin log line via Friday logger."""
        log_event("EXT_PLUGIN", f"[{self.plugin_id}] {message}")

    def teardown(self) -> None:
        """Unregister every route, facade action, and EventBus subscription owned by this plugin."""
        for r_name in self._route_names:
            try:
                unregister_fast_route(r_name)
            except Exception:
                pass
        self._route_names.clear()
        for fac, act in self._actions:
            try:
                unregister_facade_action(fac, act)
            except Exception:
                pass
        self._actions.clear()
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:
                pass
        self._unsubs.clear()


class ExternalPluginLoader:
    """Discovers, validates, isolates, and hot-reloads community plugins from plugins/."""

    def __init__(
        self,
        plugins_dir: Path | None = None,
        configs_dir: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._plugins_dir = Path(plugins_dir) if plugins_dir is not None else DEFAULT_PLUGINS_DIR
        self._configs_dir = Path(configs_dir) if configs_dir is not None else DEFAULT_PLUGIN_CONFIGS_DIR
        self._apis: dict[str, PluginAPI] = {}

    def _module_name(self, plugin_id: str) -> str:
        return f"friday_ext_plugin_{plugin_id}"

    def _deactivate_all_loaded(self, pm: PluginManager) -> None:
        with self._lock:
            pids = list(self._apis.keys())
        for pid in pids:
            try:
                pm._stop_single(pid)
            except Exception as exc:
                log_event("WARN", f"ext_plugin_stop[{pid}]: {exc}")
            with self._lock:
                api = self._apis.pop(pid, None)
            if api is not None:
                api.teardown()
            sys.modules.pop(self._module_name(pid), None)

    def clear_for_tests(self) -> None:
        with self._lock:
            for pid, api in list(self._apis.items()):
                try:
                    if api._stop_fn is not None:
                        api._stop_fn()
                except Exception as exc:
                    log_event("WARN", f"ext_plugin_teardown[{pid}]: {exc}")
                api.teardown()
                sys.modules.pop(self._module_name(pid), None)
            self._apis.clear()
            self._plugins_dir = DEFAULT_PLUGINS_DIR
            self._configs_dir = DEFAULT_PLUGIN_CONFIGS_DIR

    def _register_error_stub(
        self,
        pm: PluginManager,
        pid: str,
        sub_dir: Path,
        err_msg: str,
    ) -> None:
        spec = PluginSpec(
            id=pid,
            name_ru=pid,
            name_en=pid,
            desc_ru=err_msg,
            desc_en=err_msg,
            category="external",
            has_background_service=False,
            default_enabled=True,
            is_external=True,
            version="0.0.0",
            author="Community",
            plugin_dir=str(sub_dir),
        )
        try:
            pm.register_external_spec(spec, load_error=err_msg)
        except Exception as exc:
            log_event("WARN", f"ext_plugin_stub[{pid}]: {exc}")

    def discover_and_load(
        self,
        plugins_dir: Path | None = None,
        configs_dir: Path | None = None,
        pm: PluginManager | None = None,
    ) -> dict[str, Any]:
        """Scan plugins/<id>/plugin.json manifests, register specs and lifecycle hooks."""
        mgr = pm or get_plugin_manager()
        with self._lock:
            if plugins_dir is not None:
                self._plugins_dir = Path(plugins_dir)
            if configs_dir is not None:
                self._configs_dir = Path(configs_dir)
            p_dir = self._plugins_dir
            c_dir = self._configs_dir

        discovered: list[str] = []
        errors: dict[str, str] = {}
        if not p_dir.is_dir():
            return {"ok": True, "discovered": discovered, "errors": errors}

        try:
            subdirs = sorted(p_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError as exc:
            return {"ok": False, "discovered": discovered, "errors": {"_scan": str(exc)}}

        for sub in subdirs:
            if not sub.is_dir() or sub.name.startswith((".", "_")):
                continue
            manifest_path = sub / "plugin.json"
            if not manifest_path.is_file():
                continue

            fallback_id = sub.name.strip().lower()
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("plugin.json должен содержать JSON-объект")
            except Exception as exc:
                err_txt = f"Ошибка plugin.json: {exc}"
                log_event("EXT_PLUGIN_ERR", f"[{sub.name}] {err_txt}")
                if _PLUGIN_ID_RE.match(fallback_id):
                    try:
                        self._register_error_stub(mgr, fallback_id, sub, err_txt)
                    except Exception as exc:
                        log_event("WARN", f"ext_plugin_stub_fallback[{fallback_id}]: {exc}")
                errors[sub.name] = err_txt
                continue

            pid = str(manifest.get("id") or fallback_id).strip().lower()
            if not _PLUGIN_ID_RE.match(pid):
                err_txt = f"Некорректный id плагина '{pid}' (нужно a-z, 0-9, -, _)."
                log_event("EXT_PLUGIN_ERR", f"[{sub.name}] {err_txt}")
                if _PLUGIN_ID_RE.match(fallback_id):
                    self._register_error_stub(mgr, fallback_id, sub, err_txt)
                errors[sub.name] = err_txt
                continue

            entry_rel = str(manifest.get("entry") or "main.py").strip() or "main.py"
            entry_path = (sub / entry_rel).resolve()
            if not entry_path.is_relative_to(sub.resolve()):
                err_txt = f"Недопустимый путь entry: {entry_rel}"
                self._register_error_stub(mgr, pid, sub, err_txt)
                errors[pid] = err_txt
                continue

            raw_cat = str(manifest.get("category") or "external").strip().lower()
            cat = raw_cat if raw_cat in _VALID_CATEGORIES else "external"
            deps = tuple(
                str(d or "").strip().lower()
                for d in (manifest.get("depends_on") or ())
                if str(d or "").strip()
            )
            schema = [
                dict(item)
                for item in (manifest.get("settings_schema") or ())
                if isinstance(item, dict) and str(item.get("key") or "").strip()
            ]
            spec = PluginSpec(
                id=pid,
                name_ru=str(manifest.get("name_ru") or manifest.get("name") or pid).strip(),
                name_en=str(manifest.get("name_en") or manifest.get("name") or pid).strip(),
                desc_ru=str(manifest.get("desc_ru") or manifest.get("description") or "").strip(),
                desc_en=str(manifest.get("desc_en") or manifest.get("description") or "").strip(),
                category=cat,
                depends_on=deps,
                has_background_service=bool(manifest.get("has_background_service", False)),
                default_enabled=bool(manifest.get("default_enabled", False)),
                is_external=True,
                version=str(manifest.get("version") or "1.0.0").strip(),
                author=str(manifest.get("author") or "Community").strip(),
                plugin_dir=str(sub),
                prompt_hint=str(manifest.get("prompt_hint") or "").strip(),
            )

            try:
                mgr.register_external_spec(spec, settings_schema=schema)
            except Exception as exc:
                err_txt = str(exc)
                errors[pid] = err_txt
                continue

            api = PluginAPI(
                plugin_id=pid,
                plugin_dir=sub,
                configs_dir=c_dir,
                pm=mgr,
                schema=schema,
            )
            mod_name = self._module_name(pid)
            loader_self = self

            def _make_hooks(
                _pid: str = pid,
                _entry: Path = entry_path,
                _api: PluginAPI = api,
                _mod_name: str = mod_name,
            ) -> tuple[Callable[[], None], Callable[[], None], Callable[[], bool]]:
                def _activate() -> None:
                    _api.teardown()
                    sys.modules.pop(_mod_name, None)
                    if not _entry.is_file():
                        raise FileNotFoundError(f"Entry file not found: {_entry.name}")
                    try:
                        mod_spec = importlib.util.spec_from_file_location(_mod_name, str(_entry))
                        if mod_spec is None or mod_spec.loader is None:
                            raise ImportError(f"Cannot create module spec for {_entry}")
                        module = importlib.util.module_from_spec(mod_spec)
                        sys.modules[_mod_name] = module
                        mod_spec.loader.exec_module(module)
                        reg_fn = getattr(module, "register", None)
                        if callable(reg_fn):
                            reg_fn(_api)
                        if _api._start_fn is not None:
                            _api._start_fn()
                    except Exception:
                        _api.teardown()
                        sys.modules.pop(_mod_name, None)
                        raise

                def _deactivate() -> None:
                    try:
                        if _api._stop_fn is not None:
                            _api._stop_fn()
                    finally:
                        _api.teardown()
                        sys.modules.pop(_mod_name, None)

                def _is_running() -> bool:
                    if _api._is_running_fn is not None:
                        return bool(_api._is_running_fn())
                    return mgr.is_enabled(_pid) and not mgr._errors.get(_pid)

                return _activate, _deactivate, _is_running

            start_cb, stop_cb, running_cb = _make_hooks()
            with loader_self._lock:
                loader_self._apis[pid] = api
            mgr.register_lifecycle(pid, start=start_cb, stop=stop_cb, is_running=running_cb)
            discovered.append(pid)

        return {"ok": True, "discovered": discovered, "errors": errors}

    def reload_all(
        self,
        plugins_dir: Path | None = None,
        configs_dir: Path | None = None,
        pm: PluginManager | None = None,
    ) -> dict[str, Any]:
        """Hot-rescan plugins/ directory, re-register external plugins, and start enabled ones."""
        mgr = pm or get_plugin_manager()
        self._deactivate_all_loaded(mgr)
        mgr.clear_external_specs()
        res = self.discover_and_load(plugins_dir=plugins_dir, configs_dir=configs_dir, pm=mgr)
        started: list[str] = []
        failed: dict[str, str] = dict(res.get("errors") or {})
        for pid in res.get("discovered") or []:
            if mgr.is_enabled(pid):
                if mgr._start_single(pid):
                    started.append(pid)
                else:
                    failed[pid] = mgr._errors.get(pid, "start error")
        return {
            "ok": True,
            "discovered": res.get("discovered") or [],
            "started": started,
            "errors": failed,
            "plugins": mgr.list_plugins_status(),
            "profiles": mgr.list_profiles(),
            "active_profile": mgr.detect_active_profile(),
        }

    def get_config(
        self,
        plugin_id: str,
        *,
        configs_dir: Path | None = None,
        pm: PluginManager | None = None,
    ) -> dict[str, Any]:
        mgr = pm or get_plugin_manager()
        pid = (plugin_id or "").strip().lower()
        schema = mgr.get_external_schema(pid)
        c_dir = Path(configs_dir) if configs_dir is not None else self._configs_dir
        api = PluginAPI(
            plugin_id=pid,
            plugin_dir=Path("."),
            configs_dir=c_dir,
            pm=mgr,
            schema=schema,
        )
        return {"ok": True, "plugin_id": pid, "schema": schema, "config": api.get_config()}

    def save_config(
        self,
        plugin_id: str,
        values: dict[str, Any],
        *,
        configs_dir: Path | None = None,
        pm: PluginManager | None = None,
    ) -> dict[str, Any]:
        mgr = pm or get_plugin_manager()
        pid = (plugin_id or "").strip().lower()
        schema = mgr.get_external_schema(pid)
        c_dir = Path(configs_dir) if configs_dir is not None else self._configs_dir
        api = PluginAPI(
            plugin_id=pid,
            plugin_dir=Path("."),
            configs_dir=c_dir,
            pm=mgr,
            schema=schema,
        )
        saved = api.save_config(values)
        return {"ok": True, "plugin_id": pid, "schema": schema, "config": saved}


_LOADER_LOCK = threading.Lock()
_LOADER_INSTANCE: ExternalPluginLoader | None = None


def get_external_plugin_loader() -> ExternalPluginLoader:
    """Return global ExternalPluginLoader singleton."""
    global _LOADER_INSTANCE
    with _LOADER_LOCK:
        if _LOADER_INSTANCE is None:
            _LOADER_INSTANCE = ExternalPluginLoader()
        return _LOADER_INSTANCE


def discover_external_plugins(
    plugins_dir: Path | None = None,
    configs_dir: Path | None = None,
) -> dict[str, Any]:
    """Scan plugins/ directory and register external plugins in PluginManager."""
    return get_external_plugin_loader().discover_and_load(
        plugins_dir=plugins_dir,
        configs_dir=configs_dir,
    )


def reload_external_plugins(
    plugins_dir: Path | None = None,
    configs_dir: Path | None = None,
) -> dict[str, Any]:
    """Hot-reload all external plugins from plugins/ without restarting Friday."""
    return get_external_plugin_loader().reload_all(
        plugins_dir=plugins_dir,
        configs_dir=configs_dir,
    )


def get_external_plugin_config(plugin_id: str) -> dict[str, Any]:
    """Read schema and saved config dictionary for an external plugin."""
    return get_external_plugin_loader().get_config(plugin_id)


def save_external_plugin_config(plugin_id: str, values: dict[str, Any]) -> dict[str, Any]:
    """Validate and save config dictionary for an external plugin."""
    return get_external_plugin_loader().save_config(plugin_id, values)


def clear_external_plugins_for_tests() -> None:
    """Cleanly deactivate and clear external plugins during test teardown."""
    global _LOADER_INSTANCE
    with _LOADER_LOCK:
        if _LOADER_INSTANCE is not None:
            _LOADER_INSTANCE.clear_for_tests()
            _LOADER_INSTANCE = None
