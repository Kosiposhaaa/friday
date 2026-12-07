"""Self-learning SKILL.md progressive skill library for Пятница (agentskills.io compatible)."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

from friday.config import PROJECT_ROOT

SKILLS_DIR: Path = PROJECT_ROOT / "skills"

_CYR_TO_LAT: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _slugify_skill_name(name: str) -> str:
    """Convert Russian/English skill name into a clean lowercase filesystem slug."""
    low = (name or "").strip().lower()
    trans = "".join(_CYR_TO_LAT.get(ch, ch) for ch in low)
    slug = re.sub(r"[^a-z0-9_-]+", "-", trans)
    slug = re.sub(r"-{2,}", "-", slug).strip("-_")
    return (slug[:48].strip("-_")) or "skill"


def _strip_yaml_quotes(val: str) -> str:
    v = (val or "").strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        return v[1:-1]
    return v


def _parse_skill_md(text: str, fallback_slug: str) -> dict[str, Any]:
    """Parse agentskills.io-style YAML frontmatter (--- ... ---) + Markdown body."""
    raw = (text or "").replace("\r\n", "\n")
    meta: dict[str, str] = {}
    body = raw.strip()

    if raw.startswith("---\n"):
        end_idx = raw.find("\n---", 4)
        if end_idx != -1:
            fm_block = raw[4:end_idx]
            body = raw[end_idx + 4 :].lstrip("\n").strip()
            for line in fm_block.splitlines():
                if ":" not in line or line.lstrip().startswith("#"):
                    continue
                k, v = line.split(":", 1)
                kl = k.strip().lower()
                if kl:
                    meta[kl] = _strip_yaml_quotes(v)

    name = meta.get("name") or fallback_slug
    description = meta.get("description") or ""
    if not description and body:
        for b_line in body.splitlines():
            clean_b = re.sub(r"^#+\s*", "", b_line).strip()
            if clean_b:
                description = clean_b[:180]
                break

    return {
        "slug": fallback_slug,
        "name": name,
        "description": description,
        "triggers": meta.get("triggers", ""),
        "updated_at": meta.get("updated_at", ""),
        "body": body,
    }


def list_skills(skills_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return metadata for all saved SKILL.md modules (progressive disclosure, no bodies)."""
    root = skills_dir or SKILLS_DIR
    out: list[dict[str, Any]] = []
    if root.is_dir():
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            entries = []

        for sub in entries:
            if not sub.is_dir():
                continue
            skill_file = sub / "SKILL.md"
            if not skill_file.is_file():
                continue
            try:
                parsed = _parse_skill_md(skill_file.read_text(encoding="utf-8"), sub.name)
                out.append(
                    {
                        "slug": parsed["slug"],
                        "name": parsed["name"],
                        "description": parsed["description"],
                        "triggers": parsed["triggers"],
                        "updated_at": parsed["updated_at"],
                        "path": str(skill_file),
                    }
                )
            except Exception:
                continue

    if skills_dir is None:
        seen_slugs = {s["slug"].lower() for s in out}
        try:
            from friday.core.plugin_manager import get_plugin_manager

            for ext_id, ext_dir in get_plugin_manager().get_enabled_external_skill_dirs():
                skill_file = ext_dir / "SKILL.md"
                if not skill_file.is_file() or ext_id.lower() in seen_slugs:
                    continue
                parsed = _parse_skill_md(skill_file.read_text(encoding="utf-8"), ext_id)
                out.append(
                    {
                        "slug": parsed["slug"],
                        "name": parsed["name"],
                        "description": parsed["description"],
                        "triggers": parsed["triggers"],
                        "updated_at": parsed["updated_at"],
                        "path": str(skill_file),
                        "plugin_id": ext_id,
                    }
                )
                seen_slugs.add(ext_id.lower())
        except Exception:
            pass
    return out


