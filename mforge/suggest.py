"""The macro ideas and script examples the in-game window offers, checked before they ship.

``suggestions.toml`` holds hand-written entries. Each one goes through the same checks as an
AI-written macro (length, characters, blocked commands, known commands, conditionals and spell names
for its class), and a script through the script checker. An entry that fails is left out and
reported in ``Suggestions.problems`` instead of reaching the game.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from .assets import load_toml
from .checker import ALWAYS_KNOWN_SPELLS, check_macro, known_sets, spell_names_in
from .errors import MacroForgeError, ValidationError
from .icons import load_icons, resolve_icon
from .luacheck import check_script_body
from .probe import load_known_api
from .settings import Settings
from .spells import class_spells, load_spells, read_csv
from .validate import check_blocked, clean_macro, has_bad_chars

CLASSES = ("DRUID", "HUNTER", "MAGE", "PALADIN", "PRIEST", "ROGUE", "SHAMAN", "WARLOCK", "WARRIOR")
MAX_WHY = 120  # the card has room for about two lines
_EXAMPLE = re.compile(r"### ([^\n]+)\n```\n(/run [^\n]*)\n```")


@dataclass
class Suggestions:
    """What passed the checks (``macros`` by class token, then ``scripts``) and what did not."""

    macros: dict[str, list[dict]] = field(default_factory=dict)
    scripts: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _text(entry: dict, key: str, limit: int | None = None) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{key} must be non-empty text")
    if has_bad_chars(value) or "|" in value or (limit and len(value) > limit):
        raise ValidationError(f"{key} has a bad character or is longer than {limit}")
    return value


def _class_levels(settings: Settings, cls: str, tools: dict) -> dict[str, int]:
    """``{lowercase spell name: lowest level}`` of a class (0: no trainer level is recorded)."""
    if cls not in tools["levels"]:
        levels: dict[str, int] = {}
        for row in class_spells(settings.data, cls, tools["read"]):
            key, level = row["name"].lower(), row["level"]
            levels[key] = min(levels.get(key) or 999, level) if level > 0 else levels.get(key, 0)
        tools["levels"][cls] = levels
    return tools["levels"][cls]


def _check_macro(settings: Settings, entry: dict, tools: dict) -> dict:
    cls = entry.get("class")
    if cls not in CLASSES:
        raise ValidationError(f"class must be one of {', '.join(CLASSES)}")
    name, body = clean_macro(entry.get("name"), entry.get("body"))
    check_blocked(name, body, settings.blocked_commands)
    why = _text(entry, "why", MAX_WHY)
    icon = resolve_icon(entry.get("icon"), tools["icons"], tools["spells"])
    levels = _class_levels(settings, cls, tools)
    # no "other spells" allowance: an idea may only use its own class's spells
    findings = check_macro({"name": name, "body": body}, set(levels) | ALWAYS_KNOWN_SPELLS, set(),
                           tools["commands"], tools["conditionals"], tools["verified"])
    if findings:
        raise ValidationError("; ".join(f.text for f in findings))
    # the level at which its spells are all available
    level = max((levels.get(n.lower(), 0) for n in spell_names_in(body)), default=0)
    return {"name": name, "icon": icon, "level": level, "why": why, "body": body}


def _examples(settings: Settings) -> dict[str, str]:
    path = settings.root / "reference" / "script-examples.md"
    try:
        return dict(_EXAMPLE.findall(path.read_text(encoding="utf-8")))
    except OSError as exc:
        raise ValidationError(f"cannot read {path.name}: {exc.strerror}") from exc


def _check_script(settings: Settings, entry: dict, tools: dict) -> dict:
    title = _text(entry, "example")
    body = tools["examples"].get(title)
    if body is None:
        raise ValidationError(f"no example titled {title!r} in script-examples.md")
    name, body = clean_macro(entry.get("name"), body)
    check_script_body(body, max_actions=settings.script_max_actions, known=tools["api"])
    return {"name": name, "icon": resolve_icon(entry.get("icon"), tools["icons"], tools["spells"]),
            "why": _text(entry, "why", MAX_WHY), "body": body, "script": True}


_checked: dict[str, tuple] = {}  # the last result and what it was made from (see below)


def _inputs(settings: Settings) -> tuple:
    """Everything the check of the shipped ideas depends on, as a value that can be compared."""
    files = [*sorted(settings.data.glob("*.csv")), settings.data / "probe.json",
             settings.saved_vars_file, settings.root / "reference" / "script-examples.md"]
    stamps = []
    for path in files:
        try:
            info = path.stat()
            stamps.append((str(path), info.st_mtime_ns, info.st_size))
        except OSError:
            stamps.append((str(path), 0, -1))
    return tuple(stamps), settings.blocked_commands, settings.script_max_actions


def load_suggestions(settings: Settings, raw: dict | None = None) -> Suggestions:
    """Check every entry of ``suggestions.toml`` (or ``raw``, for tests) and keep the good ones.

    Checking the shipped ideas takes seconds and the watcher builds twice per request, so the last
    result is kept until the game data, the probe or the settings change.
    """
    if raw is not None:
        return _check_all(settings, raw)
    inputs = _inputs(settings)
    if _checked.get("inputs") != inputs:
        _checked.update(result=_check_all(settings, load_toml("suggestions.toml")), inputs=inputs)
    return _checked["result"]


def _check_all(settings: Settings, raw: dict) -> Suggestions:
    """Check every entry of ``raw``."""
    result = Suggestions()
    try:
        commands, conditionals, verified = known_sets(settings, agent_mode=True)
        tools = {"icons": load_icons(settings.data), "spells": load_spells(settings.data),
                 "commands": commands, "conditionals": conditionals, "verified": verified,
                 "levels": {}, "read": lru_cache(maxsize=None)(read_csv),
                 "api": load_known_api(settings.data),
                 "examples": _examples(settings)}
    except MacroForgeError as exc:
        result.problems.append(f"no suggestions were built: {exc}")
        return result
    for kind, check in (("macro", _check_macro), ("script", _check_script)):
        for entry in raw.get(kind, []):
            label = entry.get("name", "?") if isinstance(entry, dict) else "?"
            try:
                if not isinstance(entry, dict):
                    raise ValidationError("an entry must be a table")
                good = check(settings, entry, tools)
            except MacroForgeError as exc:
                result.problems.append(f"{kind} idea {label!r} left out: {exc}")
                continue
            if kind == "macro":
                result.macros.setdefault(entry["class"], []).append(good)
            else:
                result.scripts.append(good)
    return result
