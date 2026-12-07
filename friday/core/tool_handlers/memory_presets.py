"""Handlers for `memory` and `presets` tool facades."""

from __future__ import annotations

import json
from typing import Any

from friday.core.tool_handlers.registry import register_facade_action


# --- memory handlers ---
def _mem_remember(tf: Any, *, key: str = "", fact: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.save_memory_fact(key=key, fact=fact, source="user")


def _mem_forget(tf: Any, *, key: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.delete_memory_fact(key=key)


def _mem_search(tf: Any, *, query: str = "", key: str = "", **_kw: Any) -> dict[str, Any]:
    matches = tf.search_memories(query=query or key)
    return {"query": query or key, "count": len(matches), "matches": matches}


def _mem_profile_get(tf: Any, **_kw: Any) -> dict[str, Any]:
    return {"status": "ok", "profile": tf.load_user_profile()}


def _mem_profile_set(tf: Any, *, key: str = "", query: str = "", fact: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.update_profile_field(field=key or query, value=fact)


def _mem_episode_save(tf: Any, *, key: str = "", fact: str = "", query: str = "", **_kw: Any) -> dict[str, Any]:
    raw_fact = (fact or query or "").strip()
    if raw_fact.startswith("{"):
        try:
            parsed = json.loads(raw_fact)
            if isinstance(parsed, dict):
                return tf.record_episode(
                    category=str(parsed.get("category") or key or "общее"),
                    place=str(parsed.get("place") or ""),
                    service=str(parsed.get("service") or ""),
                    price=str(parsed.get("price") or ""),
                    address=str(parsed.get("address") or ""),
                    contact=str(parsed.get("contact") or ""),
                    notes=str(parsed.get("notes") or ""),
                )
        except Exception:
            pass
    return tf.record_episode(category=key or "общее", place=raw_fact)


def _mem_episode_search(tf: Any, *, query: str = "", key: str = "", **_kw: Any) -> dict[str, Any]:
    matches = tf.search_episodes(query=query or key)
    return {"query": query or key, "count": len(matches), "episodes": matches}


def _mem_skill_list(tf: Any, **_kw: Any) -> dict[str, Any]:
    skills = tf.list_skills()
    return {"status": "ok", "count": len(skills), "skills": skills}


def _mem_skill_load(tf: Any, *, key: str = "", query: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.load_skill(key or query)


def _mem_skill_save(tf: Any, *, key: str = "", fact: str = "", query: str = "", **_kw: Any) -> dict[str, Any]:
    raw_f = (fact or "").strip()
    s_name = (key or query or "").strip()
    s_desc = ""
    s_instr = raw_f
    s_triggers = ""
    if raw_f.startswith("{"):
        try:
            parsed = json.loads(raw_f)
            if isinstance(parsed, dict):
                s_name = str(parsed.get("name") or s_name).strip()
                s_desc = str(parsed.get("description") or "").strip()
                s_instr = str(parsed.get("instructions") or parsed.get("body") or "").strip()
                s_triggers = str(parsed.get("triggers") or "").strip()
        except Exception:
            pass
    elif "\n---\n" in raw_f:
        first_part, rest_part = raw_f.split("\n---\n", 1)
        s_desc = first_part.strip()
        s_instr = rest_part.strip()
    return tf.save_skill(name=s_name, description=s_desc, instructions=s_instr, triggers=s_triggers)


def _mem_skill_delete(tf: Any, *, key: str = "", query: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.delete_skill(key or query)


def _mem_session_search(tf: Any, *, query: str = "", key: str = "", **_kw: Any) -> dict[str, Any]:
    hits = tf.search_sessions(query=query or key)
    return {"query": query or key, "count": len(hits), "matches": hits}


def _mem_recall_search(tf: Any, *, query: str = "", key: str = "", fact: str = "", **_kw: Any) -> dict[str, Any]:
    days_v: int | None = None
    if (fact or "").strip().isdigit():
        days_v = max(1, min(90, int((fact or "").strip())))
    return tf.search_recall(query=query or key, days=days_v)


def _mem_recall_next(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.next_recall_candidate()


def _mem_recall_recent(tf: Any, *, fact: str = "", **_kw: Any) -> dict[str, Any]:
    days_v = max(1, min(90, int((fact or "").strip()))) if (fact or "").strip().isdigit() else 2
    items = tf.recent_recall(days=days_v)
    return {"status": "ok", "count": len(items), "matches": items}


# --- presets handlers ---
def _pre_save(tf: Any, *, name: str = "", steps_json: str = "", triggers_csv: str = "", reply: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.save_user_routine(
        name=name,
        steps_json=steps_json,
        triggers_csv=triggers_csv,
        reply=reply if reply.strip() else None,
    )


def _pre_run(tf: Any, *, name: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.execute_user_routine(name=name)


def _pre_delete(tf: Any, *, name: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.delete_user_routine(name=name)


def _pre_list(tf: Any, **_kw: Any) -> dict[str, Any]:
    p = tf.load_presets()
    return {"status": "ok", "count": len(p), "presets": p}


def _pre_record_start(tf: Any, *, name: str = "", triggers_csv: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.start_macro_recording(name=name, triggers_csv=triggers_csv, source="presets_facade")


def _pre_record_stop(tf: Any, *, name: str = "", triggers_csv: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.stop_macro_recording(
        name=name,
        triggers_csv=triggers_csv,
        save=True,
        use_llm=True,
        source="presets_facade",
    )


def _pre_record_cancel(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.cancel_macro_recording(source="presets_facade")


def _pre_record_status(tf: Any, **_kw: Any) -> dict[str, Any]:
    return {"status": "ok", **tf.get_macro_recorder_status()}


def register_handlers() -> None:
    """Register all `memory` and `presets` facade actions."""
    register_facade_action("memory", "remember", _mem_remember)
    register_facade_action("memory", "forget", _mem_forget)
    register_facade_action("memory", "search", _mem_search)
    register_facade_action("memory", "profile_get", _mem_profile_get)
    register_facade_action("memory", "profile_set", _mem_profile_set)
    register_facade_action("memory", "episode_save", _mem_episode_save)
    register_facade_action("memory", "episode_search", _mem_episode_search)
    register_facade_action("memory", "skill_list", _mem_skill_list)
    register_facade_action("memory", "skill_load", _mem_skill_load)
    register_facade_action("memory", "skill_save", _mem_skill_save)
    register_facade_action("memory", "skill_delete", _mem_skill_delete)
    register_facade_action("memory", "session_search", _mem_session_search)
    register_facade_action("memory", "recall_search", _mem_recall_search, plugin_id="local_recall")
    register_facade_action("memory", "recall_next", _mem_recall_next, plugin_id="local_recall")
    register_facade_action("memory", "recall_recent", _mem_recall_recent, plugin_id="local_recall")

    register_facade_action("presets", "save", _pre_save)
    register_facade_action("presets", "run", _pre_run)
    register_facade_action("presets", "delete", _pre_delete)
    register_facade_action("presets", "list", _pre_list)
    register_facade_action("presets", ("record_start", "start_record", "record"), _pre_record_start, plugin_id="macro_recorder")
    register_facade_action("presets", ("record_stop", "stop_record", "finish_record", "save_record"), _pre_record_stop, plugin_id="macro_recorder")
    register_facade_action("presets", ("record_cancel", "cancel_record"), _pre_record_cancel, plugin_id="macro_recorder")
    register_facade_action("presets", "record_status", _pre_record_status, plugin_id="macro_recorder")
