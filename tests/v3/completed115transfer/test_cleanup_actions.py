"""Policy migration, one-season exceptions and exact-ID history cleanup."""
import hashlib
import unittest
from unittest.mock import patch

import test_cleanup
from support import Gateway
from test_workflow import buttons


class CleanupActions(unittest.TestCase):
    setUp = test_cleanup.SeasonCleanup.setUp
    start_plugin = test_cleanup.SeasonCleanup.start_plugin
    assert_local_intact = test_cleanup.SeasonCleanup.assert_local_intact

    def actions(self):
        return {b['params']['action']: b['params'] for _, b in buttons(self.p.get_page())
                if b['params'].get('job_id') == self.key}

    def press(self, name):
        payload = self.actions()[name]
        self.assertFalse(self.p.api_quick(dict(payload, confirm=False))['success'])
        self.assertTrue(self.p.api_quick(payload)['success'])
        self.assertFalse(self.p.api_quick(payload)['success'])

    def retained(self):
        self.p, self.key = self.start_plugin(False)
        self.p.run_cycle()
        self.p.init_plugin(self.config)
        self.p.run_cycle()
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)
        self.assertEqual(self.current['cleanup']['state'], 'disabled')
        self.checksums = {str(d): hashlib.sha1(d.read_bytes()).hexdigest() for _, d in self.pairs}
        self.gateway.verify_history_video = lambda v: self.checksums[v['source']]

    @property
    def current(self):
        return self.p._jobs[self.key]

    def test_override_retention_survives_reload(self):
        self.p, self.key = self.start_plugin()
        self.assertIn('上传后清理', str(self.p.get_page()))
        self.press('cleanup_off')
        self.p.init_plugin(self.config)
        self.assertIn('保留本地', str(self.p.get_page()))
        self.p.run_cycle()
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)
        self.assertEqual(self.current['cleanup']['state'], 'disabled')

    def test_explicit_enable_while_default_off(self):
        self.p, self.key = self.start_plugin(False)
        self.press('cleanup_on')
        self.p.init_plugin(dict(self.config, cleanup_after_upload=False))
        self.p.run_cycle()
        self.assertEqual(self.current['cleanup']['state'], 'completed')
        self.assertIn('已清理', str(self.p.get_page()))
        self.assertNotIn('cleanup_now', self.actions())

    def test_restore_default_uses_latest_setting(self):
        self.p, self.key = self.start_plugin()
        self.press('cleanup_off')
        self.press('cleanup_default')
        self.assertTrue(self.current['cleanup_requested'])
        self.p.init_plugin(dict(self.config, cleanup_after_upload=False))
        self.assertFalse(self.current['cleanup_requested'])
        self.p.run_cycle()
        self.assert_local_intact()

    def test_history_rechecks_after_remount_and_never_reuploads(self):
        self.retained()
        for v in self.current['manifest']:
            v['signature']['dev'] += 100
        self.press('cleanup_now')
        self.assert_local_intact()
        self.p.init_plugin(self.config)
        self.p.run_cycle()
        self.p.run_cycle()
        self.assertEqual(self.current['cleanup']['state'], 'completed')
        self.assertEqual(len(self.gateway.copied), 2)
        self.assertEqual(self.gateway.cms_jobs, [self.key])
        self.assertEqual(self.gateway.detached, [('QB', self.tid)])
        self.assertFalse(any(s.exists() or d.exists() for s, d in self.pairs))
        self.assertTrue(self.other_video.exists())
        self.assertFalse(self.actions())

    def test_history_bad_content_blocks_detach(self):
        self.retained()
        self.checksums[str(self.pairs[1][1])] = '0'*40
        self.press('cleanup_now')
        self.p.run_cycle()
        self.assertEqual(self.current['cleanup']['state'], 'paused')
        self.assertFalse(self.gateway.detached)
        self.assert_local_intact()

    def test_history_lookup_failure_pauses_until_manual_retry(self):
        self.retained()
        self.press('cleanup_now')
        with patch.object(self.gateway, 'verify_history_video', side_effect=ValueError('missing')):
            self.p.run_cycle()
        self.current['cleanup']['next_run'] = 0
        self.p.run_cycle()
        self.assertEqual(self.current['cleanup']['state'], 'paused')
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)
        self.press('retry')
        self.p.run_cycle()
        self.assertEqual(self.current['cleanup']['state'], 'completed')

    def test_history_disallows_stale_or_missing_entries(self):
        self.retained()
        old = self.actions()['cleanup_now']
        self.current['manifest'][0]['remote_file_id'] = None
        self.assertFalse(self.p.api_quick(old)['success'])
        self.assertFalse(self.actions())
        self.current['manifest'][0]['remote_file_id'] = '456'
        self.pairs[0][1].unlink()
        self.assertFalse(self.actions())
        self.assertIn('本地缺失或不可用', str(self.p.get_page()))
        self.assertFalse(self.gateway.detached)

    def test_moved_cloud_item_requires_matching_live_id_and_size(self):
        video = {'remote_file_id': '123', 'size': 10}
        info = {'file_id': '123', 'file_category': '1', 'size_byte': 10, 'sha1': 'c'*40,
                'file_name': 'renamed.mkv', 'paths': [{'file_id': '0'}, {'file_name': 'Sorted'}]}
        live = {'fileid': '123', 'type': 'file', 'path': '/Sorted/renamed.mkv', 'size': 10}
        with patch.object(Gateway, '_history_info', return_value=info), patch.object(
                Gateway, 'remote_item', return_value=live) as query:
            self.assertEqual(Gateway.verify_history_video(video), 'c'*40)
            query.assert_called_once_with('/Sorted/renamed.mkv')
            for bad in (None, dict(live, fileid='999'), dict(live, size=11), dict(live, type='dir')):
                query.return_value = bad
                with self.assertRaises(ValueError):
                    Gateway.verify_history_video(video)
            query.return_value = live
            info['paths'][1]['file_name'] = '..'
            with self.assertRaises(ValueError):
                Gateway.verify_history_video(video)
