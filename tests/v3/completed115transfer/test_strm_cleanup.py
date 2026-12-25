"""Local STRM verification for post-upload and historical backfill cleanup (0 115 API calls)."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_cleanup
from test_workflow import buttons

cleanup = sys.modules['app.plugins.completed115transfer.cleanup']


class StrmCleanup(unittest.TestCase):
    setUp = test_cleanup.SeasonCleanup.setUp
    start_plugin = test_cleanup.SeasonCleanup.start_plugin
    assert_local_intact = test_cleanup.SeasonCleanup.assert_local_intact

    def make_strm_root(self) -> Path:
        root = self.root / 'strm' / '115网盘'
        (root / '电视剧').mkdir(parents=True, exist_ok=True)
        return root

    def write_strm(self, season_dir: Path, name: str, url: str) -> Path:
        season_dir.mkdir(parents=True, exist_ok=True)
        p = season_dir / name
        p.write_text(url + '\n', encoding='utf-8')
        return p

    def test_strm_mode_notifies_cms_first_waits_for_strm_then_cleans_with_zero_115_queries(self):
        strm_root = self.make_strm_root()
        self.config['strm_directory'] = str(strm_root)
        plugin, key = self.start_plugin(enabled=True)

        # First cycle: uploads videos, notifies CMS BEFORE cleanup, then waits for STRM.
        plugin.run_cycle()
        job = plugin._jobs[key]
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(job['cms_notify']['state'], 'sent')
        self.assertEqual(self.gateway.cms_jobs, [key])
        self.assertEqual(job['cleanup']['state'], 'waiting_strm')
        self.assertEqual(job['cleanup']['attempts'], 0)
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)
        page_text = str(plugin.get_page())
        self.assertIn('等待 STRM', page_text)

        # Card allows quick "check" on waiting_strm without resetting completed upload state.
        actions = {b['params']['action']: b['params'] for _, b in buttons(plugin.get_page())
                   if b['params'].get('job_id') == key}
        self.assertEqual(set(actions), {'check', 'stop'})

        # Only episode 1 STRM generated -> still waiting_strm, 0 115 calls.
        season_dir = strm_root / '电视剧' / 'Example (2026) {tmdb=123}' / 'Season 01'
        self.write_strm(season_dir, 'Example.S01E01.2026.1080p.strm', 'http://192.168.31.2:9527/d/ep1.mkv')
        queries_before = self.gateway.queries
        self.assertTrue(plugin.api_quick(actions['check'])['success'])
        self.assertEqual(job['state'], 'completed')
        with patch.object(self.gateway, 'remote_item', side_effect=AssertionError('must not query 115')):
            plugin.run_cycle()
        self.assertEqual(job['cleanup']['state'], 'waiting_strm')
        self.assertIn('[2]', job['cleanup']['message'])
        self.assertEqual(job['cleanup']['attempts'], 0)
        self.assertEqual(self.gateway.queries, queries_before)
        self.assert_local_intact()

        # Episode 2 STRM generated -> scan wakes waiting_strm and cleans up with 0 115 calls.
        self.write_strm(season_dir, 'Example.S01E02.2026.1080p.strm', 'http://192.168.31.2:9527/d/ep2.mkv')
        plugin.api_scan()
        with patch.object(self.gateway, 'remote_item', side_effect=AssertionError('must not query 115')):
            plugin.run_cycle()
        self.assertEqual(job['cleanup']['state'], 'completed')
        self.assertEqual(self.gateway.detached, [('QB', self.tid)])
        self.assertFalse(any(s.exists() or d.exists() for s, d in self.pairs))
        self.assertTrue(self.other_video.exists() and self.shared.exists())
        self.assertEqual(self.gateway.cms_jobs, [key])

    def test_strm_manual_backfill_cleans_after_remount_with_zero_115_queries(self):
        strm_root = self.make_strm_root()
        plugin, key = self.start_plugin(enabled=False)
        plugin.run_cycle()
        job = plugin._jobs[key]
        # Simulate NAS remount changing st_dev on recorded upload signatures.
        for item in job['manifest']:
            item['signature']['dev'] += 42
        plugin._persist()

        self.config['strm_directory'] = str(strm_root)
        plugin.init_plugin(self.config)
        season_dir = strm_root / '电视剧' / 'Example (2026) {tmdb-123}' / 'Season 1'
        self.write_strm(season_dir, 'Example.S01E01.strm', 'https://strm.example.com/d/1.mkv')
        self.write_strm(season_dir, 'Example.S01E02.strm', 'https://strm.example.com/d/2.mkv')

        actions = {b['params']['action']: b['params'] for _, b in buttons(plugin.get_page())
                   if b['params'].get('job_id') == key}
        self.assertTrue(plugin.api_quick(actions['cleanup_now'])['success'])
        with patch.object(self.gateway, 'remote_item', side_effect=AssertionError('must not query 115')), \
                patch.object(self.gateway, 'verify_history_batch', side_effect=AssertionError('must not query 115')):
            plugin.run_cycle()
        self.assertEqual(plugin._jobs[key]['cleanup']['state'], 'completed')
        self.assertEqual(self.gateway.detached, [('QB', self.tid)])
        self.assertFalse(any(s.exists() or d.exists() for s, d in self.pairs))
        self.assertTrue(self.other_video.exists())

    def test_strm_manual_backfill_pauses_on_missing_or_duplicate_or_invalid_urls(self):
        strm_root = self.make_strm_root()
        plugin, key = self.start_plugin(enabled=False)
        plugin.run_cycle()
        self.config['strm_directory'] = str(strm_root)
        plugin.init_plugin(self.config)

        season_dir = strm_root / '电视剧' / 'Example (2026) {tmdb=123}' / 'Season 01'
        # Duplicate URL across both episodes must fail closed.
        self.write_strm(season_dir, 'Example.S01E01.strm', 'http://192.168.31.2:9527/d/same.mkv')
        self.write_strm(season_dir, 'Example.S01E02.strm', 'http://192.168.31.2:9527/d/same.mkv')
        actions = {b['params']['action']: b['params'] for _, b in buttons(plugin.get_page())
                   if b['params'].get('job_id') == key}
        self.assertTrue(plugin.api_quick(actions['cleanup_now'])['success'])
        plugin.run_cycle()
        self.assertEqual(plugin._jobs[key]['cleanup']['state'], 'paused')
        self.assertIn('重复播放地址', plugin._jobs[key]['cleanup']['message'])
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)

        # Invalid/empty STRM for E02 must also pause.
        self.write_strm(season_dir, 'Example.S01E02.strm', 'not-a-url')
        plugin.api_retry({'job_id': key})
        plugin.run_cycle()
        self.assertEqual(plugin._jobs[key]['cleanup']['state'], 'paused')
        self.assertIn('无效链接', plugin._jobs[key]['cleanup']['message'])
        self.assert_local_intact()

    def test_strm_nfo_fallback_multi_episode_season_boundary_and_config_guards(self):
        strm_root = self.make_strm_root()
        # Folder without {tmdb=...} tag, identified via tvshow.nfo, plus Season 10 decoy.
        series_dir = strm_root / '电视剧' / 'Example (2026)'
        series_dir.mkdir(parents=True)
        (series_dir / 'tvshow.nfo').write_text('<tvshow><tmdbid>123</tmdbid></tvshow>', encoding='utf-8')
        self.write_strm(series_dir / 'Season 10', 'Example.S10E01.strm', 'http://host/d/s10e1.mkv')
        self.write_strm(series_dir / 'Season 10', 'Example.S10E02.strm', 'http://host/d/s10e2.mkv')
        with self.assertRaises(cleanup.StrmPending):
            cleanup.verify_strm_season(self.job, str(strm_root), lambda: True)

        # Multi-episode STRM covering E01-E02 in Season 1 passes.
        self.write_strm(series_dir / 'Season 01', 'Example.S01E01-E02.strm', 'http://host/d/e12.mkv')
        found = cleanup.verify_strm_season(self.job, str(strm_root), lambda: True)
        self.assertEqual(len(found), 1)

        # Overlap with local library/download root is rejected.
        with self.assertRaisesRegex(ValueError, '重叠'):
            cleanup.verify_strm_season(self.job, str(self.library), lambda: True,
                                       forbidden_roots=[str(self.library)])

        # Invalid strm_directory config disables plugin safely.
        plugin, _ = self.start_plugin(enabled=True)
        for bad in ('relative/path', str(self.root / 'does-not-exist')):
            plugin.init_plugin(dict(self.config, strm_directory=bad))
            self.assertFalse(plugin.get_state())


if __name__ == '__main__':
    unittest.main()
