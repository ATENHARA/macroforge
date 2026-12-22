"""Regression tests for the code review of 2026-12-22."""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from mforge import agent, llm, luacheck, setup, spec, suggest, watcher
from mforge.agent import AgentResult
from mforge.errors import AgentError, MacroForgeError, ValidationError
from mforge.install import build_addon, install
from mforge.spec import load_spec
from mforge.stripcodec import read_tga
from tests.test_agent_watcher import WatcherCase, request
from tests.test_llm import LlmCase, answer, completion

ME = "Test Char"


def macro(name, body="/cast Fear", char=ME):
    entry = {"name": name, "body": body}
    return {**entry, "char": char} if char else entry


def spec_of(*macros, remove=()):
    return {"classes": {ME: "warlock"}, "remove": list(remove), "macros": list(macros)}


class ReviewCase(WatcherCase):
    def answer_with(self, change, meanwhile=None):
        """A fake AI: ``change(spec)`` edits its copy; ``meanwhile(spec)`` is the player's own edit."""
        def run(settings, req, export):
            theirs = json.loads(settings.spec.read_text(encoding="utf-8"))
            if meanwhile:
                mine = json.loads(settings.spec.read_text(encoding="utf-8"))
                meanwhile(mine)
                self.sb.write_macros(mine)
            change(theirs)
            return AgentResult("REPLY: ok", json.dumps(theirs))
        return run

    def ask(self, runner, raw=None):
        return watcher.handle_request(self.settings, raw or request(), None, self.state, runner)


class BulkChangeTests(ReviewCase):
    def setUp(self):
        super().setUp()
        self.sb.write_macros(spec_of(*(macro(f"M{i}") for i in range(6))))

    def drop(self, count):
        return self.answer_with(lambda spec: spec["macros"].__delitem__(slice(0, count)))

    def test_macros_left_out_of_the_answer_need_confirm(self):
        before = self.spec_text()
        self.assertRejected(self.ask(self.drop(3)), "CONFIRM", "M0")
        self.assertEqual(self.spec_text(), before)
        self.assertIn("Dropped", self.ask(self.drop(3), request(101, "clean up, confirm")))

    def test_two_are_still_fine(self):
        self.assertIn("Dropped: M0, M1", self.ask(self.drop(2)))

    def test_the_same_name_on_several_characters_counts_each_time(self):
        self.sb.write_macros(spec_of(*(macro("Same", char=f"Char {c}") for c in "ABC")))
        self.assertRejected(self.ask(self.drop(3)), "3 of your macros")


class EditedMeanwhileTests(ReviewCase):
    def setUp(self):
        super().setUp()
        self.sb.write_macros(spec_of(macro("A"), macro("B"), remove=[{"name": "Gone", "char": ME}]))

    def test_the_players_edits_survive_the_answer(self):
        def mine(spec):
            spec["macros"][0]["body"] = "/cast Life Tap"
            spec["macros"].append(macro("Mine"))
            spec["remove"].append({"name": "Mine Too", "char": ME})
        reply = self.ask(self.answer_with(lambda s: s["macros"].append(macro("New")), mine))
        self.assertTrue(reply.startswith("[Added: New]"), reply)
        spec = self.sb.read_macros()
        self.assertEqual([m["name"] for m in spec["macros"]], ["A", "B", "Mine", "New"])
        self.assertEqual(spec["macros"][0]["body"], "/cast Life Tap")
        self.assertEqual([r["name"] for r in spec["remove"]], ["Gone", "Mine Too"])

    def test_both_changing_the_same_macro_is_refused(self):
        def mine(spec):
            spec["macros"][0]["body"] = "/cast Life Tap"

        def theirs(spec):
            spec["macros"][0]["body"] = "/cast Corruption"
        self.assertRejected(self.ask(self.answer_with(theirs, mine)), "changed on the PC", "A")
        self.assertEqual(self.sb.read_macros()["macros"][0]["body"], "/cast Life Tap")

    def test_removals_and_edits_are_carried_over_in_place(self):
        base = spec_of(macro("A"), macro("B"), macro("C"))
        new = spec_of(macro("A", "/cast X"), macro("C"), remove=[{"name": "B", "char": ME}])
        current = spec_of(macro("Z"), macro("A"), macro("B"), macro("C"))
        merged = spec.rebase_changes(base, new, current)
        self.assertEqual([(m["name"], m["body"]) for m in merged["macros"]],
                         [("Z", "/cast Fear"), ("A", "/cast X"), ("C", "/cast Fear")])
        self.assertEqual(merged["remove"], [{"name": "B", "char": ME}])


