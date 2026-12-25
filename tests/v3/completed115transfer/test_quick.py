"""Exercise the exact POST bodies rendered on each subscription card."""
import copy
import time
import unittest

import test_workflow as workflow
from support import logic


class QuickActions(unittest.TestCase):
    setUp = workflow.Workflow.setUp
    discover = workflow.Workflow.discover

    def actions(self, key=None):
        params = [click['params'] for _, click in workflow.buttons(self.plugin.get_page())]
        return {p['action']: p for p in params if p.get('job_id') == key}

    def test_refresh_and_sync(self):
        key = self.discover()
        job = self.plugin._jobs[key]
        old = copy.deepcopy(job)
        self.assertTrue(self.plugin.api_quick(self.actions()['refresh'])['success'])
        self.assertEqual(job, old)
        self.assertFalse(self.plugin._scan_requested)
        self.assertTrue(self.plugin.api_quick(self.actions()['sync'])['success'])
        self.plugin.run_cycle()
        self.assertGreaterEqual(job['updated_at'], old['updated_at'])
        self.assertEqual(self.gateway.history_queries, ['123', '123'])
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertFalse(self.gateway.copied)

    def test_check_just_one_season(self):
        key = self.discover()
        season = self.plugin._jobs[key]
        other = dict(copy.deepcopy(season), season=2, id='other', next_run=time.time()+600)
        self.plugin._jobs['other'] = copy.deepcopy(other)
        self.assertTrue(self.plugin.api_quick(self.actions(key)['check'])['success'])
        self.assertEqual(season['next_run'], 0)
        self.assertEqual(self.plugin._jobs['other'], other)
        self.assertFalse(self.plugin._scan_requested)
        self.assertIn('已安排本季检查', str(self.plugin.get_page()))
        self.assertFalse(self.gateway.copied)

    def test_reject_changed_or_unconfirmed(self):
        key = self.discover()
        params = self.actions(key)['push']
        for patch in ({'confirm': False}, {'confirm': 'true'}, {'job_id': 'other'},
                      {'revision': ''}, {'action': 'invalid'}, {'action': []}):
            self.assertFalse(self.plugin.api_quick(dict(params, **patch))['success'])
        with self.plugin._run_lock:
            self.assertFalse(self.plugin.api_quick(params)['success'])
        self.plugin._config['cleanup_after_upload'] = True
        self.assertFalse(self.plugin.api_quick(params)['success'])
        self.assertFalse(self.plugin._jobs[key]['manual'])
        self.assertFalse(self.gateway.copied)

    def test_push_and_replay(self):
        self.gateway.rows.pop()
        key = self.discover()
        params = self.actions(key)['push']
        self.assertTrue(self.plugin.api_quick(params)['success'])
        self.assertFalse(self.plugin.api_quick(params)['success'])
        self.assertFalse(self.gateway.copied)
        self.plugin.run_cycle()
        self.assertEqual(len(self.gateway.copied), 2)
        self.assertEqual(set(self.actions(key)), {'cleanup_now'})

    def test_correction_requires_contiguous_unique_episodes(self):
        self.assertEqual(logic.continuous_total({'files': [{'episodes':[1, 2]}, {'episodes':[2]}]}), 2)
        self.gateway.rows.pop(1)
        key = self.discover()
        self.assertNotIn('correct', self.actions(key))
        self.assertTrue(self.plugin.api_quick(self.actions(key)['confirm'])['success'])
        self.plugin.run_cycle()
        self.assertFalse(self.gateway.copied)
        self.assertTrue(self.plugin.api_quick(self.actions(key)['automatic'])['success'])
        self.assertFalse(self.plugin._jobs[key]['manual'])

    def test_correct_confirm_only_rendered_total(self):
        self.gateway.rows.pop()
        key = self.discover()
        params = self.actions(key)['correct']
        self.assertEqual(params['total'], 2)
        self.assertFalse(self.plugin.api_quick(dict(params, total=3))['success'])
        self.assertTrue(self.plugin.api_quick(params)['success'])
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._jobs[key]['state'], 'completed')
        self.assertEqual(len(self.gateway.copied), 2)

    def test_stop_all_sources_one_season(self):
        key = self.discover()
        job = self.plugin._jobs[key]
        sibling = dict(job, id='sibling', source_key='another')
        self.plugin._jobs['sibling'] = sibling
        self.plugin._jobs['other'] = dict(job, id='other', season=2)
        params = self.actions(key)['stop']
        sibling['state'] = 'transferring'
        self.assertFalse(self.plugin.api_quick(params)['success'])
        sibling['state'] = 'waiting_complete'
        self.assertTrue(self.plugin.api_quick(params)['success'])
        self.assertTrue(sibling['tracking_stopped'])
        self.assertFalse(self.plugin._jobs['other'].get('tracking_stopped'))
        self.assertFalse(self.actions(key))
        self.assertFalse(self.plugin.api_quick(params)['success'])
        self.assertTrue(all(p.exists() for paths in self.paths for p in paths))

    def test_retry_scoped(self):
        key = self.discover()
        job = self.plugin._jobs[key]
        job.update(state='failed', attempts=2)
        self.plugin._jobs['other'] = dict(job, id='other', season=2)
        self.assertTrue(self.plugin.api_quick(self.actions(key)['retry'])['success'])
        self.assertEqual(job['attempts'], 0)
        self.assertEqual(self.plugin._jobs['other']['attempts'], 2)

    def test_archive_busy_and_disabled(self):
        key = self.discover()
        job = self.plugin._jobs[key]
        job.update(state='archived', files=[])
        self.assertEqual(set(self.actions(key)), {'check'})
        self.assertTrue(self.plugin.api_quick(self.actions(key)['check'])['success'])
        self.assertEqual(job['state'], 'pending')
        self.assertEqual(set(self.actions(key)), {'check', 'stop', 'cleanup_on'})
        job.update(state='checking')
        self.assertFalse(self.actions(key))
        self.plugin._config['watch_subscriptions'] = False
        self.assertEqual(set(self.actions()), {'refresh'})
        self.assertFalse(self.plugin.api_quick({'action': 'sync'})['success'])
        self.plugin.stop_service()
        self.assertFalse(self.plugin.api_quick({'action': 'refresh'})['success'])
