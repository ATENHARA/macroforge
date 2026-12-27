# MacroForge

Describe a macro in plain English and it appears in your WoW macro list, with the right icon, no
copy-pasting and no reload. Built for **WoW: Forever**; works for any class.

- **In game:** click the minimap button, type what you want, press Send (needs the optional
  [watcher](#in-game-requests-optional)).
- **On your PC:** ask an AI assistant such as Claude Code, or edit `macros.json` yourself.

Every macro is checked before it reaches the game: length, commands, conditionals and spell names.

## Setup
You need Windows, WoW: Forever and **Python 3.11 or newer**. There is nothing to pip install.

1. Download this repository (**Code > Download ZIP**), unzip it somewhere permanent and double-click
   **`setup.cmd`**. It finds your game, downloads the game data (about 150 MB, first run only) and installs the addon.
2. If WoW was running, quit it completely and start it again.
3. Type `/mf live` in game. It should say `no new macros`.

Run `setup.cmd` again to change the game folder, account or AI. It keeps your macros and other settings.

<details><summary>Manual setup</summary>

1. Create `config.json` with `wow_dir` set to your client folder (the one with `Interface` and `WTF`). See
   [Configuration](#configuration).
2. Run `python macroforge.py` with `fetch`, `slots`, `build` and `install`, in that order.
3. Restart WoW completely.
</details>

## Making macros on your PC
1. Ask an AI assistant opened in this folder (it reads `AGENTS.md`), or edit `macros.json` yourself.
2. Run `python macroforge.py build` (checks everything), then `python macroforge.py install`.
3. Type **`/mf live`** in game. No reload is needed. This works about 100 times per session; `/reload` resets it.

```json
{
  "classes": { "Firstname Surname": "mage" },
  "remove": [ { "name": "OldMacro", "char": "Firstname Surname" } ],
  "macros": [
    { "name": "Frostbolt MO", "char": "Firstname Surname", "icon": "spell:Frostbolt",
      "body": "#showtooltip Frostbolt\n/cast [@mouseover,harm,nodead][] Frostbolt" },
    { "name": "Auto Attack", "body": "#showtooltip Attack\n/startattack" }
  ]
}
```
- `char`: full character name. Leave it out for an account-wide macro.
- `icon`: `"spell:Name"`, `"icon:file_name"`, a number, or leave it out (`#showtooltip` then shows the spell's icon).
- `classes`: lets the check verify spell names. `remove`: macros to delete.
- Limits: name 16 characters, text 255 **bytes**, 120 account-wide macros and 30 per character.

**Deleting:** a MacroForge macro you delete in the game stays deleted unless its text or icon changes later. To
remove it from `macros.json` too, ask for that or use `remove`.

## In-game requests (optional)
A game can't start programs, so a small program on your PC (the watcher) passes your request to an AI. It uses
your own AI account: about 1 to 12 cents per request in our use, depending on the model.

**Set up once** (or let `setup.cmd` do it):
1. Install the Claude Code command-line program: `irm https://claude.ai/install.ps1 | iex` in PowerShell. Being
   signed in to the Claude desktop app is not enough.
2. `python macroforge.py login` signs you in. Run it again if a reply ever asks you to.
3. `python macroforge.py startup --now` starts the watcher now and at every Windows login. `startup --remove`
   undoes that.

**Use it:** click the minimap button, or type `/mf ask a macro that heals my mouseover, else my target, else me`.
Colored squares flash in the top-left corner (that is how the request leaves the game), and 10 to 40 seconds later
the reply appears in chat and any macros are added. The addon waits up to 7 minutes, not counting combat;
`/mf live` fetches a later reply.

- **Questions** about macros work too ("what does `[mod:shift]` do?"). They change nothing.
- **Save for all characters** in the window makes new macros account-wide. Existing macros never move.
- **Changing 3 or more macros at once** needs the word CONFIRM in your request.
- **Macro ideas** has three ready-made macros for your class, and **History** has your recent requests. Neither
  needs the watcher.
- **Undo:** `python macroforge.py rollback`, then `build` and `install`. Repeat it to go back further.

**Scripts:** `/mf script print my coordinates` makes a macro with a short `/run` Lua script. Scripts are limited to
reading information plus one harmless action per key press: no chat, items, gold, casting or anything that repeats.
Blizzard shows its own custom-script warning the first time you press one; that is normal.

**GPT or a local model:** choose it in `setup.cmd`, or set it in `config.json`, then run
`python macroforge.py llm-test`:
```json
{ "agent_backend": "openai", "agent_model": "your-model-name", "llm_base_url": "https://api.openai.com/v1" }
```
Any OpenAI-style service works, including OpenRouter, Ollama (`http://localhost:11434/v1`) and LM Studio
(`http://localhost:1234/v1`). Your key is kept in Windows Credential Manager or in `MACROFORGE_API_KEY`, never in
`config.json`. There is no cost cap for these services, only the hourly limit. Local models make more mistakes: use
an instruct model of 7-8B or larger with a context of at least 8192 tokens.

## Updates
- **MacroForge:** double-click `update.cmd`. Nothing updates by itself, and your settings, macros and data are kept.
  Then `/reload` in game and restart the watcher.
- **After a WoW update:** run `python macroforge.py fetch`, `build` and `install`. The addon tests the new game version
  by itself the first time you `/reload`, log out or exit, and the watcher saves the result (without the watcher, run
  `python macroforge.py report` afterwards).
- **Not sure?** `python macroforge.py status` checks everything and says what to do.

## Commands
Run these as `python macroforge.py <command>`; add `--help` for the options.

| Command | Does |
|---|---|
| `status` | checks whether anything is out of date; changes nothing |
| `build`, `install`, `check` | check and generate the macros; copy them into the game; only check |
| `fetch` | download game data for the installed game version |
| `slots` | create the 120 slot addons that `/mf live` uses (restart WoW afterwards) |
| `watch`, `startup`, `login`, `rollback`, `llm-test` | in-game requests, see above |
| `icon <words>`, `spell <name>`, `spells <class>` | look up icons and spells |
| `setup`, `update [--check]` | guided setup; get the newest MacroForge |
| `report` | save the newest game test by hand and write `reference/compat-<toc>.md` |
| `cache [--write]` | alternative without the addon: merge macros into the game's `macros-cache.txt` (game closed) |
| `spellbook`, `shotcheck` | diagnostics: saved addon data; the newest request picture |

| In game | Does |
|---|---|
| `/mf live` | apply the newest macros without a reload |
| `/mf` | apply the macros that were loaded at login |
| `/mf ask <text>`, `/mf script <text>` | send a request |
| `/mf ui`, `/mf button` | open the window; show or hide the minimap button |
| `/mf export`, `/mf probe` | save your spellbook; test the game version by hand. Then `/reload` |

## Configuration
Everything in `config.json` is optional. The most useful settings:

| Key | Default | Meaning |
|---|---|---|
| `wow_dir` | `C:\Program Files (x86)\World of Warcraft\_forever_` | your client folder |
| `account` | every account | read only this folder under `WTF\Account` |
| `agent_model` | the Claude CLI's default, which can change | `opus`, `sonnet` or `haiku` for the newest your CLI knows, or an exact name such as `claude-opus-5-6`. Haiku cost about 15x less than Sonnet in our test, with slightly less careful macros |
| `agent_max_budget_usd` | 0.5 | most a Claude request may spend (0 = no limit) |
| `agent_timeout_seconds` | 300 | time limit per request |
| `max_requests_per_hour` | 10 | hourly limit |
| `confirm_changes_at` | 3 | how many macros one request may change before it needs CONFIRM |
| `delete_request_shots` | true | delete request pictures afterwards; your own screenshots are never touched |
| `max_account_macros`, `max_char_macros` | 120, 30 | when a character is full, new requested macros are saved account-wide |
| `claude_path` | found automatically | full path of the Claude program |
| `blocked_commands` | see `mforge/resources/defaults.toml` | commands the AI may never write. Setting this replaces the whole list |

[`config.example.json`](config.example.json) shows the other keys with their defaults.

## Security
MacroForge writes only to its own folder, its addon folders and, if you use them, the Windows startup folder, a
temporary folder for the AI, Windows Credential Manager and `macros-cache.txt`. The AI works on copies in that temporary folder, with no shell or
web access, and its answer is used only if it passes every check. [docs/SECURITY.md](docs/SECURITY.md) has the
details, including what is **not** protected.

It creates macros and does not automate play. It is not affiliated with or endorsed by Blizzard Entertainment.

## Development
`python -m unittest discover -s tests` runs about 700 tests without the game or a network. See
[docs/TESTING.md](docs/TESTING.md) for the in-game checklist and `AGENTS.md` for the code layout and rules.

**Known gaps:** talents are not in the spell table, and the macro limits (120 and 30) are copied from
Blizzard's interface code (build 71619), so a patch could change them.

## License
[PolyForm Noncommercial 1.0.0](LICENSE): free to use, change and share, but not for commercial use. Credits:
[NOTICE.md](NOTICE.md).