def load_skill(name_or_query: str, skills_dir: Path | None = None) -> dict[str, Any]:
    """Load the full SKILL.md instructions matching a slug, exact name, or keyword query."""
    q = (name_or_query or "").strip()
    skills = list_skills(skills_dir=skills_dir)
    if not q:
        return {"status": "not_found", "error": "Укажи название или slug навыка.", "available": [s["slug"] for s in skills]}
    if not skills:
        return {"status": "not_found", "error": "Пока нет сохранённых навыков.", "available": []}

    ql = q.lower()
    q_slug = _slugify_skill_name(q)
    chosen: dict[str, Any] | None = None

    for s in skills:
        if s["slug"].lower() == ql or s["slug"].lower() == q_slug or s["name"].lower() == ql:
            chosen = s
            break

    if chosen is None:
        q_tokens = [t for t in re.findall(r"[\wа-яА-ЯёЁ]+", ql) if len(t) >= 2]
        best_score = 0
        for s in skills:
            hay = f"{s['slug']} {s['name']} {s['description']} {s['triggers']}".lower()
            score = sum(2 if t in s["name"].lower() or t in s["slug"].lower() else 1 for t in q_tokens if t in hay)
            if ql in hay:
                score += 5
            if score > best_score:
                best_score = score
                chosen = s

    if chosen is None:
        return {
            "status": "not_found",
            "error": f"Навык '{q}' не найден.",
            "available": [s["slug"] for s in skills],
        }

    skill_file = Path(chosen["path"])
    parsed = _parse_skill_md(skill_file.read_text(encoding="utf-8"), chosen["slug"])
    return {
        "status": "ok",
        "slug": parsed["slug"],
        "name": parsed["name"],
        "description": parsed["description"],
        "triggers": parsed["triggers"],
        "updated_at": parsed["updated_at"],
        "body": parsed["body"],
        "path": str(skill_file),
    }


def save_skill(
    name: str,
    description: str,
    instructions: str,
    triggers: str = "",
    skills_dir: Path | None = None,
) -> dict[str, Any]:
    """Create or update <skills_dir>/<slug>/SKILL.md atomically."""
    clean_name = (name or "").strip()
    clean_body = (instructions or "").strip()
    if not clean_name or not clean_body:
        return {"status": "error", "error": "Нужны непустые название и инструкция (instructions)."}

    clean_desc = (description or "").strip()
    if not clean_desc:
        first_line = re.sub(r"^#+\s*", "", clean_body.splitlines()[0]).strip()
        clean_desc = first_line[:180] or clean_name
    clean_triggers = (triggers or "").strip()

    root = skills_dir or SKILLS_DIR
    slug = _slugify_skill_name(clean_name)
    skill_dir = root / slug
    skill_dir.mkdir(parents=True, exist_ok=True)
    target = skill_dir / "SKILL.md"
    updated_at = time.strftime("%Y-%m-%d %H:%M")

    def _yaml_escape(v: str) -> str:
        return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()

    content = (
        "---\n"
        f'name: "{_yaml_escape(clean_name)}"\n'
        f'description: "{_yaml_escape(clean_desc)}"\n'
        + (f'triggers: "{_yaml_escape(clean_triggers)}"\n' if clean_triggers else "")
        + f'updated_at: "{updated_at}"\n'
        "---\n\n"
        + clean_body
        + "\n"
    )
    tmp = target.with_suffix(".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)

    return {
        "status": "saved",
        "slug": slug,
        "name": clean_name,
        "description": clean_desc,
        "triggers": clean_triggers,
        "updated_at": updated_at,
        "path": str(target),
    }


def delete_skill(name_or_slug: str, skills_dir: Path | None = None) -> dict[str, Any]:
    """Safely delete a saved SKILL.md folder by slug or skill name."""
    root = (skills_dir or SKILLS_DIR).resolve()
    q = (name_or_slug or "").strip()
    if not q or not root.is_dir():
        return {"status": "not_found", "error": f"Навык '{q}' не найден."}

    skills = list_skills(skills_dir=root)
    ql = q.lower()
    q_slug = _slugify_skill_name(q)
    target_slug = ""
    for s in skills:
        if s["slug"].lower() == ql or s["slug"].lower() == q_slug or s["name"].lower() == ql:
            target_slug = s["slug"]
            break

    if not target_slug:
        return {"status": "not_found", "error": f"Навык '{q}' не найден."}

    skill_dir = (root / target_slug).resolve()
    if not skill_dir.is_relative_to(root) or skill_dir == root:
        return {"status": "error", "error": "Недопустимый путь навыка."}

    skill_file = skill_dir / "SKILL.md"
    if skill_file.is_file():
        skill_file.unlink()
    try:
        if skill_dir.is_dir() and not any(skill_dir.iterdir()):
            skill_dir.rmdir()
    except OSError:
        pass
    return {"status": "deleted", "slug": target_slug}


def format_skills_catalog_for_prompt(max_items: int = 20, skills_dir: Path | None = None) -> str:
    """Build compact progressive-disclosure skill index for system prompt (empty if no skills)."""
    skills = list_skills(skills_dir=skills_dir)
    if not skills:
        return ""
    lines = [
        "\nВыученные навыки (SKILL.md — перед повторением похожей сложной задачи вызови `memory(action=\"skill_load\", key=\"<slug>\")`):"
    ]
    for s in skills[:max_items]:
        trig = f" [триггеры: {s['triggers']}]" if s.get("triggers") else ""
        desc = (s.get("description") or s["name"])[:140]
        lines.append(f"- {s['slug']}: {desc}{trig}")
    return "\n".join(lines)