class RemovalTests(LlmCase):
    def test_a_chat_model_can_remove_a_macro(self):
        self.server.reply(answer(upsert=[], remove=[{"name": "fear mo", "char": ME}]))
        reply = self.run_request()
        self.assertIn("Removed: Fear MO", reply)
        self.assertNotIn("Fear MO", self.spec_names())
        self.assertIn({"name": "Fear MO", "char": ME}, self.sb.read_macros()["remove"])

    def test_a_removed_macro_can_be_made_again(self):
        self.server.reply(answer(upsert=[macro("Old")]))  # "Old" is on the remove list
        self.assertIn("Added: Old", self.run_request())
        self.assertEqual(self.sb.read_macros()["remove"], [])

    def test_a_different_spelling_keeps_the_name_the_game_knows(self):
        self.server.reply(answer(upsert=[macro("fear mo", "/cast Fear\n/say x")]))
        self.assertIn("Edited: Fear MO", self.run_request())


class ChatParameterTests(LlmCase):
    def ask(self, **over):
        return llm.chat_once(dataclasses.replace(self.cfg, **over), [], "k")

    def test_a_server_that_wants_the_new_token_setting_gets_it(self):
        self.server.respond(400, {"error": {"message": "Unsupported parameter: 'max_tokens'. Use "
                                                       "'max_completion_tokens' instead."}})
        self.server.respond(400, {"error": {"message": "Unsupported value: 'temperature'"}})
        self.server.reply(answer())
        self.ask()
        last = self.server.requests[-1]["body"]
        self.assertEqual(last["max_completion_tokens"], self.cfg.llm_max_tokens)
        self.assertNotIn("max_tokens", last)
        self.assertNotIn("temperature", last)

    def test_openai_itself_gets_the_new_setting_straight_away(self):
        sent = []

        def post(settings, payload, key):
            sent.append(dict(payload))
            return completion("hi")
        cfg = dataclasses.replace(self.cfg, llm_base_url="https://api.openai.com/v1")
        llm.chat_once(cfg, [], "k", post)
        self.assertIn("max_completion_tokens", sent[0])
        self.assertNotIn("max_tokens", sent[0])

    def test_an_unrelated_error_is_not_retried(self):
        self.server.respond(400, {"error": {"message": "bad model"}})
        with self.assertRaises(AgentError):
            self.ask()
        self.assertEqual(len(self.server.requests), 1)

    def test_running_out_of_tokens_is_explained(self):
        empty = completion("")
        empty["choices"][0]["finish_reason"] = "length"
        self.server.respond(200, empty)
        with self.assertRaisesRegex(AgentError, "llm_max_tokens"):
            self.ask()


class ScriptRuleTests(unittest.TestCase):
    def refused(self, code):
        with self.assertRaises(ValidationError, msg=code):
            luacheck.check_script(code)

    def test_actions_on_players_gold_and_dialogs_are_refused(self):
        for code in ('C_Club.SendMessage("1", "1", "hi")', "C_Bank.WithdrawMoney(2, 100)",
                     "C_GossipInfo.SelectOption(1)", "C_LFGList.ApplyToGroup(1)", "PetAbandon()",
                     "C_PetInfo.PetAbandon()",
                     "C_BrandNew.DoSomething()", "BNInviteFriend(1)", "BeginTrade()", "LearnTalent(1)",
                     "PurchaseSlot()", "ForceLogout()", 'ReportPlayerIsPVPAFK("target")',
                     "C_Container.SocketContainerItem(0, 1)", 'StartDuel("target")'):
            self.refused(code)

    def test_blizzards_script_warning_cannot_be_switched_off(self):
        self.refused('SetCVar("allowDangerousScripts", 1)')
        self.refused("SetAllowDangerousScripts(true)")

    def test_cancelling_is_an_action_not_a_question(self):
        self.refused('for i = 1, 40 do CancelUnitBuff("player", i) end')
        self.assertEqual(luacheck.check_script('CancelUnitBuff("player", 1)').actions, 1)

    def test_reading_and_harmless_actions_still_work(self):
        for code in ("print(C_Bank.FindSomething(1), CanInspect('target'), UnitName('player'))",
                     "C_Map.SetUserWaypoint(C_Map.GetUserWaypoint())",
                     "for i = 1, 5 do print(C_Club.GetClubInfo(i)) end"):
            luacheck.check_script(code)


