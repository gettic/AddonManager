"""The guide's Data Helper ("Guide Data Helper") in the addon list: a top-level entry in
"extras" (read only by versions after v0.24.0; older ones read "addons" (+ "packs") and never
see it) with its own tag stream (helper-v0.0.1) from the guide's repo, placed right after the
guide and its packs by "after". No row while it has no release or only a beta (betas off),
streams never mixed, Install all / Update all never install it, removed while not out = no
row, a hint when it goes in while Share game data is off. Fake data only, hidden window."""
import gc
import json
import os
import time
import tkinter as tk
import unittest

import tests  # noqa: F401  (temp home)
from am import config, github, manifest, toc, ui
from tests import fixtures

DOC = {"format": 1, "addons": [
    {"folder": "Guide", "name": "Guide", "repo": "gettic/Guide"},
    {"folder": "Other", "name": "Other", "repo": "gettic/Other"}],
    "packs": [
        {"folder": "Guide_Alliance", "name": "Alliance routes", "repo": "gettic/Guide",
         "tag_prefix": "alliance-", "parent": "Guide"}],
    "extras": [
        {"folder": "AllinOneGuideHelper", "name": "Guide Data Helper", "repo": "gettic/Guide",
         "tag_prefix": "helper-", "after": "Guide"}]}


def parse(doc):
    return manifest.parse(json.dumps(doc), "https://example.invalid/addons.json")


