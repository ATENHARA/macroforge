"""Guided first-time setup: find the game, write ``config.json``, download data, install the addon.

Run it with ``setup.cmd`` (or ``python macroforge.py setup``). It is safe to run again: it keeps
your ``macros.json``, only downloads what is missing and asks before changing anything optional.
"""
from __future__ import annotations

import getpass
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import agent, keystore, llm, startup
from .errors import MacroForgeError, ValidationError
from .fetch import fetch_all, installed_build
from .fsutil import atomic_write_text
from .install import build_addon, check_addons_dir, create_slots, install
from .settings import DEFAULT_LLM_URL, Settings, account_last_used, product_for, validate_llm_url
from .spec import load_spec
from .watcher import load_replies

SLOT_COUNT = 120
STEPS = 4  # find the game, game data, install the addon, in-game requests
LOCAL_LLM_URL = "http://localhost:11434/v1"  # Ollama; LM Studio uses port 1234
LOCAL_MODEL_WARNING = (
    "Note: smaller local models make more mistakes than Claude or GPT. They may misread a\n"
    "request, ignore the rules, ramble off topic or write macros that the checks then reject.\n"
    "Nothing wrong is installed (every answer is checked first), but expect more 'Rejected'\n"
    "replies. An instruct model of about 7-8B is the minimum; larger models do better.\n")


@dataclass(frozen=True)
class GameFolder:
    """One client folder (``_forever_`` and friends) inside a World of Warcraft install."""

    path: Path
    version: str  # from .build.info, or "" when unknown

    @property
    def label(self) -> str:
        """How the folder is shown in a menu."""
        return f"{self.path}  (version {self.version or 'unknown'})"


def candidate_roots() -> list[Path]:
    """Places a World of Warcraft install usually lives."""
    roots: list[Path] = []
    for var in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(var)
        if base:
            roots.append(Path(base) / "World of Warcraft")
    for drive in ("C:", "D:", "E:"):
        roots += [Path(drive + "\\World of Warcraft"), Path(drive + "\\Games\\World of Warcraft")]
    return roots


def read_versions(root: Path) -> dict[str, str]:
    """``{product: version}`` from Blizzard's ``.build.info`` (empty if it cannot be read)."""
    try:
        lines = (root / ".build.info").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    if not lines:
        return {}
    columns = {h.split("!")[0]: i for i, h in enumerate(lines[0].split("|"))}
    product_at, version_at = columns.get("Product"), columns.get("Version")
    if product_at is None or version_at is None:
        return {}
    found = {}
    for row in lines[1:]:
        fields = row.split("|")
        if len(fields) > max(product_at, version_at):
            found[fields[product_at]] = fields[version_at]
    return found


def find_games(roots: list[Path] | None = None) -> list[GameFolder]:
    """Client folders that contain an ``Interface`` or ``WTF`` folder, under the given roots."""
    games: list[GameFolder] = []
    seen: set[Path] = set()
    for root in roots if roots is not None else candidate_roots():
        try:
            children = sorted(root.iterdir())
        except OSError:
            continue
        versions = read_versions(root)
        for child in children:
            name = child.name
            if not (name.startswith("_") and name.endswith("_") and child.is_dir()):
                continue  # client folders look like _forever_ (the flavor name may change)
            if child.resolve() in seen:
                continue
            if (child / "Interface").is_dir() or (child / "WTF").is_dir():
                seen.add(child.resolve())
                games.append(GameFolder(child, versions.get(product_for(name), "")))
    return games


def list_accounts(wow_dir: Path) -> list[str]:
    """Account folders under ``WTF/Account`` (they exist once you have logged in at least once)."""
    try:
        return sorted(d.name for d in (wow_dir / "WTF" / "Account").iterdir()
                      if d.is_dir() and d.name != "SavedVariables")
    except OSError:
        return []


def check_writable(addons: Path) -> None:
    """Raise a helpful error unless files can be created in the AddOns folder."""
    probe = addons / ".macroforge-write-test"
    try:
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ValidationError(
            f"Cannot write to {addons} ({exc}).\n"
            "Windows protects 'Program Files'. Either run setup.cmd once as administrator "
            "(right-click, Run as administrator), or give your user write access to the "
            "AddOns folder.") from None


