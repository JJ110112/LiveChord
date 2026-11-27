"""Jam music user edits (data/jam_user.json overlay).

jam_tracks.json and jam_library_styles.json are regenerated (build script,
every library scan), so the user's "add this folder" / "remove this song"
must live in a separate overlay — otherwise the next rescan silently undoes
them. These tests pin that the overlay is applied on read, survives a
regenerated base file, and never loses or duplicates songs.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import jam_tracks_api as jam  # noqa: E402
import music_api  # noqa: E402


def _t(path, style="Jazz"):
    return {"path": path, "title": Path(path).stem, "artist": "", "style": style}


class JamUserOverlayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.base_file = d / "jam_tracks.json"
        self.lib_file = d / "jam_library_styles.json"
        self.user_file = d / "jam_user.json"
        self._write_base([_t("@1/Jazz/a.flac"), _t("@1/Jazz/b.flac")])
        self.lib_file.write_text(json.dumps({"styles": {"器樂(鋼琴)": [_t("@1/Piano/p.flac", "器樂(鋼琴)")]}}), encoding="utf-8")
        self.folder = [{"path": "@1/Mine/x.flac", "title": "x"}, {"path": "@1/Mine/y.flac", "title": "y"},
                       {"path": "@1/Jazz/a.flac", "title": "a"}]
        self.patches = [
            mock.patch.object(jam, "JAM_TRACKS_FILE", self.base_file),
            mock.patch.object(jam, "LIBRARY_STYLES_FILE", self.lib_file),
            mock.patch.object(jam, "JAM_USER_FILE", self.user_file),
            mock.patch.object(music_api, "_tracks_for_source", lambda *a: ("f", list(self.folder))),
        ]
        for p in self.patches:
            p.start()
        jam._cache.update({"mtime": 0, "data": None})
        jam._lib_styles_cache.update({"mtime": 0, "data": {}})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _write_base(self, tracks):
        self.base_file.write_text(json.dumps({"tracks": tracks, "by_style": {"Jazz": len(tracks)}}), encoding="utf-8")
        jam._cache.update({"mtime": 0, "data": None})

    def _paths(self, style):
        return [t["path"] for t in jam.jam_style_tracks(style)]

    def test_add_folder_appends_without_duplicating_generated_songs(self):
        res = jam.jam_add_folder(jam.JamAddFolderIn(folder="@1/Mine", style="Jazz"))
        # a.flac is already in the curated Jazz sample — it must not appear twice.
        self.assertEqual(res["added"], 2)
        self.assertEqual(res["already"], 1)
        self.assertEqual(self._paths("Jazz"), ["@1/Jazz/a.flac", "@1/Jazz/b.flac", "@1/Mine/x.flac", "@1/Mine/y.flac"])
        again = jam.jam_add_folder(jam.JamAddFolderIn(folder="@1/Mine", style="Jazz"))
        self.assertEqual(again["added"], 0)

    def test_new_style_shows_in_style_list(self):
        jam.jam_add_folder(jam.JamAddFolderIn(folder="@1/Mine", style="我的 Jam"))
        styles = {s["name"]: s["count"] for s in jam.jam_tracks_styles()["styles"]}
        self.assertEqual(styles.get("我的 Jam"), 3)
        self.assertEqual(styles.get("器樂(鋼琴)"), 1)

    def test_removed_generated_song_stays_hidden_after_rebuild(self):
        jam.jam_remove_track(jam.JamRemoveIn(style="Jazz", path="@1/Jazz/b.flac"))
        self.assertNotIn("@1/Jazz/b.flac", self._paths("Jazz"))
        # The builder rewrites jam_tracks.json (new mtime, same song) — the
        # user's removal must still apply, or the library scan undoes it.
        self._write_base([_t("@1/Jazz/a.flac"), _t("@1/Jazz/b.flac"), _t("@1/Jazz/c.flac")])
        self.assertEqual(self._paths("Jazz"), ["@1/Jazz/a.flac", "@1/Jazz/c.flac"])

    def test_removing_last_song_of_user_style_drops_the_style(self):
        self.folder = [{"path": "@1/Mine/x.flac", "title": "x"}]
        jam.jam_add_folder(jam.JamAddFolderIn(folder="@1/Mine", style="Solo"))
        jam.jam_remove_track(jam.JamRemoveIn(style="Solo", path="@1/Mine/x.flac"))
        names = [s["name"] for s in jam.jam_tracks_styles()["styles"]]
        self.assertNotIn("Solo", names)
        self.assertEqual(json.loads(self.user_file.read_text(encoding="utf-8"))["added"], {})

    def test_re_adding_folder_restores_a_removed_song(self):
        jam.jam_remove_track(jam.JamRemoveIn(style="Jazz", path="@1/Jazz/a.flac"))
        res = jam.jam_add_folder(jam.JamAddFolderIn(folder="@1/Mine", style="Jazz"))
        self.assertEqual(res["restored"], 1)
        self.assertIn("@1/Jazz/a.flac", self._paths("Jazz"))

    def test_remove_only_affects_that_style(self):
        jam.jam_add_folder(jam.JamAddFolderIn(folder="@1/Mine", style="Other"))
        jam.jam_remove_track(jam.JamRemoveIn(style="Other", path="@1/Jazz/a.flac"))
        self.assertIn("@1/Jazz/a.flac", self._paths("Jazz"))
        self.assertNotIn("@1/Jazz/a.flac", self._paths("Other"))


    def test_deleted_generated_style_stays_gone_after_rebuild(self):
        jam.jam_delete_style(jam.JamStyleIn(style="Jazz"))
        self.assertNotIn("Jazz", [s["name"] for s in jam.jam_tracks_styles()["styles"]])
        self.assertEqual(self._paths("Jazz"), [])
        # A library scan rewrites the generated file — the deletion must hold.
        self._write_base([_t("@1/Jazz/a.flac"), _t("@1/Jazz/z.flac")])
        self.assertNotIn("Jazz", [s["name"] for s in jam.jam_tracks_styles()["styles"]])

    def test_deleting_user_style_drops_its_songs(self):
        jam.jam_add_folder(jam.JamAddFolderIn(folder="@1/Mine", style="Mine"))
        jam.jam_delete_style(jam.JamStyleIn(style="Mine"))
        self.assertNotIn("Mine", [s["name"] for s in jam.jam_tracks_styles()["styles"]])
        data = json.loads(self.user_file.read_text(encoding="utf-8"))
        self.assertNotIn("Mine", data["added"])
        self.assertNotIn("Mine", data["hidden_styles"])  # nothing generated to hide

    def test_adding_to_a_deleted_style_brings_it_back(self):
        jam.jam_delete_style(jam.JamStyleIn(style="Jazz"))
        jam.jam_add_folder(jam.JamAddFolderIn(folder="@1/Mine", style="Jazz"))
        self.assertIn("Jazz", [s["name"] for s in jam.jam_tracks_styles()["styles"]])
        self.assertIn("@1/Mine/x.flac", self._paths("Jazz"))

if __name__ == "__main__":
    unittest.main()