@unittest.skipUnless(os.name == "nt", "batch launchers only exist on Windows")
class BatchLauncherTests(WatcherCase):
    def test_every_argument_and_all_the_rules_survive_the_npm_launcher(self):
        folder = self.sb.tmp / "npm"
        folder.mkdir()
        script, seen = folder / "fake.py", folder / "seen.json"
        script.write_text(
            "import json, sys\nargs = sys.argv[1:]\n"
            "rules = open(args[args.index('--append-system-prompt-file') + 1], encoding='utf-8').read()\n"
            f"json.dump([args, rules], open({str(seen)!r}, 'w'))\n"
            "print(json.dumps({'result': 'REPLY: hi'}))\n", encoding="utf-8")
        (folder / "claude.cmd").write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        cfg = dataclasses.replace(self.settings, claude_path=str(folder / "claude.cmd"),
                                  agent_model="opus")
        reply = watcher.handle_request(cfg, request(), None, self.state, agent.run_agent)
        self.assertIn("hi", reply)
        args, rules = json.loads(seen.read_text())
        self.assertEqual(args, agent.build_command(cfg, cfg.claude_path)[1:])
        self.assertEqual(args[args.index("--model") + 1], "opus")
        self.assertIn("--max-budget-usd", args)
        self.assertEqual(rules, agent.system_prompt(cfg))


class RollbackTests(ReviewCase):
    def names_after(self):
        result = self.sb.run("rollback")
        self.assertEqual(result.returncode, 0, result.stderr)
        return [m["name"] for m in self.sb.read_macros()["macros"]]

    def test_questions_in_between_do_not_get_in_the_way(self):
        folder = self.settings.data / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        for stamp, macros in (("20261201-100000", [macro("A")]),
                              ("20261201-110000", [macro("A"), macro("B")]),
                              ("20261201-120000", [macro("A"), macro("B"), macro("C")]),
                              ("20261201-130000", [macro("A"), macro("B"), macro("C")])):
            (folder / f"macros-{stamp}.json").write_text(json.dumps(spec_of(*macros)))
        self.sb.write_macros(spec_of(macro("A"), macro("B"), macro("C")))
        self.assertEqual(self.names_after(), ["A", "B"])
        self.assertEqual(self.names_after(), ["A"])
        self.assertIn("nothing older", self.sb.run("rollback").stderr)
        self.assertTrue(list(folder.glob("undone-*.json")))

    def test_a_broken_file_goes_back_to_the_newest_backup(self):
        folder = self.settings.data / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "macros-20261201-100000.json").write_text(json.dumps(spec_of(macro("A"))))
        self.settings.spec.write_text("{oops")
        self.assertEqual(self.names_after(), ["A"])


class LockTests(WatcherCase):
    def test_a_reused_process_id_does_not_block_the_watcher(self):
        path = self.sb.tmp / "w.pid"
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        path.write_text(str(other.pid))
        with self.assertRaises(MacroForgeError):  # written while it runs: it may be the watcher
            watcher.WatcherLock(path).acquire()
        yesterday = time.time() - 86400
        os.utime(path, (yesterday, yesterday))
        if os.name == "nt":
            with watcher.WatcherLock(path):
                self.assertEqual(path.read_text(), str(os.getpid()))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_the_start_time_of_a_process_is_right(self):
        started = watcher.process_started(os.getpid())
        self.assertLess(started, time.time())
        self.assertGreater(started, time.time() - 6 * 3600)
        self.assertIsNone(watcher.process_started(0))


class BrokenSpecTests(ReviewCase):
    def test_the_game_still_gets_an_answer_and_keeps_its_macros(self):
        build_addon(self.settings, load_spec(self.settings), [], report=lambda text: None)
        install(self.settings)
        self.settings.spec.write_text("{oops")
        self.assertRejected(self.ask(self.answer_with(lambda spec: None)), "not valid JSON")
        for path in (self.sb.addons / "MacroForge" / "MacroForgeData.lua",
                     self.sb.addons / "MacroForge_S001" / "Slot.lua"):
            text = path.read_text(encoding="utf-8")
            self.assertIn("req = 100", text)
            self.assertIn("Fear MO", text)
            self.assertTrue(text.endswith("  },\n}\n"))


