"""The guide's walking map ("Walking map"): an "extras" entry (read only by versions after
v0.24.0) with its own tag stream (walkmap-v...) from the guide's repo, parent the guide and
"with_parent": installed with the guide (its button, a pack's button, Install all, Update all),
updated with Update all, removed with the guide, never installed without it. Beta rules like
packs; a failed walking map doesn't undo the guide; a guide installed without it gets it at
the next check. Plus: an installed beta-only row shows its version under Latest.
Fake data only, hidden window."""
import gc
import json
import os
import shutil
import time
import tkinter as tk
import unittest

import tests  # noqa: F401  (temp home)
from am import config, errors, github, manifest, toc, ui
from tests import fixtures

WALK = {"folder": "Guide_WalkMap", "name": "Walking map", "repo": "gettic/Guide",
        "tag_prefix": "walkmap-", "parent": "Guide", "with_parent": True}
DOC = {"format": 1, "addons": [
    {"folder": "Guide", "name": "Guide", "repo": "gettic/Guide"},
    {"folder": "Other", "name": "Other", "repo": "gettic/Other"}],
    "packs": [
        {"folder": "Guide_Alliance", "name": "Alliance routes", "repo": "gettic/Guide",
         "tag_prefix": "alliance-", "parent": "Guide"}],
    "extras": [WALK]}
HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def parse(doc):
    return manifest.parse(json.dumps(doc), "https://example.invalid/addons.json")


class FakeTrash:
    def __init__(self, bin_dir, fail_for=()):
        self.bin_dir, self.fail_for = bin_dir, set(fail_for)
        os.makedirs(bin_dir, exist_ok=True)

    def available(self, _path):
        return "bin"

    def send(self, path):
        if os.path.basename(path) in self.fail_for:
            raise PermissionError(13, "in use", path)
        shutil.move(path, os.path.join(self.bin_dir, os.path.basename(path)))


class ManifestTests(unittest.TestCase):
    def test_flag_and_place(self):
        m = parse(DOC)
        self.assertEqual([a.folder for a in m.addons],
                         ["Guide", "Guide_Alliance", "Guide_WalkMap", "Other"])
        w = m.addons[2]
        self.assertEqual((w.parent, w.with_parent, w.tag_prefix), ("Guide", True, "walkmap-"))
        self.assertFalse(m.addons[1].with_parent)

    def test_flag_needs_true_and_a_parent(self):
        for extra in ({"with_parent": "yes"}, {"with_parent": 1}, {"parent": "../x"},
                      {"parent": None}):
            doc = json.loads(json.dumps(DOC))
            doc["extras"][0].update(extra)
            w = next(a for a in parse(doc).addons if a.folder == "Guide_WalkMap")
            self.assertFalse(w.with_parent, extra)

    def test_real_list_and_old_readers(self):
        with open(os.path.join(HERE, "addons.json"), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc, config.BUILTIN_LIST)
        for key in ("addons", "packs"):   # v0.24.0 and older never see it
            self.assertNotIn("AllinOneGuide_WalkMap", [a["folder"] for a in doc[key]])
        m = manifest.parse(json.dumps(doc), "https://example.invalid/addons.json")
        w = next(a for a in m.addons if a.folder == "AllinOneGuide_WalkMap")
        self.assertEqual((w.name, w.repo, w.tag_prefix, w.parent, w.with_parent),
                         ("Walking map", "gettic/All-in-One-Guide", "walkmap-", "AllinOneGuide", True))
        self.assertIn("Comes with the guide and is removed with it.", w.description)
        folders = [a.folder for a in m.addons]
        i = folders.index("AllinOneGuide")
        self.assertIn("AllinOneGuide_WalkMap", folders[i + 1:i + 4])   # indented under the guide

    def test_asset_name_exact(self):
        rel = github._trim(fixtures.release_json("walkmap-v0.1.0-beta.1", [
            fixtures.asset("AllinOneGuide-v0.1.0-beta.1.zip", "https://github.com/x/y/a.zip"),
            fixtures.asset("AllinOneGuide_WalkMap-v0.1.0-beta.1.zip", "https://github.com/x/y/b.zip")]))
        self.assertEqual(github.pick_asset(rel, "AllinOneGuide_WalkMap", "walkmap-")["name"],
                         "AllinOneGuide_WalkMap-v0.1.0-beta.1.zip")
        self.assertTrue(github.in_stream("walkmap-v0.1.0-beta.1", "walkmap-"))
        self.assertFalse(github.in_stream("walkmap-v0.1.0", ""))

    def test_beta_only_error_carries_version(self):
        with self.assertRaises(github.ReleaseError) as c:
            github.choose(None, {"tag": "walkmap-v0.1.0-beta.1"}, False, "walkmap-")
        self.assertEqual((c.exception.kind, c.exception.version), ("beta_only", "0.1.0-beta.1"))

    def test_texts(self):
        text = errors.remove_text("Guide", "bin", parts=["Walking map"])
        self.assertIn("Walking map is removed with it.", text)
        self.assertNotIn("removed with it", errors.remove_text("Guide", "bin"))
        self.assertEqual(errors.part_of("Walking map", "Guide"),
                         "Walking map comes with Guide and is removed with it.")


