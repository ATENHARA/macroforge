"""Find the probe results the game saved and keep the newest in ``data/`` for the checkers."""
from __future__ import annotations

import json
import logging

from .errors import MacroForgeError, ValidationError
from .fetch import installed_build
from .fsutil import atomic_write_text
from .probe import api_names_text, known_api, render_report
from .savedvars import load_sv
from .settings import Settings

log = logging.getLogger(__name__)


def probe_build(probe: object) -> str:
    """The game build a probe was made on, like ``1.60.1.70291`` (empty if it does not say)."""
    build = probe.get("build") if isinstance(probe, dict) else None
    return f"{build.get('version')}.{build.get('build')}" if isinstance(build, dict) else ""


def _made_at(probe: object) -> str:
    return str(probe.get("time", "")) if isinstance(probe, dict) else ""


def saved_probe(settings: Settings, build: str = "") -> dict | None:
    """The newest probe in any account's saved variables (only of game build ``build`` if given)."""
    found = []
    for path in settings.saved_vars_files:
        try:
            probe = load_sv(path, "MacroForgeProbe")
        except (ValidationError, OSError):
            continue
        if isinstance(probe, dict) and probe and (not build or probe_build(probe) == build):
            found.append(probe)
    return max(found, key=_made_at, default=None)


def stored_probe(settings: Settings) -> dict:
    """The probe kept in ``data/probe.json`` (empty if there is none or it is damaged)."""
    try:
        probe = json.loads((settings.data / "probe.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return probe if isinstance(probe, dict) and isinstance(probe.get("build"), dict) else {}


def store_probe(settings: Settings, probe: dict) -> None:
    """Keep ``probe`` as ``data/probe.json``, and its function names as a list for the AI."""
    settings.data.mkdir(exist_ok=True)
    known = known_api(probe)
    if known:
        atomic_write_text(settings.data / "api-names.txt", api_names_text(known))
    atomic_write_text(settings.data / "probe.json", json.dumps(probe, indent=1))


def collect_probe(settings: Settings) -> bool:
    """Store a new probe of the installed game build, if the game saved one. True if it did.

    Runs unattended, so it only takes a complete result that is no older than the stored one.
    The report in ``reference/`` is left to the ``report`` command: it is a program file, and a
    changed one would stop ``update``.
    """
    try:
        game = installed_build(settings)
    except MacroForgeError:
        return False
    probe, stored = saved_probe(settings, game), stored_probe(settings)
    if probe is None or (probe_build(stored) == game and _made_at(probe) <= _made_at(stored)):
        return False
    try:
        render_report(probe)  # raises if a part is missing or malformed
    except (ValidationError, KeyError, TypeError, AttributeError) as exc:
        log.warning("the game's probe results are unusable: %s", exc)
        return False
    known, before = known_api(probe), known_api(stored)
    if known is None or (before and len(known.names) < len(before.names) / 2):
        log.warning("the game's probe results are incomplete; keeping the previous ones")
        return False
    store_probe(settings, probe)
    log.info("saved the probe results for game build %s", game)
    return True
