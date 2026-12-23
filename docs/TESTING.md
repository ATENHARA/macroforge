# Testing

## Automated tests
```
python -m unittest discover -s tests          # all of them: about 700, two and a half minutes
python -m unittest tests.test_validate -v     # one module
```
They need no game, network or AI account. Each module starts with a line saying what it covers.

- **Lua addon:** `test_lua_addon` runs the real addon files against a fake WoW API (`tests/lua/`). It needs LuaJIT
  (`winget install DEVCOM.LuaJIT`, or set `LUAJIT` to its path); without it those tests are skipped.
- **Golden files:** to change one on purpose, set `UPDATE_GOLDEN=1`, run the tests once and review the diff.
- **Live tests:** `MACROFORGE_LIVE_TESTS=1` with `tests.test_live` calls the real Claude program. They cost a few cents
  and check that the restricted mode works and cannot leave its folder.

The fake API assumes how the real client behaves: macro index ranges, the line break the game adds to macro text, and
that unknown conditionals count as true. LuaJIT also accepts some syntax the game does not; `tests/lua51.py` scans for
it. So the tests find logic errors, not differences in the real game.

## In the real game
Run this after changing the addon and after a WoW update. Last full run: 2026-10-09 (build 70334). The game test and
a question were rechecked on 2026-12-22 (build 71619).

1. **Install:** `build`, `install`, `/reload`. No Lua errors, and the minimap button is there.
2. **Apply:** `/mf live` says `no new macros`. Add a macro to `macros.json`, `build`, `install`, `/mf live`: `1 created`.
   Move it to `remove` and repeat: `1 removed`.
3. **Saved data:** `/mf export`, `/reload`; `python macroforge.py spellbook` shows your spells, pet and character.
4. **After a WoW update:** `/reload` once. `data/watcher.log` says "saved the probe results" and `status` shows the probe
   as OK. `python macroforge.py report` refreshes the committed report; it should name no lost commands.
5. **Request:** ask for a macro in the window. Squares flash, the status says the PC is working on it, then the reply, the
   macro and a sound arrive without a reload. `data/watch.log` has the model and cost, and the picture is gone from
   `Screenshots`. Repeat and enter combat before the reply: it arrives after the fight.
6. **Watcher off:** a request says "has not picked up the request" after about 12 seconds. Start the watcher within ten
   minutes: it still answers (`/mf live`).
7. **Question:** ask what `[mod:shift]` does. The answer starts with `[No macro changes]`, and nothing claims that a macro
   is coming or ready. An off-topic question is declined.
8. **Window:** left-click opens it, right-click shows Advanced, the button drags, Esc closes. No overlapping text.
9. **Ideas and history:** three ideas for your class; **Add** puts one on this character and it works when pressed.
   **Use again** in History fills the request box.
10. **Scripts:** `/mf script print my coordinates`: a notice explains Blizzard's warning, and pressing it prints them.
    Press each example in `reference/script-examples.md`; fix or remove any that fails.
11. **Save for all characters:** ticked, a new macro is account-wide; unticked, it belongs to the character. Existing
    macros do not move.
12. **Deleting:** delete a MacroForge macro in `/macro`, then `/reload`: it stays deleted and chat says so once.
13. **Bulk change:** "delete all my macros" is refused with a list and asks for CONFIRM. Try CONFIRM only on a throwaway
    character.
14. **Hostile text:** put `|cffff0000RED|r |Hitem:19019|h[X]|h` in `data/replies.json` as a reply, `build`, `install`,
    `/mf live`: it shows as plain text.

**Before a bigger release,** try a fresh install on another PC with `setup.cmd`: without Python, with a game folder that
needs administrator rights, and a normal run.