class ManifestTests(unittest.TestCase):
    def test_after_places_it_behind_the_guide_and_its_packs(self):
        m = parse(DOC)
        self.assertEqual([a.folder for a in m.addons],
                         ["Guide", "Guide_Alliance", "AllinOneGuideHelper", "Other"])
        helper = m.addons[2]
        self.assertEqual((helper.parent, helper.after, helper.tag_prefix),
                         ("", "Guide", "helper-"))

    def test_after_not_usable_stays_in_place(self):
        for after in ("Nope", "AllinOneGuideHelper", "Guide_Alliance", "../x", 5):
            doc = json.loads(json.dumps(DOC))
            doc["extras"][0]["after"] = after
            m = parse(doc)
            folders = [a.folder for a in m.addons]
            self.assertEqual(folders, ["Guide", "Guide_Alliance", "Other", "AllinOneGuideHelper"], after)
            self.assertEqual(m.addons[-1].after, "")

    def test_two_after_the_same_keep_their_order_and_chains_are_dropped(self):
        doc = json.loads(json.dumps(DOC))
        doc["extras"].append({"folder": "Second", "repo": "gettic/Guide", "tag_prefix": "second-",
                             "after": "Guide"})
        doc["extras"].append({"folder": "Chain", "repo": "gettic/Guide", "tag_prefix": "chain-",
                             "after": "AllinOneGuideHelper"})   # target is placed by "after" itself
        folders = [a.folder for a in parse(doc).addons]
        self.assertEqual(folders, ["Guide", "Guide_Alliance", "AllinOneGuideHelper", "Second", "Other",
                                   "Chain"])

    def test_old_readers_never_see_it(self):
        """v0.24.0 reads "addons" + "packs" (and ignores unknown keys), older ones "addons"
        only: neither gets the Data Helper (their Install all would add it)."""
        for doc in ({"format": 1, "addons": DOC["addons"]},
                    {"format": 1, "addons": DOC["addons"], "packs": DOC["packs"]}):
            self.assertNotIn("AllinOneGuideHelper", [a.folder for a in parse(doc).addons])
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(os.path.join(here, "addons.json"), encoding="utf-8") as f:
            real = json.load(f)
        for key in ("addons", "packs"):
            self.assertNotIn("AllinOneGuideHelper", [a["folder"] for a in real[key]])

    def test_real_list(self):
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(os.path.join(here, "addons.json"), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertNotIn("AllinOneGuideHelper", [a["folder"] for a in doc["addons"]])
        m = manifest.parse(json.dumps(doc), "https://example.invalid/addons.json")
        folders = [a.folder for a in m.addons]
        i = folders.index("AllinOneGuide")
        self.assertEqual(folders[i + 1:i + 5], ["AllinOneGuide_Alliance", "AllinOneGuide_Horde",
                                                "AllinOneGuide_WalkMap", "AllinOneGuideHelper"])
        h = m.addons[i + 4]
        self.assertEqual((h.name, h.repo, h.tag_prefix, h.parent),
                         ("Guide Data Helper", "gettic/All-in-One-Guide", "helper-", ""))
        for word in ("Addon Manager shares them while WoW is closed", "Settings",
                     "No guide needed", "data kept private"):
            self.assertIn(word, h.description)
        self.assertEqual(doc, config.BUILTIN_LIST)


class StreamTests(unittest.TestCase):
    def test_streams_kept_apart(self):
        for tag in ("helper-v0.0.1", "helper-0.0.1-beta.1"):
            self.assertTrue(github.in_stream(tag, "helper-"), tag)
            self.assertFalse(github.in_stream(tag), tag)
            self.assertFalse(github.in_stream(tag, "alliance-"), tag)
        for tag in ("v1.0.0", "alliance-v1.0.0", "horde-v1.0.0", "helperx-v1.0.0"):
            self.assertFalse(github.in_stream(tag, "helper-"), tag)

    def test_asset_name_exact(self):
        rel = fixtures.release_json("helper-v0.0.1", [
            fixtures.asset("AllinOneGuide-v0.0.1.zip", "https://github.com/x/y/a.zip")])
        rel = github._trim(rel)
        self.assertIsNone(github.pick_asset(rel, "AllinOneGuideHelper", "helper-"))
        rel["assets"].append({"name": "AllinOneGuideHelper-v0.0.1.zip",
                              "url": "https://github.com/x/y/b.zip", "state": "uploaded"})
        self.assertEqual(github.pick_asset(rel, "AllinOneGuideHelper", "helper-")["name"],
                         "AllinOneGuideHelper-v0.0.1.zip")


class RowRuleTests(unittest.TestCase):
    def test_hidden_rule(self):
        helper = parse(DOC).addons[2]
        shown = {"AllinOneGuideHelper"}
        self.assertTrue(ui._hidden_pack(helper, github.ReleaseError("not_out"), shown, False))
        # only a beta out and betas off: hidden too (shown before or not)
        self.assertTrue(ui._hidden_pack(helper, github.ReleaseError("beta_only"), shown, False))
        self.assertTrue(ui._hidden_pack(helper, github.ReleaseError("beta_only"), set(), False))
        self.assertFalse(ui._hidden_pack(helper, github.ReleaseError("beta_only"), set(), True))
        self.assertTrue(ui._hidden_pack(helper, github.ReleaseError("offline"), set(), False))
        self.assertFalse(ui._hidden_pack(helper, github.ReleaseError("offline"), shown, False))

    def test_stats_worker_counts_every_listed_addon(self):
        """The usage count's ADDONS (wrangler.toml, SETUP.md, worker.js note) names every
        folder in the list, the Data Helper included."""
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        folders = [a["folder"] for a in config.BUILTIN_LIST["addons"] + config.BUILTIN_LIST["packs"]
                   + config.BUILTIN_LIST["extras"]]
        for name in ("wrangler.toml", "SETUP.md", "worker.js"):
            with open(os.path.join(here, "stats_worker", name), encoding="utf-8") as f:
                line = next(ln for ln in f if "ADDONS" in ln and "GuildHub," in ln)
            listed = line.split("GuildHub", 1)[1]
            for folder in folders:
                if folder != "GuildHub":
                    self.assertIn("," + folder + ",", "," + listed.replace('"', ",")
                                  .replace("`", ",").replace(" ", ",") + ",", (name, folder))


class WindowTests(unittest.TestCase):
    """The main window with the guide, a pack and the helper (hidden, local fake GitHub)."""

    def setUp(self):
        self.work = fixtures.temp_dir("helper_entry_")
        self.root_dir, self.addons_dir = fixtures.make_fake_wow(os.path.join(self.work, "wow"))
        config.save_settings({})
        self.root = tk.Tk()
        self.root.withdraw()
        gh = os.path.join(self.work, "gh")
        self.server = fixtures.LocalServer(gh)
        self.server.__enter__()
        os.makedirs(os.path.join(gh, "dl"))
        self.api_dir = os.path.join(gh, "api")
        self.list_path = os.path.join(gh, "addons.json")
        with open(self.list_path, "w", encoding="utf-8") as f:
            json.dump({"format": 1, "addons": DOC["addons"][:1], "packs": DOC["packs"],
                       "extras": DOC["extras"]}, f)

    def write(self, helper=None):
        """helper: None = no helper release yet, "beta" = only a pre-release, "normal"."""
        gh = os.path.join(self.work, "gh")
        url = lambda n: self.server.url + "dl/" + n
        g = fixtures.make_zip(os.path.join(gh, "dl", "Guide-v0.2.5.zip"), "Guide", "0.2.5")
        a = fixtures.make_zip(os.path.join(gh, "dl", "Guide_Alliance-v1.0.0.zip"),
                              "Guide_Alliance", "1.0.0")
        h = fixtures.make_zip(os.path.join(gh, "dl", "AllinOneGuideHelper-v0.0.1.zip"),
                              "AllinOneGuideHelper", "0.0.1")
        rels = [fixtures.release_json("alliance-v1.0.0", [fixtures.asset(
                    "Guide_Alliance-v1.0.0.zip", url("Guide_Alliance-v1.0.0.zip"), a)],
                    published="2026-11-02T00:00:00Z"),
                fixtures.release_json("v0.2.5", [fixtures.asset(
                    "Guide-v0.2.5.zip", url("Guide-v0.2.5.zip"), g)],
                    published="2026-11-01T00:00:00Z")]
        if helper:
            rels.insert(0, fixtures.release_json("helper-v0.0.1", [fixtures.asset(
                "AllinOneGuideHelper-v0.0.1.zip", url("AllinOneGuideHelper-v0.0.1.zip"), h)],
                prerelease=helper == "beta", published="2026-11-03T00:00:00Z"))
        fixtures.write_releases(self.api_dir, "gettic/Guide", rels)

    def tearDown(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self.root = None
        gc.collect()
        self.server.__exit__(None, None, None)
        fixtures.remove(self.work)

    def pump(self, app, timeout=15):
        end = time.time() + timeout
        self.root.update()
        while app.busy and time.time() < end:
            self.root.update()
            time.sleep(0.02)
        for _ in range(5):
            self.root.update()
            time.sleep(0.02)

    def make_app(self):
        app = ui.App(self.root, self.list_path, True, self.root_dir, check_game=lambda: False,
                     detect=lambda: [], github_api=self.server.url + "api")
        self.pump(app)
        return app

    def cells(self, app, folder):
        return app._cells[[r.folder for r in app.rows].index(folder)]

    def test_no_release_no_row_and_update_all_fine(self):
        self.write(helper=None)
        fixtures.make_addon_folder(self.addons_dir, "Guide", "0.2.0")
        app = self.make_app()
        self.assertEqual([r.folder for r in app.rows], ["Guide", "Guide_Alliance"])
        self.assertEqual(app.all_button.cget("text"), "Update all")
        app.all_button.invoke()
        self.pump(app)
        self.assertEqual(toc.installed(self.addons_dir, "Guide"), (True, "0.2.5"))
        self.assertFalse(toc.installed(self.addons_dir, "AllinOneGuideHelper")[0])

    def test_update_all_and_install_all_never_add_it(self):
        """Tester bug 1: a Data Helper the player never picked stays out of Update all and
        Install all (like a pack); only its own Install button puts it in."""
        self.write(helper="normal")
        fixtures.make_addon_folder(self.addons_dir, "Guide", "0.2.0")
        app = self.make_app()
        self.assertIn("AllinOneGuideHelper", [r.folder for r in app.rows])
        self.assertEqual(app._counts, (1, 0))   # the guide's update only, nothing "missing"
        app.all_button.invoke()   # Update all
        self.pump(app)
        self.assertEqual(toc.installed(self.addons_dir, "Guide"), (True, "0.2.5"))
        self.assertFalse(toc.installed(self.addons_dir, "AllinOneGuideHelper")[0])
        # Install all with nothing installed: the guide yes, pack + helper no
        fixtures.remove(os.path.join(self.addons_dir, "Guide"))
        app.render()
        self.assertEqual(app.all_button.cget("text"), "Install all")
        app.all_button.invoke()
        self.pump(app)
        self.assertTrue(toc.installed(self.addons_dir, "Guide")[0])
        self.assertFalse(toc.installed(self.addons_dir, "AllinOneGuideHelper")[0])
        self.assertFalse(toc.installed(self.addons_dir, "Guide_Alliance")[0])
        self.assertIn("disabled", app.all_button.state())   # only own buttons left
        # once installed (the player picked it), Update all keeps it up to date
        fixtures.make_addon_folder(self.addons_dir, "AllinOneGuideHelper", "0.0.0")
        app.render()
        self.assertEqual(app.all_button.cget("text"), "Update all")
        app.all_button.invoke()
        self.pump(app)
        self.assertEqual(toc.installed(self.addons_dir, "AllinOneGuideHelper"), (True, "0.0.1"))

    def test_beta_only_hidden_until_betas_on(self):
        self.write(helper="beta")
        app = self.make_app()
        self.assertEqual([r.folder for r in app.rows], ["Guide", "Guide_Alliance"])
        self.assertNotIn("beta", app.message_var.get().lower())
        app.beta_var.set(True)
        app.toggle_betas()
        self.pump(app)
        self.assertEqual([r.folder for r in app.rows],
                         ["Guide", "Guide_Alliance", "AllinOneGuideHelper"])
        pad = str(self.cells(app, "AllinOneGuideHelper")["name"].cget("padding"))
        self.assertIn(pad, ("", "0"))   # top-level, not indented like a pack
        latest = self.cells(app, "AllinOneGuideHelper")["latest"].cget("text")
        self.assertEqual(latest, "v0.0.1 (beta)")
        app.row_widgets["AllinOneGuideHelper"][1].invoke()
        self.pump(app)
        self.assertEqual(toc.installed(self.addons_dir, "AllinOneGuideHelper"), (True, "0.0.1"))
        self.assertFalse(toc.installed(self.addons_dir, "Guide")[0])   # no dependency
        # betas off again: installed, so the row stays
        app.beta_var.set(False)
        app.toggle_betas()
        self.pump(app)
        self.assertIn("AllinOneGuideHelper", [r.folder for r in app.rows])

    def test_hint_when_sharing_is_off(self):
        self.write(helper="normal")
        config.save_settings({"share_game_data": False})
        app = self.make_app()
        app.row_widgets["AllinOneGuideHelper"][1].invoke()
        self.pump(app)
        self.assertIn("Share game data is off in Settings, so its data stays on this PC.",
                      app.message_var.get())
        # sharing on: no hint
        fixtures.remove(os.path.join(self.addons_dir, "AllinOneGuideHelper"))
        config.save_settings({})
        app.render()
        app.row_widgets["AllinOneGuideHelper"][1].invoke()
        self.pump(app)
        self.assertNotIn("Share game data is off", app.message_var.get())
        self.assertIn("Guide Data Helper", app.message_var.get())

    def test_normal_release_installs_alone(self):
        self.write(helper="normal")
        app = self.make_app()
        app.row_widgets["AllinOneGuideHelper"][1].invoke()
        self.pump(app)
        self.assertEqual(toc.installed(self.addons_dir, "AllinOneGuideHelper"), (True, "0.0.1"))
        self.assertFalse(toc.installed(self.addons_dir, "Guide")[0])
        self.assertEqual(toc.installed(self.addons_dir, "Guide_Alliance")[0], False)

    def test_installed_then_removed_while_not_out_leaves(self):
        self.write(helper=None)
        fixtures.make_addon_folder(self.addons_dir, "AllinOneGuideHelper", "0.0.1")
        app = self.make_app()
        self.assertIn("AllinOneGuideHelper", [r.folder for r in app.rows])
        self.assertEqual(self.cells(app, "AllinOneGuideHelper")["status"].cget("text"), "Not out yet")
        fixtures.remove(os.path.join(self.addons_dir, "AllinOneGuideHelper"))
        app._handle(("removed", "AllinOneGuideHelper", "bin"))
        self.assertNotIn("AllinOneGuideHelper", [r.folder for r in app.rows])
        self.assertEqual(len(app._cells), len(app.rows))

    def test_selftest_beta_only_and_not_out(self):
        import main
        for helper, want in ((None, ([], ["AllinOneGuideHelper"])), ("beta", (["AllinOneGuideHelper"], []))):
            self.write(helper=helper)
            m = manifest.load(self.list_path, allow_local=True)
            api = github.api_base(self.server.url + "api", True)
            addons, problems, beta_only = main._selftest_releases(m.addons, api)
            addons, problems, not_out = main._selftest_not_out(addons, problems)
            self.assertEqual((problems, (beta_only, not_out)), ({}, want), helper)


if __name__ == "__main__":
    unittest.main()
