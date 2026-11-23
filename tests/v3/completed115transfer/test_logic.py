"""Critical completion and path rules, independent of external services."""
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

from support import logic


class SeasonRules(unittest.TestCase):
    def snapshot(self, count=3):
        return logic.season_snapshot([{'season_number': 1, 'episode_count': count}], [
            {'season_number': 1, 'episode_number': i, 'air_date': '2026-11-20'} for i in range(1, 4)], 1)

    def test_99_count_never_means_complete(self):
        with self.assertRaises(logic.Deferred):
            self.snapshot(99)

    def test_manual_count_corrects_metadata_without_network_dates(self):
        snapshot = logic.season_snapshot([], [], 1, manual_total=3, manual=True)
        self.assertEqual(snapshot['required'], [1, 2, 3])

    def test_missing_episode_is_not_hidden_by_duplicate(self):
        with self.assertRaises(logic.Deferred):
            logic.check_coverage([{'episodes': [1]}, {'episodes': [1]}, {'episodes': [3]}], {1, 2, 3})

    def test_multi_episode_file_coverage(self):
        logic.check_coverage([{'episodes': [1, 2]}, {'episodes': [3]}], {1, 2, 3})

    def test_low_tmdb_count_with_extra_local_episodes_waits(self):
        with self.assertRaises(logic.Deferred):
            logic.check_coverage([{'episodes': [1, 2, 3]}], {1, 2})

    def test_specials_are_never_automatically_admitted(self):
        with self.assertRaises(logic.Deferred):
            logic.season_snapshot([], [], 0, manual_total=1, manual=True)

    def test_two_observations_must_be_24_hours_apart(self):
        snapshot = self.snapshot()
        first, ready, _ = logic.observe(snapshot, {}, 100000, date(2026, 11, 23))
        self.assertFalse(ready)
        early, ready, _ = logic.observe(snapshot, first, 100001, date(2026, 11, 23))
        self.assertFalse(ready)
        last, ready, _ = logic.observe(snapshot, early, 186400, date(2026, 11, 24))
        self.assertTrue(ready)
        self.assertEqual(last['checks'], 2)

    def test_future_air_date_and_three_day_delay(self):
        snapshot = self.snapshot()
        first, _, _ = logic.observe(snapshot, {}, 1, date(2026, 11, 19))
        _, ready, _ = logic.observe(snapshot, first, 100000, date(2026, 11, 22))
        self.assertFalse(ready)
        _, ready, _ = logic.observe(snapshot, first, 100000, date(2026, 11, 23))
        self.assertTrue(ready)

    def test_changed_metadata_restarts_stability(self):
        snapshot = self.snapshot()
        first, _, _ = logic.observe(snapshot, {}, 1, date(2026, 11, 23))
        snapshot['dates'][0][1] = '2026-11-19'
        changed, ready, _ = logic.observe(snapshot, first, 100000, date(2026, 11, 24))
        self.assertFalse(ready)
        self.assertEqual(changed['checks'], 1)

    def test_unknown_dates_and_other_seasons_do_not_fill_targets(self):
        with self.assertRaises(logic.Deferred):
            logic.season_snapshot([{'season_number': 1, 'episode_count': 1}],
                                 [{'season_number': 2, 'episode_number': 1, 'air_date': '2026-11-20'}], 1)
        with self.assertRaises(logic.Deferred):
            logic.season_snapshot([{'season_number': 1, 'episode_count': 1}],
                                 [{'season_number': 1, 'episode_number': 1, 'air_date': None}], 1)

    def test_parsing_rejects_ambiguity_and_bad_ranges(self):
        self.assertEqual(logic.numbers('E01-E03', 'E'), {1, 2, 3})
        self.assertEqual(logic.numbers('S01-S02', 'S'), {1, 2})
        self.assertFalse(logic.numbers('E03-E01', 'E'))
        self.assertFalse(logic.numbers('Season 1', 'S'))


class PathRules(unittest.TestCase):
    def test_prefix_sibling_traversal_and_nonvideos_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'library'
            sibling = Path(temp) / 'library-other'
            root.mkdir()
            sibling.mkdir()
            outside = sibling / 'S01E01.mkv'
            outside.write_bytes(b'video')
            with self.assertRaises(ValueError):
                logic.local_file(str(outside), str(root))
            nfo = root / 'S01E01.nfo'
            nfo.write_text('not video')
            with self.assertRaises(ValueError):
                logic.local_file(str(nfo), str(root))
            with self.assertRaises(ValueError):
                logic.local_file('relative.mkv', str(root))

    def test_symlink_cannot_escape_selected_library(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'library'
            root.mkdir()
            outside = Path(temp) / 'outside.mkv'
            outside.write_bytes(b'video')
            link = root / 'link.mkv'
            try:
                link.symlink_to(outside)
            except OSError:
                self.skipTest('OS disallows symlink creation')
            with self.assertRaises(ValueError):
                logic.local_file(str(link), str(root))

    def test_remote_targets_stay_in_selected_root(self):
        self.assertEqual(logic.remote_path('/cloud/show/S01/a.mkv', '/cloud'), '/cloud/show/S01/a.mkv')
        for path in ('/cloud-other/a.mkv', '/cloud/../other/a.mkv', '/cloud', 'cloud/a.mkv'):
            with self.assertRaises(ValueError):
                logic.remote_path(path, '/cloud')

    def test_history_uses_real_local_files_of_exact_season(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'S01E01.mkv'
            path.write_bytes(b'video')
            row = {'status': True, 'seasons': 'S01', 'episodes': 'E01', 'dest_storage': 'local', 'dest': str(path)}
            self.assertEqual(len(logic.collect_files([row], 1, temp)), 1)
            self.assertFalse(logic.collect_files([dict(row, seasons='S00'), dict(row, seasons='S02'),
                                                  dict(row, dest_storage='u115')], 1, temp))
            path.unlink()
            self.assertFalse(logic.collect_files([row], 1, temp))