class SavedRequestTests(ReviewCase):
    def run_saved(self, *ids):
        rows = ", ".join(f'{{ id = {i}, text = "x", char = "{ME}", class = "WARLOCK", level = 20 }}'
                         for i in ids)
        (self.sb.saved_vars / "MacroForge.lua").write_text(f"MacroForgeRequests = {{ {rows} }}\n")
        runs = []

        def runner(settings, req, export):
            runs.append(req.id)
            return AgentResult("REPLY: ok", settings.spec.read_text(encoding="utf-8"))
        watcher.process_new_requests(self.settings, self.state, runner)
        return runs

    def test_requests_older_than_a_day_are_answered_but_not_run(self):
        now = int(time.time() * 100)
        old, older, recent = now - 90000 * 100, now - 95000 * 100, now - 3600 * 100
        self.assertEqual(self.run_saved(older, old, recent), [recent])
        self.assertEqual(self.run_saved(older, old, recent), [])
        replies = [r for r in watcher.load_replies(self.settings) if r["req"] == old]
        self.assertIn("more than a day old", replies[0]["text"])


class SpellTableTests(ReviewCase):
    def test_a_filtered_listing_does_not_shrink_the_table_the_ai_reads(self):
        table = self.settings.data / "spells_warlock.json"
        self.sb.run("spells", "warlock")
        full = json.loads(table.read_text())
        shown = self.sb.run("spells", "warlock", "--find", "fear").stdout
        self.assertEqual(json.loads(table.read_text()), full)
        self.assertLess(len(shown.splitlines()), len(full))


class SetupAccountTests(ReviewCase):
    def rerun(self, **options):
        path = self.sb.project / "config.json"
        path.write_text(json.dumps({"wow_dir": str(self.sb.wow), "account": "TESTACCT", "agent_model": "m"}))
        (self.sb.wow / "WTF" / "Account" / "OTHER#2").mkdir(exist_ok=True)
        wizard = setup.Wizard(self.sb.project, ask=lambda question: "1", out=lambda text: None,
                              roots=[self.sb.wow_root], **options)
        with mock.patch.object(wizard, "step_addon"):
            wizard.run(skip_fetch=True, requests=False)
        return json.loads(path.read_text())

    def test_choosing_all_accounts_undoes_an_earlier_choice(self):
        config = self.rerun()
        self.assertNotIn("account", config)
        self.assertEqual(config["agent_model"], "m")

    def test_taking_every_default_keeps_the_earlier_choice(self):
        self.assertEqual(self.rerun(assume_yes=True)["account"], "TESTACCT")


class SpeedTests(ReviewCase):
    def test_the_ideas_are_checked_once_until_something_changes(self):
        with mock.patch.object(suggest, "_check_all", wraps=suggest._check_all) as check:
            first = suggest.load_suggestions(self.settings)
            self.assertIs(suggest.load_suggestions(self.settings), first)
            self.assertEqual(check.call_count, 1)
            with open(self.settings.data / "SpellName.csv", "a", encoding="utf-8") as handle:
                handle.write("\n")
            suggest.load_suggestions(self.settings)
            suggest.load_suggestions(dataclasses.replace(self.settings, blocked_commands=frozenset()))
            self.assertEqual(check.call_count, 3)

    def test_pixels_keep_their_colors_in_every_format(self):
        pixels = [(1, 2, 3, 9), (4, 5, 6, 8), (7, 8, 9, 7), (10, 11, 12, 6)]  # R, G, B, A; 2 x 2
        for channels in (3, 4):
            for top_down in (True, False):
                rows = [pixels[:2], pixels[2:]] if top_down else [pixels[2:], pixels[:2]]
                body = b"".join(bytes((b, g, r, a)[:channels]) for row in rows for r, g, b, a in row)
                header = bytes([0, 0, 2] + [0] * 9 + [2, 0, 2, 0, channels * 8, 0x20 if top_down else 0])
                path = Path(self.sb.tmp / "p.tga")
                path.write_bytes(header + body + b"trailing footer")
                image = read_tga(path)
                self.assertEqual([image.pixel(x, y) for y in (0, 1) for x in (0, 1)],
                                 [p[:3] for p in pixels])


if __name__ == "__main__":
    unittest.main()
