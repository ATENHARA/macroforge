"""The request watcher: answers in-game ``/mf ask`` requests.

Two ways in: the addon draws the request as a data strip and takes a screenshot (no reload; see
``shots.py``), or it saves the request to SavedVariables and the UI reloads. The watcher then runs
the agent in a sandbox, validates the macros it produced, rebuilds and installs, and ships a reply
that the addon picks up from a spare slot (or the next ``/mf live``).
"""
from __future__ import annotations

import csv
import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import agent as agent_mod
from . import llm
from .assets import load_toml
from .checker import check_spec
from .errors import MacroForgeError, ValidationError
from .fsutil import atomic_write_bytes, atomic_write_text, system_exe
from .install import build_addon, install, refresh_replies
from .probestore import collect_probe
from .savedvars import load_sv, read_sv
from .settings import Settings
from .shots import (GIVE_UP_SECONDS, STALE_LOOK_LIMIT, ShotScanner, cleanup, read_request,
                    retry_stuck)
from .spec import (changed_macros, check_removals, describe_changes, diff_specs, load_spec,
                   new_entries, overflow_to_account, read_spec, rebase_changes, resolve_spec,
                   settle_removals, touched_macros)
from .validate import (SCOPES, Request, check_blocked, clean_macro, parse_request,
                       sanitize_reply)

log = logging.getLogger("mforge.watcher")

HOUR = 3600
MAX_BACKUPS = 50
MAX_HANDLED = 1000  # answered request ids remembered (the newest)
MAX_REPLIES_KEPT = 20
MAX_REQUEST_AGE = 24 * HOUR  # a saved request older than this is not run any more
TIME_IDS_FROM = 10**11  # the addon's request ids are the time in 1/100 s; smaller ones are not


# -- single-instance lock ---------------------------------------------------------------------