class WindowTests(unittest.TestCase):
    """The main window with the guide, a pack and the walking map (hidden, local fake GitHub)."""

    def setUp(self):
        self.work = fixtures.temp_dir("walkmap_")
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
        self.trash = FakeTrash(os.path.join(self.work, "bin"))

    def write(self, walk="normal", walk_version="0.1.0", broken=False, guide_broken=False):
        """walk: None = no walking map release yet, "beta" = only a pre-release, "normal"."""
        gh = os.path.join(self.work, "gh")
        url = lambda n: self.server.url + "dl/" + n
        g = fixtures.make_zip(os.path.join(gh, "dl", "Guide-v0.2.5.zip"), "Guide", "0.2.5")
        if guide_broken:
            g = fixtures.make_zip(os.path.join(gh, "dl", "Guide-v0.2.5.zip"), "Wrong", "0.2.5")
        a = fixtures.make_zip(os.path.join(gh, "dl", "Guide_Alliance-v1.0.0.zip"),
                              "Guide_Alliance", "1.0.0")
        wname = f"Guide_WalkMap-v{walk_version}.zip"
        w = fixtures.make_zip(os.path.join(gh, "dl", wname),
                              "Other" if broken else "Guide_WalkMap", walk_version)
        rels = [fixtures.release_json("alliance-v1.0.0", [fixtures.asset(
                    "Guide_Alliance-v1.0.0.zip", url("Guide_Alliance-v1.0.0.zip"), a)],
                    published="2026-11-02T00:00:00Z"),
                fixtures.release_json("v0.2.5", [fixtures.asset(
                    "Guide-v0.2.5.zip", url("Guide-v0.2.5.zip"), g)],
                    published="2026-11-01T00:00:00Z")]
        if walk:
            rels.insert(0, fixtures.release_json(f"walkmap-v{walk_version}", [fixtures.asset(
                wname, url(wname), w)], prerelease=walk == "beta",
                published="2026-11-03T00:00:00Z"))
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
                     detect=lambda: [], github_api=self.server.url + "api",
                     trash_api=self.trash, confirm=lambda *a: True)
        self.pump(app)
        self.pump(app)   # a missing walking map goes in right after the check
        return app

    def check_again(self, app):
        app.check_button.invoke()
        self.pump(app)
        self.pump(app)

    def cells(self, app, folder):
        return app._cells[[r.folder for r in app.rows].index(folder)]

    def installed(self, folder):
        return toc.installed(self.addons_dir, folder)

    def test_no_release_no_row(self):
        self.write(walk=None)
        app = self.make_app()
        self.assertEqual([r.folder for r in app.rows], ["Guide", "Guide_Alliance"])
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.assertEqual(self.installed("Guide"), (True, "0.2.5"))
        self.assertFalse(self.installed("Guide_WalkMap")[0])

    def test_comes_with_guide_button_and_is_indented(self):
        self.write()
        app = self.make_app()
        self.assertEqual([r.folder for r in app.rows], ["Guide", "Guide_Alliance", "Guide_WalkMap"])
        self.assertNotIn(str(self.cells(app, "Guide_WalkMap")["name"].cget("padding")), ("", "0"))
        self.assertFalse(self.installed("Guide_WalkMap")[0])   # no guide: never alone
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.assertEqual(self.installed("Guide"), (True, "0.2.5"))
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.1.0"))
        self.assertFalse(self.installed("Guide_Alliance")[0])   # packs stay the player's pick
        # installed part: no Uninstall of its own, the tooltip says why
        self.assertIsNone(app.remove_widgets["Guide_WalkMap"])
        self.assertEqual(self.cells(app, "Guide_WalkMap")["status_tip"].text,
                         "Walking map comes with Guide and is removed with it.")
        self.assertFalse(app.remove_row(app._row("Guide_WalkMap")))
        self.assertTrue(self.installed("Guide_WalkMap")[0])

    def test_own_button_brings_the_guide(self):
        self.write()
        app = self.make_app()
        app.row_widgets["Guide_WalkMap"][1].invoke()
        self.pump(app)
        self.assertTrue(self.installed("Guide")[0])
        self.assertTrue(self.installed("Guide_WalkMap")[0])

    def test_pack_button_brings_guide_and_walkmap(self):
        self.write()
        app = self.make_app()
        app.row_widgets["Guide_Alliance"][1].invoke()
        self.pump(app)
        for folder in ("Guide", "Guide_Alliance", "Guide_WalkMap"):
            self.assertTrue(self.installed(folder)[0], folder)

    def test_install_all_and_update_all(self):
        self.write()
        app = self.make_app()
        self.assertEqual(app._counts, (0, 1))   # the guide; the walking map comes with it
        app.all_button.invoke()   # Install all
        self.pump(app)
        self.assertTrue(self.installed("Guide_WalkMap")[0])
        self.assertFalse(self.installed("Guide_Alliance")[0])
        # a newer walking map: Update all updates it
        self.write(walk_version="0.2.0")
        self.check_again(app)
        self.assertEqual(app.all_button.cget("text"), "Update all")
        app.all_button.invoke()
        self.pump(app)
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.2.0"))

    def test_guide_update_also_updates_walkmap(self):
        self.write(walk_version="0.2.0")
        fixtures.make_addon_folder(self.addons_dir, "Guide", "0.2.0")
        fixtures.make_addon_folder(self.addons_dir, "Guide_WalkMap", "0.1.0")
        app = self.make_app()
        app.row_widgets["Guide"][1].invoke()   # the guide's own Update button
        self.pump(app)
        self.assertEqual(self.installed("Guide"), (True, "0.2.5"))
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.2.0"))

    def test_installed_guide_gets_missing_walkmap_at_check(self):
        """Out for the first time, or deleted by hand: the next check puts it in."""
        self.write()
        fixtures.make_addon_folder(self.addons_dir, "Guide", "0.2.5")
        app = self.make_app()
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.1.0"))
        fixtures.remove(os.path.join(self.addons_dir, "Guide_WalkMap"))   # by hand
        self.check_again(app)
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.1.0"))

    def test_removed_with_guide_and_reinstalled_with_it(self):
        self.write()
        app = self.make_app()
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        asked = []
        app.confirm = lambda title, text, *a: asked.append(text) or True
        self.assertTrue(app.remove_row(app._row("Guide")))
        self.pump(app)
        self.assertIn("Walking map is removed with it.", asked[0])
        self.assertFalse(self.installed("Guide")[0])
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        self.assertIn("Guide_WalkMap", os.listdir(self.trash.bin_dir))
        # not brought back by a check or Update all while the guide is uninstalled
        self.check_again(app)
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        # the guide's Install button: both come back
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.assertTrue(self.installed("Guide_WalkMap")[0])

    def test_guide_removed_by_hand_walkmap_left(self):
        """Guide folder deleted by hand: the check leaves the walking map as it is; Update
        all puts the guide back first (never the walking map alone); the leftover can also
        be uninstalled from its row (right-click), as the guide isn't there."""
        self.write(walk_version="0.2.0")
        fixtures.make_addon_folder(self.addons_dir, "Guide_WalkMap", "0.1.0")
        app = self.make_app()
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.1.0"))
        self.assertFalse(self.installed("Guide")[0])
        self.assertTrue(app.remove_row(app._row("Guide_WalkMap")))
        self.pump(app)
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        fixtures.make_addon_folder(self.addons_dir, "Guide_WalkMap", "0.1.0")
        app.render()
        app.update_all()
        self.pump(app)
        self.assertEqual(self.installed("Guide"), (True, "0.2.5"))
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.2.0"))

    def test_walkmap_fails_guide_still_done(self):
        self.write(broken=True)
        app = self.make_app()
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.assertEqual(self.installed("Guide"), (True, "0.2.5"))
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        self.assertEqual(app._row("Guide_WalkMap").state, "error")
        self.assertIsNone(app._row("Guide").state)
        self.assertIn("Walking map", app.message_var.get())

    def test_guide_fails_walkmap_not_installed(self):
        self.write(guide_broken=True)
        app = self.make_app()
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.assertFalse(self.installed("Guide")[0])
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        self.assertEqual(app._row("Guide_WalkMap").state, "error")

    def test_part_remove_fails_named(self):
        self.write()
        app = self.make_app()
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.trash.fail_for = {"Guide_WalkMap"}
        app.remove_row(app._row("Guide"))
        self.pump(app)
        self.assertFalse(self.installed("Guide")[0])
        self.assertIn("Walking map couldn't be removed", app.message_var.get())

    def test_beta_rules_and_installed_beta_latest(self):
        self.write(walk="beta", walk_version="0.1.0-beta.1")
        fixtures.make_addon_folder(self.addons_dir, "Guide", "0.2.5")
        app = self.make_app()
        # betas off: no row, nothing installed
        self.assertEqual([r.folder for r in app.rows], ["Guide", "Guide_Alliance"])
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        # betas on: the row shows and the check after the switch puts it in with the guide
        app.beta_var.set(True)
        app.toggle_betas()
        self.pump(app)
        self.pump(app)
        self.assertIn("Guide_WalkMap", [r.folder for r in app.rows])
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.1.0-beta.1"))
        # betas off again: installed, so the row stays, Latest shows the beta's version
        app.beta_var.set(False)
        app.toggle_betas()
        self.pump(app)
        self.assertIn("Guide_WalkMap", [r.folder for r in app.rows])
        self.assertEqual(self.cells(app, "Guide_WalkMap")["latest"].cget("text"), "v0.1.0-beta.1")
        cell = self.cells(app, "Guide_WalkMap")["status"]
        self.assertEqual((cell.cget("text"), str(cell.cget("style"))),
                         ("Beta installed", "Muted.TLabel"))
        # the guide's Uninstall (betas off) takes the beta walking map along
        self.assertIs(app.row_widgets["Guide"][1], app.remove_widgets["Guide"])
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        # guide reinstalled with betas off: no walking map (nothing but a beta to offer)
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.assertTrue(self.installed("Guide")[0])
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        # betas on again: it comes with the installed guide
        app.beta_var.set(True)
        app.toggle_betas()
        self.pump(app)
        self.pump(app)
        self.assertEqual(self.installed("Guide_WalkMap"), (True, "0.1.0-beta.1"))

    def test_beta_part_stays_tied_after_betas_off(self):
        """Tester/ui bug 1: an installed beta walking map while betas are off (no release
        to offer) is still part of the guide: no own Uninstall, the guide's Remove takes
        it along and says so, and its row goes with it."""
        self.write(walk="beta", walk_version="0.1.0-beta.1")
        fixtures.make_addon_folder(self.addons_dir, "Guide", "0.2.5")
        fixtures.make_addon_folder(self.addons_dir, "Guide_WalkMap", "0.1.0-beta.1")
        app = self.make_app()
        row = app._row("Guide_WalkMap")
        self.assertIsNone(row.addon)
        self.assertIsNone(app.remove_widgets["Guide_WalkMap"])
        self.assertIsNone(app.row_widgets["Guide_WalkMap"][1])
        self.assertFalse(app.remove_row(row))
        self.assertTrue(self.installed("Guide_WalkMap")[0])
        self.assertNotIn("Guide_WalkMap", app._removed())
        asked = []
        app.confirm = lambda title, text, *a: asked.append(text) or True
        self.assertTrue(app.remove_row(app._row("Guide")))
        self.pump(app)
        self.assertIn("Walking map is removed with it.", asked[0])
        self.assertFalse(self.installed("Guide")[0])
        self.assertFalse(self.installed("Guide_WalkMap")[0])
        self.assertNotIn("Guide_WalkMap", [r.folder for r in app.rows])   # no stale row
        self.assertEqual(len(app._cells), len(app.rows))
        self.check_again(app)
        self.assertNotIn("Guide_WalkMap", [r.folder for r in app.rows])

    def test_leftover_part_gets_uninstall(self):
        """ui bug 2: guide deleted by hand, walking map up to date (betas on): an Uninstall
        button, and no "removed with the guide" tooltip (the guide isn't there)."""
        self.write(walk="beta", walk_version="0.1.0-beta.1")
        config.save_settings({"show_betas": True})
        fixtures.make_addon_folder(self.addons_dir, "Guide_WalkMap", "0.1.0-beta.1")
        app = self.make_app()
        self.assertIsNotNone(app.remove_widgets["Guide_WalkMap"])
        self.assertEqual(self.cells(app, "Guide_WalkMap")["status_tip"].text, "")
        app.remove_widgets["Guide_WalkMap"].invoke()
        self.pump(app)
        self.assertFalse(self.installed("Guide_WalkMap")[0])

    def test_install_tooltip_names_the_guide(self):
        self.write()
        app = self.make_app()
        self.assertEqual(self.cells(app, "Guide_WalkMap")["button_tip"].text,
                         "Installs Guide too")
        self.assertEqual(self.cells(app, "Guide_Alliance")["button_tip"].text, "")
        app.row_widgets["Guide"][1].invoke()
        self.pump(app)
        self.assertNotEqual(self.cells(app, "Guide_WalkMap")["button_tip"].text,
                            "Installs Guide too")


if __name__ == "__main__":
    unittest.main()
