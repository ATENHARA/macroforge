# Security

What MacroForge can touch, what it trusts, and what it does not protect against. Found a problem? Open an issue
(for anything sensitive, leave out the working exploit).

## What it can touch
| Place | Used by | For |
|---|---|---|
| the MacroForge folder | everything (the watcher writes only `macros.json`, `data/` and `build/`) | your macros, settings, data and logs |
| `Interface/AddOns/MacroForge` and `MacroForge_S###` | `install`, `slots`, `setup`, the watcher | the addon and its slots |
| `Screenshots` | the watcher | reads `.tga` request pictures and deletes only those |
| `WTF/.../SavedVariables/MacroForge.lua` | the watcher, `report`, `spellbook`, `status` | read only: requests, spell list, game test results |
| `WTF/.../macros-cache.txt` | only `cache --write`, with the game closed | merges macros; the old file is kept as `.bak` |
| the Windows Startup folder | `startup`, and `setup` if you agree | one launcher file; `startup --remove` deletes it |
| `%LOCALAPPDATA%\macroforge-agent` | the watcher | temporary folder for each request, deleted afterwards |
| Windows Credential Manager | `setup`, if you store an API key | one entry, `MacroForge:<variable name>` |
| the network | `fetch`, `setup`, `update` | https to wago.tools and GitHub only |
| the network | the watcher | the Claude program, or only your `llm_base_url` |

Linked folders (symlinks and junctions) are refused for the game folders it writes to. The addon has no network
access and never presses a macro for you.

## What is checked
| Input | Handling |
|---|---|
| macros | name, length, slot limits, no control or invisible characters, no `\|` codes; everything is escaped before it reaches the game |
| `config.json` | types and values are checked. `claude_path` is **run as a program** |
| saved variables, request pictures | strict parsers with size limits; a damaged file is ignored and cannot stop the watcher |
| requests | character, class and level are checked; text is capped and cleaned; requests over a day old are not run |
| AI answers | never trusted, see below |
| game test results | taken only for the installed game version and only if complete; they can narrow what the AI may use, never widen it |
| downloads | https, allowed hosts only (also after redirects), size and content checks; not signed |
| data read by the addon | checked again in the game; one bad entry cannot stop the others |

## The AI
**Claude** runs with `--restricted`: no shell, no web access, no plugins, and file tools confined to a temporary folder
with copies of the few files it needs. It gets a small set of environment variables, a spending limit and a time limit.
An opt-in test with the real program confirms that it cannot read or edit files outside that folder.

**GPT, local and other models** get no tools at all: they receive text and return text. They are sent your request,
the character's name, class, level, pet and spells, that character's and the account-wide macros, and the rules. The
API key is never written to `config.json`, logs or replies. Addresses must use https (plain http only for this PC), and
redirects are not followed.

**Every answer is checked before it is used:**
- Commands must be on a fixed list of known macro commands, minus `blocked_commands`; conditionals must be real.
- Only macros that MacroForge manages can be removed. (In the game, `remove` deletes every macro with that name in
  that list.)
- Changing, removing or leaving out 3 or more macros needs the word CONFIRM in **your** request (`confirm_changes_at`).
- New macros go where you chose, whatever the AI says. Existing ones are not moved.
- Edits you make to `macros.json` meanwhile are kept. If both changed the same macro, the request is refused.
- The reply starts with a summary computed from the real change, not written by the AI.

`macros.json` is backed up before every request, requests are limited per hour, and each one is logged in
`data/watch.log`.

## Scripts
`/mf script` macros contain Lua, which is real code, so they have their own checker (`mforge/luacheck.py`, with its rules
in `mforge/resources/script_rules.toml`). It refuses:
- chat, mail, trade, items, gold and bank, groups and guilds, quests and dialogs, talents, casting, targeting,
  movement, logout, and changes to macros, key bindings, addons or sensitive settings;
- anything but reading functions in a game table, except the reviewed harmless ones in `action_namespaces`, so new
  game functions start out read-only;
- calls that cannot be traced to a visible name (`_G`, `loadstring`, `pcall`, computed names, results of other calls);
- timers, events, hooks, frames, unbounded loops, growing strings, and global variables not starting with `MF_`;
- more than one action per key press, or an action inside a loop or function;
- functions that do not exist in this version of the game, once the addon has tested it. That list can contain a few
  names from other addons.

This is a check, not a sandbox: a determined author might get around it. The real protection is that a script runs only
when *you* press the macro, and that the game blocks protected functions. Read a script before you accept Blizzard's
warning.

**Blizzard's rules:** the game warns about every custom script; that is not a penalty. The
[license agreement](https://www.blizzard.com/en-us/legal/fba4d00f-c7e4-4883-b8b9-1b4500a402ea/blizzard-end-user-license-agreement)
forbids bots and automation. MacroForge is designed to stay within that, which is not an approval by Blizzard.

## Your data
Requests, replies, character names and costs stay in `data/`, which git ignores. Your request, spell list and macros go
only to the AI you chose.

## Not protected
- **Unwanted but valid macros**, such as one that spams `/say`. It does nothing until you press it. `rollback` restores
  `macros.json`, but cannot bring back a macro that was already deleted in the game.
- **A weaker `blocked_commands`.** Setting it replaces the whole default list.
- **Bad third-party data.** Spell and icon names from wago.tools and the wow-listfile are shown to the AI and could try
  to mislead it; the checks above limit the damage.
- **A compromised PC.** Anything running as your Windows user can change these files or use the stored API key.
- **The update source.** `update` is as trustworthy as the GitHub repository it downloads from.

## Removing everything
Run `python macroforge.py startup --remove`, delete the `MacroForge*` folders in your AddOns folder,
`%LOCALAPPDATA%\macroforge-agent` and the MacroForge folder, and remove any `MacroForge:` entry in Credential Manager.
