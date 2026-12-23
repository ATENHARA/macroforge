"""The watcher picks up the probe results that the addon saves after a game update."""
from __future__ import annotations

import dataclasses
import json
import unittest
from unittest import mock

from mforge import probestore, status, watcher
from tests.harness import ACCOUNT
from tests.test_agent_watcher import WatcherCase
from tests.test_status import BUILD, VERSION

NAMES = [f"Fn{i}" for i in range(10)]


def lua(value):
    """A Python value as the game would write it."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"[{json.dumps(k)}] = {lua(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "{" + ", ".join(lua(v) for v in value) + "}"
    return json.dumps(value)


def probe(build=BUILD, time="2026-12-22 10:00:00", names=NAMES, **changes):
    answer = {"pos": "Y", "neg": "Y", "both": "Y"}
    return {"format": 2, "time": time, "build": {"version": VERSION, "build": build, "toc": 16001},
            "slash": ["/cast"], "control": answer, "conditionals": {"harm": {**answer, "both": "N"}},
            "targets": {"player": "Y"}, "api": {"CreateMacro": "function"},
            "script": {"names": names, "members": {"C_Map": ["GetX"]}}, **changes}


class CollectTests(WatcherCase):
    def save(self, value, account=ACCOUNT):
        folder = self.sb.wow / "WTF" / "Account" / account / "SavedVariables"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "MacroForge.lua").write_text(f"MacroForgeProbe = {lua(value)}\n", encoding="utf-8")

    def stored(self):
        return probestore.stored_probe(self.settings)

    def test_a_probe_of_the_installed_build_is_stored_once(self):
        self.save(probe())
        with self.assertLogs("mforge", "INFO") as logged:  # the logger that watcher.log records
            self.assertTrue(probestore.collect_probe(self.settings))
        self.assertIn("saved the probe results", logged.output[0])
        self.assertEqual(self.stored(), probe())
        self.assertIn("C_Map.GetX", (self.settings.data / "api-names.txt").read_text("utf-8"))
        self.assertFalse(probestore.collect_probe(self.settings))
        self.save(probe(time="2026-12-23 10:00:00"))
        self.assertTrue(probestore.collect_probe(self.settings))

    def test_program_files_are_left_alone_so_that_updates_keep_working(self):
        before = sorted((self.sb.project / "reference").iterdir())
        self.save(probe())
        probestore.collect_probe(self.settings)
        self.assertEqual(sorted((self.sb.project / "reference").iterdir()), before)

    def test_another_build_or_an_older_result_is_not_taken(self):
        self.save(probe(build="1"))
        self.assertFalse(probestore.collect_probe(self.settings))
        self.assertEqual(self.stored(), {})
        self.save(probe())
        probestore.collect_probe(self.settings)
        self.save(probe(time="2026-12-01 10:00:00"))
        self.assertFalse(probestore.collect_probe(self.settings))

    def test_damaged_or_incomplete_results_never_replace_good_ones(self):
        good = probe(build="1")
        probestore.store_probe(self.settings, good)
        no_targets = probe()
        del no_targets["targets"]
        for bad in (no_targets, probe(names=[]), probe(names=NAMES[:4]), probe(conditionals={"x": 1}),
                    probe(slash=5), probe(build={"a": 1}), probe(control=[]), "text", 5, {}):
            with self.subTest(bad=bad):
                self.save(bad)
                self.assertFalse(probestore.collect_probe(self.settings))
                self.assertEqual(self.stored(), good)

    def test_every_account_is_searched(self):
        self.save(probe(build="1", time="2027-01-01 10:00:00"))
        self.save(probe(), account="OTHER#2")
        everyone = dataclasses.replace(self.settings, account="")
        self.assertTrue(probestore.collect_probe(everyone))

    def test_the_watcher_collects_it_and_survives_a_failure(self):
        self.save(probe())
        ticks = iter(range(10))
        watcher.run_watcher(self.settings, sleep=lambda s: None, stop=lambda: next(ticks) >= 2)
        self.assertEqual(self.stored(), probe())
        ticks = iter(range(10))
        with mock.patch.object(watcher, "collect_probe", side_effect=RuntimeError("boom")):
            watcher.run_watcher(self.settings, sleep=lambda s: None, stop=lambda: next(ticks) >= 2)

    def test_status_says_when_the_result_only_has_to_be_read(self):
        self.assertIn("log in", status.check_probe(self.settings).action)
        self.save(probe())
        self.assertIn("report", status.check_probe(self.settings).action)
        self.assertNotIn("log in", status.check_probe(self.settings).action)
        probestore.collect_probe(self.settings)
        self.assertTrue(status.check_probe(self.settings).ok)


if __name__ == "__main__":
    unittest.main()