def write_config(root: Path, updates: dict, drop: tuple[str, ...] = ()) -> Path:
    """Merge ``updates`` into ``config.json`` and take out ``drop`` (other keys are kept)."""
    path = root / "config.json"
    current: dict = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ValidationError(f"cannot read {path}: {exc}") from None
        if isinstance(loaded, dict):
            current = loaded
    current = {key: value for key, value in current.items() if key not in drop}
    current.update(updates)
    atomic_write_text(path, json.dumps(current, indent=2) + "\n")
    return path


def _read_line(path: Path) -> str:
    """First line of a small text file, or an empty string."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


class Wizard:
    """The questions and steps of ``setup``; input and output are injected so tests can drive it."""

    def __init__(self, root: Path, ask: Callable[[str], str] = input,
                 out: Callable[[str], None] = print, assume_yes: bool = False,
                 fetch: Callable[..., None] = fetch_all,
                 roots: list[Path] | None = None,
                 ask_secret: Callable[[str], str] = getpass.getpass) -> None:
        self.root = Path(root)
        self._ask, self.out, self.fetch, self.roots = ask, out, fetch, roots
        self.assume_yes = assume_yes
        self.ask_secret = ask_secret

    # -- small helpers -----------------------------------------------------------------------
    def yes(self, question: str, default: bool = True) -> bool:
        """Ask a yes/no question (Enter takes the default)."""
        if self.assume_yes:
            return default
        answer = self._ask(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
        return default if not answer else answer.startswith("y")

    def choose(self, title: str, options: list[str]) -> int:
        """Show a numbered menu and return the chosen index (a single option is taken as is)."""
        if len(options) == 1 or self.assume_yes:
            return 0
        self.out(title)
        for number, label in enumerate(options, 1):
            self.out(f"  {number}. {label}")
        while True:
            answer = self._ask("Number: ").strip()
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return int(answer) - 1
            self.out("Please type one of the numbers above.")

    # -- steps -------------------------------------------------------------------------------
    def pick_game(self, wow_dir: str | None) -> Path:
        """Find or ask for the client folder."""
        if wow_dir:
            path = Path(wow_dir)
            if not (path / "Interface").is_dir():
                raise ValidationError(f"{path} has no Interface folder; is it the client folder "
                                      "(for example ...\\World of Warcraft\\_forever_)?")
            return path
        games = find_games(self.roots)
        if not games:
            typed = self._ask("Could not find World of Warcraft. Paste the client folder "
                              "(for example C:\\Games\\World of Warcraft\\_forever_): ")
            return self.pick_game(typed.strip().strip('"'))
        return games[self.choose("Which game folder should MacroForge use?",
                                 [g.label for g in games])].path

    def pick_account(self, wow_dir: Path, account: str | None) -> str:
        """The account folder to use, or ``""`` for every account (the default).

        The addon itself is shared by all accounts; the choice is only about whose saved data
        (such as your spell list) MacroForge reads. With one account there is nothing to ask.
        """
        if account:
            return account
        names = list_accounts(wow_dir)
        if len(names) < 2:
            return ""
        folder = wow_dir / "WTF" / "Account"
        names.sort(key=lambda name: account_last_used(folder / name), reverse=True)
        labels = ["All my accounts (recommended)\n"
                  "     MacroForge reads the saved data of every account on this PC."]
        for number, name in enumerate(names):
            when = account_last_used(folder / name)
            stamp = time.strftime("last used %Y-%m-%d %H:%M", time.localtime(when)) if when else ""
            note = "most recently used" if number == 0 else stamp
            labels.append(f"Only {name}  ({note})" if note else f"Only {name}")
        index = self.choose(
            "You have several WoW accounts on this PC. The addon works for all of them\n"
            "automatically; this only decides whose saved data (such as your spell list)\n"
            "MacroForge reads. The names are the game's folder names for your accounts: a long\n"
            "number followed by #1 (not your login or BattleTag). You can see them in\n"
            "File Explorer under the game folder, in WTF\\Account.", labels)
        return "" if index == 0 else names[index - 1]

    def describe_accounts(self, wow_dir: Path, chosen: str) -> str:
        """The account line shown after step 1."""
        names = list_accounts(wow_dir)
        if chosen:
            head = f"Account folder: {chosen} (the one you chose)"
        elif not names:
            head = "Account folder: none yet (the game creates it the first time you log in)"
        elif len(names) == 1:
            head = f"Account folder: {names[0]}"
        else:
            head = f"Account folders: all {len(names)} found ({', '.join(sorted(names))})"
        return (head + "\n  (the game's name for your account, a number, not your login. It keeps\n"
                "  your addon data, such as your spell list, in this folder under WTF\\Account.)")

    def run(self, wow_dir: str | None = None, account: str | None = None,
            skip_fetch: bool = False, requests: bool | None = None, backend: str | None = None,
            llm_url: str | None = None, llm_model: str | None = None,
            llm_key_env: str | None = None) -> int:
        """Run every step; returns the exit code."""
        self.out("MacroForge setup: four short steps.\n")
        self.step(1, "Find your game and account")
        game = self.pick_game(wow_dir)
        chosen = self.pick_account(game, account)
        # choosing "All my accounts" undoes an earlier choice of one; --yes chooses nothing
        write_config(self.root, {"wow_dir": str(game), **({"account": chosen} if chosen else {})},
                     drop=() if chosen or self.assume_yes else ("account",))
        settings = Settings.load(self.root)
        check_writable(check_addons_dir(settings))
        self.out(f"Game: {game}\n{self.describe_accounts(game, chosen)}\n"
                 f"Saved to {self.root / 'config.json'}\n")
        self.step_data(settings, skip_fetch)
        self.step_addon(settings)
        self.step_requests(settings, requests, backend, llm_url, llm_model, llm_key_env)
        self.out("")
        self.out("Almost done. If the game is running, fully quit it and start it again (it only "
                 "notices new addon folders at launch).\n"
                 "Then in game: /mf  (apply macros), /mf live  (no reload), /mf ask <request>.\n"
                 "Re-run setup any time; it will not touch your macros.json.")
        return 0

    def step(self, number: int, title: str) -> None:
        """Print a step header such as ``Step 2 of 4: Game data``."""
        self.out(f"Step {number} of {STEPS}: {title}")

    def step_data(self, settings: Settings, skip: bool) -> None:
        """Use a local data pack if there is one, else download; refresh if the client is newer."""
        self.step(2, "Game data (spell and icon names)")
        if skip:
            self.out("Skipped.\n")
            return
        pack = settings.root / "datapack"
        if not (settings.data / "icons.csv").exists():
            if (pack / "icons.csv").exists():
                settings.data.mkdir(exist_ok=True)
                for source in pack.iterdir():
                    if source.suffix in (".csv", "") and source.name != "NOTICE.md":
                        shutil.copy2(source, settings.data / source.name)
                self.out("Game data: copied the bundled tables.")
            else:
                self.out("Downloading game data (about 150 MB, a few minutes)...")
                self.fetch(settings)
                return
        have = _read_line(settings.data / "BUILD")
        try:
            installed = installed_build(settings)
        except ValidationError:
            return
        if have == installed:
            self.out("Up to date.\n")
        if have != installed:
            self.out(f"Your game is build {installed}; refreshing the spell tables...")
            try:
                self.fetch(settings, no_icons=True)
            except MacroForgeError as exc:
                self.out(f"  Could not refresh ({exc}). Using the bundled tables, which is fine "
                         "unless the newest spells are missing.")

    def step_addon(self, settings: Settings) -> None:
        """Create macros.json if missing, build the addon, make the slots and install."""
        self.step(3, "Install the addon into the game")
        if not settings.spec.exists():
            example = settings.root / "macros.example.json"
            if example.exists():
                atomic_write_text(settings.spec, example.read_text(encoding="utf-8"))
        build_addon(settings, load_spec(settings), load_replies(settings))
        create_slots(settings, SLOT_COUNT)
        dest, slots = install(settings)
        self.out(f"Installed the addon and {slots} slots in {dest}\n")

    def text(self, question: str, default: str = "") -> str:
        """Ask for a line of text (Enter takes the default)."""
        if self.assume_yes:
            return default
        answer = self._ask(f"{question}{f' [{default}]' if default else ''}: ").strip()
        return answer or default

    def step_requests(self, settings: Settings, requests: bool | None, backend: str | None = None,
                      llm_url: str | None = None, llm_model: str | None = None,
                      llm_key_env: str | None = None) -> None:
        """Optionally set up the watcher that answers ``/mf ask``, with the AI of your choice."""
        if requests is False or backend == "skip":
            self.step(4, "In-game requests (skipped)")
            return
        if backend is None and requests is None:
            self.step(4, "In-game requests (optional)")
            self.out(
                "  With this you type what you want in the game, for example\n"
                "      /mf ask a macro that heals my mouseover, otherwise my target\n"
                "  and an AI writes the macro for you. That needs a small helper program on\n"
                '  this PC, called the "watcher". It runs hidden (as pythonw.exe), starts with\n'
                "  Windows, and does only this:\n"
                "   1. finds the request your game saves (a small picture in the game's\n"
                "      Screenshots folder) and reads the addon's saved data (your spell list);\n"
                "   2. sends the text of your request to the AI you choose below;\n"
                "   3. checks the answer and writes the macros into MacroForge's own files.\n"
                "  It opens no network ports and sends nothing to the internet except your\n"
                "  request to that AI. Stop it any time (Task Manager > pythonw.exe) or\n"
                "  remove it with: python macroforge.py startup --remove\n")
            if not self.yes("Set up in-game requests now?"):
                return
        if backend is None:
            backend = ("claude", "openai", "local")[self.choose(
                "Which AI should write your macros? Only your request, your spell list and your\n"
                "macros are sent to it.",
                ["Claude (Anthropic): needs a Claude account and the free Claude Code program",
                 "ChatGPT / OpenAI or another online service: needs an API key from that service,\n"
                 "     which bills you (usually a few cents per request)",
                 "An AI running on this PC (Ollama or LM Studio): free; nothing leaves this PC,\n"
                 "     but smaller models make noticeably more mistakes"])]
        if backend == "claude":
            if not self.setup_claude(settings):
                return
        else:
            settings = self.setup_chat(settings, backend == "local", llm_url, llm_model,
                                       llm_key_env)
        target = startup.install_startup(settings, settings.root / "macroforge.py", True)
        self.out(f"The watcher is running (a hidden program, pythonw.exe) and will start with "
                 f"Windows ({target}).\n"
                 "In game: click the minimap button, or type /mf ask <what you want>.\n"
                 "To remove it later: python macroforge.py startup --remove\n"
                 f"Log: {settings.data / 'watcher.log'}")

    def setup_claude(self, settings: Settings) -> bool:
        """The Claude CLI path; returns False if it cannot be used yet."""
        try:
            exe = agent.find_claude(settings)
        except MacroForgeError:
            exe = ""
        if not exe:
            self.out("Claude needs the free Claude Code program, which is not installed yet.\n"
                     "  1. Install it (PowerShell):  irm https://claude.ai/install.ps1 | iex\n"
                     "  2. Sign in:                  python macroforge.py login\n"
                     "  3. Run setup again.\n"
                     "Or run setup again and pick a different AI.")
            return False
        if not self.assume_yes and self.yes("Sign in to Claude now? (say no if you already did)",
                                            False):
            agent.login(settings)
        write_config(self.root, {"agent_backend": "claude"})
        return True

    def setup_chat(self, settings: Settings, local: bool, url: str | None, model: str | None,
                   key_env: str | None) -> Settings:
        """Configure an OpenAI-style endpoint (online or on this PC) and test the connection."""
        if not url:
            self.out(("Address of your local AI server. The default is Ollama's; LM Studio's is\n"
                      "usually http://localhost:1234/v1." if local else
                      "Address of the AI service's API. The default is OpenAI's; for another\n"
                      "service use the address in its documentation (https://...)."))
        if local:
            self.out(LOCAL_MODEL_WARNING)
        url = url or self.ask_valid_url(LOCAL_LLM_URL if local else DEFAULT_LLM_URL)
        validate_llm_url(url)
        if not model:
            self.out("The model is the exact name of the AI model to use.\n" + (
                "Run `ollama list` (or look in LM Studio) to see yours." if local else
                "It is listed in your provider's documentation."))
        model = model or self.text("Model name")
        while not model and not self.assume_yes:
            model = self.text("A model name is required")
        if not model:
            raise ValidationError("a model name is required (--llm-model)")
        updates = {"agent_backend": "openai", "llm_base_url": url, "agent_model": model}
        if not local:
            env_name = key_env or settings.llm_api_key_env
            if key_env:
                updates["llm_api_key_env"] = key_env
            self.save_key(env_name)
        write_config(self.root, updates)
        settings = Settings.load(self.root)
        self.out("Testing the connection (this sends one short test message to the AI)...")
        try:
            self.out("Connection OK: " + llm.check_connection(settings) + "\n")
        except MacroForgeError as exc:
            self.out(f"The AI did not answer: {exc}\n"
                     "Most often the key, the address or the model name is wrong. Fix config.json\n"
                     "if needed, then test again with: python macroforge.py llm-test\n")
            if not self.yes("Finish setup anyway? (you can fix this later)", True):
                raise ValidationError("setup stopped: the AI did not answer") from None
        return settings

    def text(self, question: str, default: str = "") -> str:
        """Ask for a line of text (Enter takes the default)."""
        if self.assume_yes:
            return default
        answer = self._ask(f"{question}{f' [{default}]' if default else ''}: ").strip()
        return answer or default

    def ask_valid_url(self, default: str) -> str:
        """Ask for the server address until it is acceptable."""
        while True:
            url = self.text("Server address (Enter for the default)", default)
            try:
                return validate_llm_url(url)
            except MacroForgeError as exc:
                if self.assume_yes:
                    raise
                self.out(str(exc))

    def have_key(self, name: str) -> bool:
        """True if a key is already available (environment variable or Credential Manager)."""
        try:
            return bool(os.environ.get(name) or keystore.load(name))
        except keystore.KeystoreError:
            return False

    def save_key(self, env_name: str) -> None:
        """Let the user choose where the API key lives (never in config.json)."""
        if self.have_key(env_name):
            self.out("An API key is already saved for this; using it.")
            return
        if self.assume_yes:
            self.out("No API key saved. Run setup again to enter it, or set the environment "
                     f"variable {env_name}, then restart the watcher.")
            return
        choice = self.choose(
            "Your API key works like a password for your account on that service: whoever has\n"
            "it can spend your credit. Where should it be kept? MacroForge never writes it to\n"
            "config.json, shows it on screen or logs it, and sends it only to the address above.",
            ["Windows Credential Manager (recommended)\n"
             "     Windows' encrypted vault for saved passwords. Only your Windows user account\n"
             "     can read it, and it is not in any file or in other programs' environment.\n"
             "     Setup saves it for you. You can see or delete it under Control Panel >\n"
             '     Credential Manager > Windows Credentials (the entry is "MacroForge:...").',
             "An environment variable that you set yourself\n"
             "     Setup changes nothing on your PC. You create a Windows variable called\n"
             f"     {env_name} whose value is the key. It is simple and standard, but\n"
             "     the key is stored as plain text and every program you start can read it.",
             "Skip for now\n     Run setup again whenever you have the key."])
        if choice == 0:
            self.save_key_in_vault(env_name)
        elif choice == 1:
            self.out('To set it: press the Windows key, type "environment variables", open\n'
                     '"Edit environment variables for your account", click New, enter\n'
                     f"{env_name} as the name and your key as the value, then sign out and\n"
                     "back in (or restart the watcher).")
        else:
            self.out("No key saved. Run setup again to add it, or set the environment variable "
                     f"{env_name}.")

    def save_key_in_vault(self, env_name: str) -> None:
        """Ask for the key (hidden) and save it in Windows Credential Manager."""
        key = self.ask_secret("Paste your API key (nothing is shown while you type), or press "
                              "Enter to add it later: ").strip()
        if not key:
            self.out(f"No key saved. Run setup again to add it, or set the environment variable "
                     f"{env_name}.")
            return
        try:
            keystore.store(env_name, key)
        except keystore.KeystoreError as exc:
            self.out(f"Could not save the key ({exc}). Set the environment variable {env_name} "
                     "yourself instead, then restart the watcher.")
            return
        self.out("Saved in Windows Credential Manager. (The key never appears in this window or in "
                 "any file.)")