def pid_running(pid: int) -> bool:
    """True if a process with exactly this id exists."""
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    out = subprocess.run([system_exe("tasklist.exe"), "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, check=False).stdout
    return any(len(row) > 1 and row[1].strip() == str(pid) for row in csv.reader(out.splitlines()))


def process_started(pid: int) -> float | None:
    """When a process of this user started (seconds since 1970), or None if that is unknown."""
    if sys.platform != "win32":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
    finally:
        kernel.CloseHandle(handle)
    ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    return ticks / 10**7 - 11_644_473_600  # 100 ns steps since 1601


def lock_is_live(path: Path, pid: int) -> bool:
    """True if ``pid`` runs and may be the watcher that wrote the pid file at ``path``.

    Windows reuses process ids, so after a restart the number in an old file can belong to any
    other program. A process that started after the file was written did not write it.
    """
    if not pid_running(pid):
        return False
    started, written = process_started(pid), _mtime(path)
    return started is None or written is None or started <= written + 5


class WatcherLock:
    """A pid file created atomically; a stale one (dead process) is taken over."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _holder(self) -> int | None:
        try:
            return int(self.path.read_text().strip())
        except (OSError, ValueError):
            return None

    def acquire(self) -> None:
        """Take the lock or raise if a live watcher already holds it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in range(3):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                holder = self._holder()
                if holder is not None and holder != os.getpid() \
                        and lock_is_live(self.path, holder):
                    raise MacroForgeError(f"a watcher is already running (pid {holder})") from None
                self.path.unlink(missing_ok=True)  # stale: the holder is gone
                continue
            with os.fdopen(fd, "w") as handle:
                handle.write(str(os.getpid()))
            return
        raise MacroForgeError("could not take the watcher lock")

    def release(self) -> None:
        """Remove the lock file, but only if this process created it."""
        if self._holder() == os.getpid():
            self.path.unlink(missing_ok=True)

    def __enter__(self) -> "WatcherLock":
        self.acquire()
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


# -- persisted state ----------------------------------------------------------------------------

@dataclass
class WatchState:
    """Request ids already answered and the times of recent runs (for the hourly limit)."""

    path: Path
    handled: set[int] = field(default_factory=set)
    recent: list[float] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "WatchState":
        """Read the state file; a missing or damaged file gives an empty state."""
        state = cls(Path(path))
        try:
            raw = json.loads(state.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return state
        if isinstance(raw, list):  # older format: just the ids
            raw = {"handled": raw}
        if isinstance(raw, dict):
            handled, recent = raw.get("handled"), raw.get("recent")
            if isinstance(handled, list):
                state.handled = {i for i in handled if isinstance(i, int)}
            if isinstance(recent, list):
                state.recent = [t for t in recent if isinstance(t, (int, float))]
        return state

    def save(self) -> None:
        """Write the state atomically."""
        # request ids grow with time, so the newest are the ones that can still come back
        self.handled = set(sorted(self.handled)[-MAX_HANDLED:])
        payload = {"handled": sorted(self.handled), "recent": self.recent}
        atomic_write_text(self.path, json.dumps(payload))

    def rate_limited(self, limit: int, now: float) -> bool:
        """True if ``limit`` runs already happened in the last hour."""
        self.recent = [t for t in self.recent if now - t < HOUR]
        return len(self.recent) >= limit


# -- request handling -----------------------------------------------------------------------

def load_replies(settings: Settings) -> list[dict]:
    """Replies kept in ``data/replies.json`` (ids are checked; anything odd is dropped)."""
    path = settings.data / "replies.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in raw if isinstance(r, dict) and isinstance(r.get("id"), int)
            and isinstance(r.get("text"), str)] if isinstance(raw, list) else []


def audit(settings: Settings, entry: dict) -> None:
    """Append one JSON line to ``data/watch.log`` (request text is already length-limited)."""
    settings.data.mkdir(exist_ok=True)
    entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}
    with open(settings.data / "watch.log", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def backup_spec(settings: Settings) -> Path:
    """Copy ``macros.json`` to ``data/backups/`` (keeps the newest few)."""
    folder = settings.data / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"macros-{time.strftime('%Y%m%d-%H%M%S')}.json"
    atomic_write_bytes(dest, settings.spec.read_bytes())
    for old in sorted(folder.glob("macros-*.json"))[:-MAX_BACKUPS]:
        old.unlink(missing_ok=True)
    return dest


def _content(path: Path) -> tuple | None:
    """The macros and removals in a ``macros.json`` file, or None if it cannot be read."""
    try:
        spec = read_spec(path)
    except (MacroForgeError, OSError):
        return None
    return spec["macros"], spec.get("remove", [])


def rollback(settings: Settings) -> tuple[Path, Path]:
    """Restore the newest backup that differs from ``macros.json``.

    There is a backup for every request, also for questions that changed nothing, so the newest one
    is often identical. Backups newer than the current content are skipped, so running it again
    goes one step further back. Returns the backup used and the copy of the replaced file.
    """
    folder = settings.data / "backups"
    backups = sorted(folder.glob("macros-*.json"), reverse=True) if folder.exists() else []
    if not backups:
        raise ValidationError("no backups yet")
    contents = [_content(path) for path in backups]
    current = _content(settings.spec)
    start = contents.index(current) if current is not None and current in contents else 0
    for path, content in list(zip(backups, contents))[start:]:
        if content is None or content == current:
            continue
        kept = folder / f"undone-{time.strftime('%Y%m%d-%H%M%S')}.json"
        if settings.spec.exists():
            atomic_write_bytes(kept, settings.spec.read_bytes())
        atomic_write_bytes(settings.spec, path.read_bytes())
        for old in sorted(folder.glob("undone-*.json"))[:-MAX_BACKUPS]:
            old.unlink(missing_ok=True)
        return path, kept
    raise ValidationError("nothing older to go back to")


def remember_class(settings: Settings, req: Request) -> None:
    """Record the requester's class in ``macros.json`` so ``check`` can verify spell names."""
    spec = read_spec(settings.spec)
    classes = spec.setdefault("classes", {})
    if classes.get(req.char) != req.cls:
        classes[req.char] = req.cls
        atomic_write_text(settings.spec, json.dumps(spec, indent=2) + "\n")


def _confirmed(text: str) -> bool:
    """Did the player write the word CONFIRM in the request (any case, as a word of its own)?"""
    return re.search(r"\bconfirm\b", text, re.I) is not None


def _evaluate(settings: Settings, candidate_text: str, mode: str = "macro", text: str = "",
              scope: str = "", char: str = "") -> tuple[dict, int, str]:
    """Validate the agent's macros.json against the current one.

    Returns the parsed spec, the number of soft warnings (unknown spell names, unusable icons) and a
    one-line description of what changed that is computed here, not taken from the model's reply.
    ``text`` is the player's request: removing, editing or leaving out ``confirm_changes_at`` or
    more macros at once needs the word CONFIRM in it, so one loose sentence cannot wipe out a macro
    collection.
    The spec comes back with any unusable icon replaced by the default one, and with every NEW macro
    saved where the player chose (``scope`` ``char`` for ``char``'s own macros, ``account`` for all
    characters; empty leaves it as the model wrote it). Existing macros stay where they are. A new
    macro that would put its character over ``max_char_macros`` is saved account-wide instead.
    """
    try:
        candidate = json.loads(candidate_text)
    except (ValueError, RecursionError) as exc:
        raise ValidationError(f"macros.json is not valid JSON: {str(exc)[:80]}") from None
    if not isinstance(candidate, dict) or not isinstance(candidate.get("macros"), list):
        raise ValidationError("macros.json must be an object with a 'macros' list")
    current = read_spec(settings.spec)
    fresh = new_entries(current, candidate)
    for entry in fresh if scope in SCOPES else []:
        if scope == "account":
            entry.pop("char", None)
        else:
            entry["char"] = char
    settle_removals(current, candidate)
    moved = overflow_to_account(candidate, fresh, settings.max_char_macros,
                                settings.max_account_macros)
    settle_removals(current, candidate)  # a moved macro may have been removed account-wide before
    check_removals(current, candidate)
    for entry in changed_macros(current, candidate):  # a request may only make what it asked for
        is_script = entry.get("kind") == "script"
        if mode == "script" and not is_script:
            raise ValidationError("a script request may only add or change scripts "
                                  '(entries with "kind": "script")')
        if mode != "script" and is_script:
            raise ValidationError("scripts can only be made with /mf script")
    changed = changed_macros(current, candidate)
    icon_notes: list[str] = []
    resolve_spec(candidate, settings, icon_notes=icon_notes)  # everything must be valid
    for entry in changed:  # the agent-only rules apply to what it changed, not to your own macros
        if entry.get("kind") != "script":
            name, body = clean_macro(entry.get("name"), entry.get("body"))
            check_blocked(name, body, settings.blocked_commands)
    findings, _verified = check_spec(settings, candidate, agent_mode=True)
    mine = {entry.get("name") for entry in changed}
    findings = [(name, f) for name, f in findings if name in mine]
    hard = [f"[{name}] {f.text}" for name, f in findings if f.kind != "spell"]
    if hard:
        raise ValidationError("; ".join(hard)[:250])
    changes = diff_specs(current, candidate)
    touched = touched_macros(current, candidate)  # macros the answer merely left out count too
    if len(touched) >= settings.confirm_changes_at and not _confirmed(text):
        raise ValidationError(
            f"That would remove or change {len(touched)} of your macros "
            f"({', '.join(touched)[:100]}). Nothing was changed. If you really want that, ask "
            "again and include the word CONFIRM.")
    summary = describe_changes(changes)
    if moved:
        summary += f"; character macros full, saved account-wide: {', '.join(moved)[:80]}"
    return candidate, len(findings) + len(icon_notes), summary


def _rebased(base: dict, spec_text: str, current: dict) -> str:
    """The AI's ``macros.json`` with edits made on the PC while it was working put back in."""
    if current == base:
        return spec_text
    try:
        candidate = json.loads(spec_text)
    except (ValueError, RecursionError):
        return spec_text  # ``_evaluate`` rejects it with a clear message
    if not isinstance(candidate, dict) or not isinstance(candidate.get("macros"), list) \
            or not isinstance(candidate.get("remove", []), list):
        return spec_text
    return json.dumps(rebase_changes(base, candidate, current), indent=2)


def accept_answer(settings: Settings, req: Request, base: dict,
                  spec_text: str) -> tuple[bool, int, str]:
    """Check the AI's answer to ``req`` and save it. Returns (changed, warnings, summary).

    ``base`` is what ``macros.json`` held when the AI started. If the file is edited while the
    answer is being checked, the check runs again on the new content.
    """
    for _attempt in range(3):
        current = read_spec(settings.spec)
        text = _rebased(base, spec_text, current)
        candidate, warnings, summary = _evaluate(settings, text, req.mode, req.text, req.scope,
                                                 req.char)
        if candidate == current:
            return False, warnings, summary
        if read_spec(settings.spec) == current:
            unchanged = candidate == json.loads(text)  # keep the AI's own formatting
            atomic_write_text(settings.spec, text if unchanged
                              else json.dumps(candidate, indent=2))
            return True, warnings, summary
    raise ValidationError("macros.json keeps changing on the PC; please ask again")


def _ship(settings: Settings, replies: list[dict]) -> str:
    """Build and install the macros and ``replies``. Returns what went wrong, or an empty text.

    If the macros cannot be built, the replies still go out with the macros of the last build.
    """
    try:
        try:
            build_addon(settings, load_spec(settings), replies)
        except MacroForgeError as exc:
            refresh_replies(settings, replies)
            install(settings)
            return str(exc)
        install(settings)
    except (MacroForgeError, OSError) as exc:
        return str(exc)
    return ""


ACK_TEXT = "Got your request, working on it..."


def publish_ack(settings: Settings, req_id: int) -> None:
    """Tell the game we have the request (a ``pending`` reply: it does not count as the answer)."""
    replies = [r for r in load_replies(settings) if not r.get("pending")]
    replies.append({"id": int(time.time() * 100), "req": req_id, "text": ACK_TEXT,
                    "pending": True})
    try:
        atomic_write_text(settings.data / "replies.json", json.dumps(replies, indent=1))
    except OSError as exc:
        log.warning("could not save the acknowledgement: %s", exc)
        return
    problem = _ship(settings, replies)
    if problem:
        log.warning("problem while sending the acknowledgement: %s", problem)


def publish(settings: Settings, req_id: int, reply: str) -> str:
    """Store the reply, rebuild and install so it ships with the data. Returns the final reply."""
    replies = [r for r in load_replies(settings) if not r.get("pending")]
    entry = {"id": int(time.time() * 100), "req": req_id, "text": sanitize_reply(reply)}
    replies.append(entry)
    del replies[:-MAX_REPLIES_KEPT]
    path = settings.data / "replies.json"
    atomic_write_text(path, json.dumps(replies, indent=1))
    problem = _ship(settings, replies)
    if problem:
        entry["text"] = sanitize_reply(f"{reply} [build failed: {problem[:120]}]")
        atomic_write_text(path, json.dumps(replies, indent=1))
    return entry["text"]


def default_runner(settings: Settings) -> Callable:
    """The function that turns a request into macros: the Claude CLI or an OpenAI-style endpoint."""
    if settings.agent_backend == "openai":
        def run(settings: Settings, req: Request, export: dict | None):
            """Ask the chat model; its answer is checked for the kind of request it answers."""
            return llm.run_chat(settings, req, export,
                                check=lambda answer: _evaluate(settings, answer, req.mode,
                                                                   req.text, req.scope, req.char))
        return run
    return agent_mod.run_agent


def handle_request(settings: Settings, raw: object, export: dict | None, state: WatchState,
                   runner: Callable | None = None,
                   now: Callable[[], float] = time.time) -> str | None:
    """Answer one request. Returns the reply sent to the game, or None if it was ignored."""
    allowed = frozenset(load_toml("classes.toml")["classes"])
    try:
        req = parse_request(raw, allowed, settings.max_request_chars)
    except ValidationError as exc:
        req_id = raw.get("id") if isinstance(raw, dict) else None
        log.warning("invalid request ignored: %s", exc)
        audit(settings, {"req": req_id if isinstance(req_id, int) else None, "rejected": str(exc),
                         "text": str(raw.get("text", ""))[:500] if isinstance(raw, dict) else ""})
        if isinstance(req_id, int) and not isinstance(req_id, bool) and req_id > 0:
            return publish(settings, req_id, f"Request rejected: {exc}")
        return None
    log.info("request %s from %s: %r", req.id, req.char, req.text[:100])
    started = now()
    usage: dict = {}
    changed = False
    backup_name = ""
    if state.rate_limited(settings.max_requests_per_hour, started):
        reply = f"Rate limit: {settings.max_requests_per_hour} requests per hour. Try again later."
    else:
        state.recent.append(started)
        state.save()
        publish_ack(settings, req.id)
        try:
            remember_class(settings, req)
            backup_name = backup_spec(settings).name
            base = read_spec(settings.spec)
            result = (runner or default_runner(settings))(settings, req, export)
            usage = result.usage
            reply = agent_mod.extract_reply(result.text)
            changed, warnings, summary = accept_answer(settings, req, base, result.spec_text)
            reply = f"[{summary}] {reply}"
            if warnings:
                reply += f" (check: {warnings} warning(s), see PC console)"
        except agent_mod.AgentTimeout:
            reply = f"Timed out after {settings.agent_timeout_seconds}s; no macros changed."
        except (MacroForgeError, OSError) as exc:
            reply = f"Rejected, nothing changed: {str(exc)[:250]}"
        except Exception:  # noqa: BLE001 - whatever went wrong, the game still gets an answer
            log.exception("request %s failed", req.id)
            reply = "Something went wrong on the PC; nothing was changed (see data/watcher.log)."
    reply = publish(settings, req.id, reply)
    audit(settings, {"req": req.id, "char": req.char, "text": req.text, "reply": reply,
                     "changed": changed, "backup": backup_name, **usage})
    log.info("reply: %s", reply)
    return reply


def _mtime(path: Path) -> float | None:
    """Modification time of a file, or None if it is missing."""
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _name_parts(name: object) -> list[str]:
    """The words of a character name (``Testy-Mage`` and ``testy mage`` give the same words)."""
    return re.findall(r"[a-z0-9]+", str(name).lower())


def export_is_for(data: object, char: str) -> bool:
    """Does this export name the character? (The game may leave the surname out.)"""
    if not isinstance(data, dict):
        return False
    wanted, first = _name_parts(char), _name_parts(data.get("char", ""))
    return bool(wanted and first and wanted[:len(first)] == first)


def find_export(settings: Settings, char: str) -> dict | None:
    """The exported spellbook of this character, searching every account's saved data.

    None if no export names the character: another character's spells would mislead the AI.
    """
    for path in settings.saved_vars_files:
        try:
            data = load_sv(path, "MacroForgeExport")
        except (ValidationError, OSError):
            continue
        if export_is_for(data, char):
            return data
    return None


def _too_old(req_id: int, now: float) -> bool:
    """Was this request made more than ``MAX_REQUEST_AGE`` ago? (Its id is the time.)"""
    return req_id >= TIME_IDS_FROM and now - req_id / 100 > MAX_REQUEST_AGE


def process_new_requests(settings: Settings, state: WatchState,
                         runner: Callable | None = None,
                         now: Callable[[], float] = time.time) -> int:
    """Handle every unanswered request in the saved variables of every account. Returns how many."""
    handled = 0
    expired: list[int] = []
    for path in settings.saved_vars_files:
        try:
            saved = read_sv(path)
        except (ValidationError, OSError) as exc:
            log.warning("cannot read saved variables: %s", exc)
            continue
        requests, export = saved.get("MacroForgeRequests"), saved.get("MacroForgeExport")
        if isinstance(requests, dict):
            requests = list(requests.values())
        if not isinstance(requests, list):
            continue
        for raw in requests:
            req_id = raw.get("id") if isinstance(raw, dict) else None
            if not isinstance(req_id, int) or isinstance(req_id, bool) or req_id in state.handled:
                continue
            if _too_old(req_id, now()):
                log.info("request %s is more than a day old; not run", req_id)
                expired.append(req_id)
                state.handled.add(req_id)
                continue
            try:
                char = raw.get("char")
                export_data = export if export_is_for(export, char) \
                    else find_export(settings, char)
                handle_request(settings, raw, export_data, state, runner, now)
                handled += 1
            except Exception:  # the watcher must survive anything a single request does
                log.exception("request %s failed", req_id)
            finally:
                state.handled.add(req_id)
                state.save()
    if expired:  # one answer (for the newest) is enough: the game then stops waiting for all
        state.save()
        publish(settings, max(expired), "That request was more than a day old, so it was not "
                                        "run. Ask again if you still want it.")
    return handled


def process_new_shots(settings: Settings, state: WatchState, scanner: ShotScanner,
                      runner: Callable | None = None,
                      now: Callable[[], float] = time.time) -> int:
    """Handle requests that arrived as screenshots. Returns how many ran."""
    handled = 0
    retry_stuck(scanner)

    def tidy(path: Path) -> None:
        """Delete a handled request picture; a file the game still holds is retried later."""
        if settings.delete_request_shots:
            for left in cleanup(path):
                log.warning("could not delete %s yet; will retry", left.name)
                scanner.stuck[left] = 0

    fresh = scanner.fresh_files(now())  # also sorts out the old pictures (scanner.stale)
    old, scanner.stale = scanner.stale[:STALE_LOOK_LIMIT], scanner.stale[STALE_LOOK_LIMIT:]
    for path in old:  # a request sent while the watcher was off will never be answered: tidy up
        try:
            read_request(path)
        except (ValidationError, OSError):
            continue  # not one of ours: someone's own screenshot, left alone
        log.info("removing the old request picture %s (it was never answered)", path.name)
        tidy(path)
    for path in fresh:
        try:
            mtime = path.stat().st_mtime
            raw = read_request(path)
        except (ValidationError, OSError) as exc:
            if now() - _mtime_or_now(path, now) > GIVE_UP_SECONDS:
                scanner.seen[path.name] = _mtime_or_now(path, now)  # not one of ours
                log.debug("skipping %s: %s", path.name, exc)
            continue
        scanner.seen[path.name] = mtime
        req_id = raw["id"]
        if req_id in state.handled:
            tidy(path)  # a second picture of a request that was already answered
            continue
        try:
            handle_request(settings, raw, find_export(settings, raw["char"]), state, runner, now)
            handled += 1
        except Exception:  # the watcher must survive anything a single request does
            log.exception("request %s failed", req_id)
        finally:
            state.handled.add(req_id)
            state.save()
            tidy(path)
    return handled


def _mtime_or_now(path: Path, now: Callable[[], float]) -> float:
    """Modification time of a file, or the current time if it vanished."""
    try:
        return path.stat().st_mtime
    except OSError:
        return now()


def configure_logging(settings: Settings) -> None:
    """Log to the console, or to ``data/watcher.log`` when started hidden (no console)."""
    root = logging.getLogger("mforge")
    if root.handlers:
        return
    if sys.stdout is None:
        settings.data.mkdir(exist_ok=True)
        handler: logging.Handler = logging.FileHandler(settings.data / "watcher.log",
                                                       encoding="utf-8")
    else:
        handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def run_watcher(settings: Settings, runner: Callable | None = None,
                sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.time,
                stop: Callable[[], bool] = lambda: False, poll_seconds: float = 2.0,
                settle_seconds: float = 1.5) -> None:
    """Watch the saved-variables file and answer requests until ``stop()`` is true."""
    configure_logging(settings)
    settings.data.mkdir(exist_ok=True)
    runner = runner or default_runner(settings)
    if settings.agent_backend == "openai":
        llm.require_ready(settings)
        log.info("AI: %s at %s", settings.agent_model, settings.llm_base_url)
    with WatcherLock(settings.data / "watcher.pid"):
        state = WatchState.load(settings.data / "watch_state.json")
        log.info("watching the saved data of %d account folder(s): %s",
                 len(settings.saved_vars_files), ", ".join(d.name for d in settings.account_dirs))
        log.info("In game: /mf ask <request>   (Ctrl+C to stop)")
        last = None
        scanner = ShotScanner(settings.wow_dir / "Screenshots", started=now())
        while not stop():
            try:
                process_new_shots(settings, state, scanner, runner, now)
            except Exception:  # nothing a picture contains may stop the watcher
                log.exception("could not process screenshots")
            mtime = tuple(_mtime(path) for path in settings.saved_vars_files)
            if mtime != last:
                last = mtime
                sleep(settle_seconds)  # let the game finish writing
                try:
                    collect_probe(settings)  # first, so that requests are checked against it
                except Exception:
                    log.exception("could not save the probe results")
                try:
                    process_new_requests(settings, state, runner, now)
                except Exception:  # nothing a file contains may stop the watcher
                    log.exception("could not process the saved variables")
            sleep(poll_seconds)
