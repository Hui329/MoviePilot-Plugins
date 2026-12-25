"""Offline end-to-end state machine checks at the native-copy boundary."""
import copy
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from support import Event, FakeGateway, MessageType, Plugin, PluginBase, logic


def buttons(tree):
    """Collect page buttons with their click API calls, in render order."""
    found = []
    for node in tree if isinstance(tree, list) else [tree]:
        if node.get('component') == 'VBtn':
            found.append((node['text'], node['events']['click']))
        found.extend(buttons(node.get('content', [])))
    return found


class Workflow(unittest.TestCase):
    def setUp(self):
        PluginBase.database.clear()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.library = root / 'library'
        self.download = root / 'download'
        self.library.mkdir()
        self.download.mkdir()
        self.paths, rows = [], []
        for episode in (1, 2, 3):
            source = self.download / f'Example.S01E{episode:02}.mkv'
            link = self.library / source.name
            source.write_bytes(b'video content ' * (episode + 1))
            os.link(source, link)
            os.utime(source, (time.time() - 3600, time.time() - 3600))
            self.paths.append((source, link))
            rows.append({'id': episode, 'media_source': 'themoviedb', 'media_id': '123',
                         'status': True, 'type': '电视剧', 'title': 'Example', 'seasons': 'S01',
                         'episodes': f'E{episode:02}', 'src': str(source), 'src_storage': 'local',
                         'dest': str(link), 'dest_storage': 'local'})
        self.local = {'name': '本地剧集库', 'library_path': str(self.library), 'library_storage': 'local'}
        self.target = {'name': '转存115', 'library_path': '/cloud', 'library_storage': 'u115',
                       'transfer_type': 'move', 'overwrite_mode': 'always', 'renaming': True}
        self.gateway = FakeGateway([self.local, self.target], rows,
            [{'season_number': 1, 'episode_count': 3}],
            [{'season_number': 1, 'episode_number': e, 'air_date': '2000-01-01'} for e in (1, 2, 3)])
        self.config = {'enabled': True, 'source_directories': [logic.directory_key(self.local)],
                       'target_directory': logic.directory_key(self.target), 'notify': False}
        self.plugin = Plugin()
        self.plugin._gateway = self.gateway
        self.plugin.init_plugin(self.config)
        self.assertTrue(self.plugin.get_state(), self.plugin._error)

    def discover(self):
        self.plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧', 'name': 'Example'}}))
        self.plugin.api_scan()
        self.plugin.run_cycle()
        self.assertEqual(len(self.plugin._jobs), 1)
        return next(iter(self.plugin._jobs))

    def manual(self, total=0):
        key = self.discover()
        self.assertTrue(self.plugin.api_confirm({'job_id': key, 'confirm': True, 'total_episodes': total})['success'])
        self.plugin.run_cycle()
        return self.plugin._jobs[key]

    def test_manual_native_copy_verifies_and_keeps_both_hardlinks(self):
        job = self.manual()
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(len(self.gateway.copied), 3)
        self.assertTrue(all(item['verified'] for item in job['manifest']))
        for source, link in self.paths:
            self.assertTrue(source.exists() and link.exists())
            self.assertTrue(os.path.samefile(source, link))

    def test_legacy_dry_run_config_migrates_to_automatic_upload(self):
        self.plugin.init_plugin(dict(self.config, dry_run=True))
        self.assertNotIn('dry_run', self.plugin._config)
        self.assertNotIn('dry_run', self.plugin.saved_config)
        key = self.discover()
        job = self.plugin._jobs[key]
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertFalse(self.gateway.copied)
        job['observation']['first_seen'] -= 24 * 3600
        job['next_run'] = 0
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')
        self.assertFalse(job['manual'])
        self.assertEqual(len(self.gateway.copied), 3)
        self.assertEqual(self.gateway.history_queries, ['123', '123'])

    def test_legacy_removed_flag_value_is_ignored(self):
        self.plugin.init_plugin(dict(self.config, dry_run='false'))
        self.assertTrue(self.plugin.get_state(), self.plugin._error)
        self.assertNotIn('dry_run', self.plugin.saved_config)

    def test_simulated_subscription_recovers_and_rechecks_before_upload(self):
        key = self.discover()
        legacy_job = copy.deepcopy(self.plugin._jobs[key])
        legacy_job.update(state='simulated', current_source='stale-source',
                          manifest=[{'source': 'stale-source', 'verified': True}])
        legacy_job['observation']['first_seen'] -= 24 * 3600
        self.plugin.save_data('state', {'schema_version': 1, 'jobs': {key: legacy_job}})
        self.plugin.stop_service()
        restored = Plugin()
        restored._gateway = self.gateway
        restored.init_plugin(dict(self.config, dry_run=True))
        self.assertEqual(restored._jobs[key]['state'], 'pending')
        self.assertEqual(restored._jobs[key]['current_source'], '')
        self.assertNotIn('dry_run', restored.saved_config)
        self.gateway.seasons[0]['episode_count'] = 99
        restored.run_cycle()
        self.assertEqual(restored._jobs[key]['state'], 'waiting_metadata')
        self.assertFalse(self.gateway.previewed or self.gateway.copied)
        self.gateway.seasons[0]['episode_count'] = 3
        restored._jobs[key]['next_run'] = 0
        restored.run_cycle()
        recovered = restored._jobs[key]
        self.assertEqual(recovered['state'], 'completed')
        self.assertFalse(recovered['manual'])
        self.assertEqual(len(self.gateway.previewed), 3)
        self.assertEqual(len(self.gateway.copied), 3)
        self.assertTrue(all(item['verified'] for item in recovered['manifest']))

    def test_99_metadata_waits_but_manual_override_works(self):
        self.gateway.seasons[0]['episode_count'] = 99
        key = self.discover()
        self.assertEqual(self.plugin._jobs[key]['state'], 'waiting_metadata')
        self.plugin.api_confirm({'job_id': key, 'confirm': True, 'total_episodes': 3})
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._jobs[key]['state'], 'completed')

    def test_default_automatic_flow_requires_stability_then_uploads(self):
        self.assertNotIn('dry_run', self.config)
        self.assertNotIn('dry_run', self.plugin._config)
        key = self.discover()
        job = self.plugin._jobs[key]
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertFalse(self.gateway.copied)
        job['observation']['first_seen'] -= 24 * 3600
        job['next_run'] = 0
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')
        self.assertFalse(job['manual'])
        self.assertEqual(len(self.gateway.copied), 3)
        self.assertTrue(all(item['verified'] for item in job['manifest']))

    def test_progress_is_persisted_before_each_copy(self):
        progress = []
        def capture(item):
            current = next(iter(self.plugin.get_data('state')['jobs'].values()))
            progress.append((current['state'], current['current_source'],
                             current['current_index'], current['current_total']))
        self.gateway.on_copy = capture
        job = self.manual()
        self.assertEqual(progress, [('transferring', str(link), index, 3)
                                   for index, (_, link) in enumerate(self.paths, 1)])
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(job['current_source'], '')

    def test_existing_size_matches_skip_but_are_rechecked(self):
        for _, link in self.paths:
            target = '/cloud/Example/Season 01/' + link.name
            self.gateway.remote[target] = {'type': 'file', 'path': target, 'size': link.stat().st_size}
        job = self.manual()
        self.assertEqual(job['state'], 'completed')
        self.assertFalse(self.gateway.copied)
        self.assertEqual(self.gateway.queries, 6)

    def test_size_conflict_is_never_overwritten(self):
        _, link = self.paths[0]
        target = '/cloud/Example/Season 01/' + link.name
        self.gateway.remote[target] = {'type': 'file', 'path': target, 'size': 1}
        job = self.manual()
        self.assertEqual(job['state'], 'failed')
        self.assertFalse(self.gateway.copied)
        self.assertEqual(self.gateway.remote[target]['size'], 1)

    def test_unknown_remote_state_is_not_absence(self):
        self.gateway.query_error = True
        job = self.manual()
        self.assertEqual(job['state'], 'failed')
        self.assertFalse(self.gateway.copied)

    def test_partial_interruption_retry_does_not_reupload_verified_file(self):
        self.gateway.failure_at = 2
        job = self.manual()
        self.assertEqual(job['state'], 'failed')
        first = self.gateway.copied[0]
        self.gateway.failure_at = None
        self.plugin.api_retry({'job_id': job['id']})
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(self.gateway.copied.count(first), 1)

    def test_reboot_recovers_and_revalidates_cloud(self):
        self.gateway.failure_at = 2
        job = self.manual()
        self.plugin._jobs[job['id']]['state'] = 'transferring'
        self.plugin._persist()
        self.plugin.stop_service()
        self.gateway.failure_at = None
        restored = Plugin()
        restored._gateway = self.gateway
        restored.init_plugin(self.config)
        restored.run_cycle()
        self.assertEqual(restored._jobs[job['id']]['state'], 'completed')
        self.assertEqual(len(self.gateway.remote), 3)

    def test_wrong_native_season_and_colliding_targets_abort_before_copy(self):
        self.gateway.misidentify = True
        job = self.manual()
        self.assertEqual(job['state'], 'failed')
        self.assertFalse(self.gateway.copied)
        self.gateway.misidentify = False
        self.gateway.collision = True
        self.plugin.api_retry({'job_id': job['id']})
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'failed')
        self.assertFalse(self.gateway.copied)

    def test_source_changes_during_upload_never_complete(self):
        def mutate(item):
            Path(item['source']).write_bytes(b'changed')
        self.gateway.on_copy = mutate
        job = self.manual()
        self.assertEqual(job['state'], 'failed')
        self.assertIn('源文件发生变化', job['message'])

    def test_stop_during_upload_does_not_advance_or_write_stale_state(self):
        self.gateway.on_copy = lambda item: self.plugin.stop_service()
        job = self.manual()
        self.assertEqual(len(self.gateway.copied), 1)
        self.assertNotEqual(job['state'], 'completed')

    def test_duplicate_subscription_events_create_one_task(self):
        event = Event({'subscribe_id': 17, 'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧', 'name': 'Example'}})
        self.plugin.on_subscribe_complete(event)
        self.plugin.on_subscribe_complete(event)
        self.assertEqual(len(self.plugin._events), 1)
        self.plugin.run_cycle()
        self.assertEqual(len(self.plugin._jobs), 1)
        self.assertFalse(self.gateway.copied)

    def test_scan_only_checks_completed_subscription_events(self):
        self.plugin.init_plugin(dict(self.config, watch_subscriptions=False))
        self.plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧'}}))
        self.plugin.api_scan()
        self.plugin.run_cycle()
        self.assertFalse(self.plugin._events or self.plugin._jobs)
        self.assertFalse(self.gateway.history_queries)
        self.assertNotIn('scan_history', self.plugin.get_form()[1])

    def test_legacy_history_scan_setting_cannot_expand_query_scope(self):
        self.plugin.init_plugin(dict(self.config, scan_history=True))
        self.plugin.api_scan()
        self.plugin.run_cycle()
        self.assertFalse(self.gateway.history_queries)
        self.plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧'}}))
        self.plugin.run_cycle()
        self.assertEqual(self.gateway.history_queries, ['123'])

    def test_non_subscribed_history_jobs_are_paused_until_matching_event(self):
        key = logic.job_key('123', 1, logic.directory_key(self.local))
        legacy_job = {'id': key, 'media_id': '123', 'season': 1,
            'source_key': logic.directory_key(self.local), 'title': 'Example', 'origin': 'history',
            'state': 'pending', 'attempts': 0, 'next_run': 0}
        self.plugin.save_data('state', {'schema_version': 1, 'jobs': {key: legacy_job}})
        self.plugin.stop_service()
        restored = Plugin()
        restored._gateway = self.gateway
        restored.init_plugin(self.config)
        restored.run_cycle()
        self.assertEqual(restored._jobs[key]['state'], 'paused')
        self.assertFalse(self.gateway.history_queries)
        self.assertFalse(restored._confirm(key, 3)['success'])
        self.assertEqual(restored._reset_failed(), 0)
        restored.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧', 'name': 'Example'}}))
        restored.run_cycle()
        self.assertEqual(restored._jobs[key]['origin'], 'subscribe')
        self.assertEqual(self.gateway.history_queries, ['123'])

    def test_legacy_simulated_history_job_is_not_readmitted_by_migration(self):
        key = logic.job_key('123', 1, logic.directory_key(self.local))
        legacy_job = {'id': key, 'media_id': '123', 'season': 1,
            'source_key': logic.directory_key(self.local), 'title': 'Example', 'origin': 'history',
            'state': 'simulated', 'attempts': 0, 'next_run': 0}
        self.plugin.save_data('state', {'schema_version': 1, 'jobs': {key: legacy_job}})
        self.plugin.stop_service()
        restored = Plugin()
        restored._gateway = self.gateway
        restored.init_plugin(dict(self.config, dry_run=True))
        restored.run_cycle()
        self.assertEqual(restored._jobs[key]['state'], 'paused')
        self.assertEqual(restored._jobs[key]['origin'], 'history')
        self.assertFalse(self.gateway.history_queries or self.gateway.previewed or self.gateway.copied)
        self.assertFalse(restored.api_confirm({'job_id': key, 'confirm': True})['success'])
        self.assertEqual(restored.api_retry({'job_id': key})['data']['reset'], 0)

    def test_non_tmdb_and_special_subscription_events_are_ignored(self):
        for source, season in [('bangumi', 1), ('themoviedb', 0)]:
            self.plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': source,
                'media_id': '123', 'season': season, 'type': '电视剧'}}))
        self.assertFalse(self.plugin._events)

    def test_retry_limit_and_explicit_reset(self):
        self.plugin.init_plugin(dict(self.config, max_retries=0))
        self.gateway.query_error = True
        job = self.manual()
        self.assertEqual(job['state'], 'paused')
        self.gateway.query_error = False
        self.plugin.api_retry({'job_id': job['id']})
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')

    def test_concurrent_tick_is_excluded(self):
        self.plugin._run_lock.acquire()
        try:
            self.plugin.api_scan()
            thread = threading.Thread(target=self.plugin.run_cycle)
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertFalse(self.plugin._jobs)
        finally:
            self.plugin._run_lock.release()

    def test_manual_needs_explicit_confirmation_and_valid_count(self):
        key = self.discover()
        self.assertFalse(self.plugin.api_confirm({'job_id': key})['success'])
        for count in (True, -1, 1001, 2.5, '3x'):
            self.assertFalse(self.plugin.api_confirm({'job_id': key, 'confirm': True, 'total_episodes': count})['success'])

    def test_removed_target_disables_and_retains_data(self):
        key = self.discover()
        self.gateway.dirs = [self.local]
        self.plugin.init_plugin(self.config)
        self.assertFalse(self.plugin.get_state())
        self.assertIn(key, self.plugin._jobs)

    def test_form_actions_reset_after_save(self):
        self.plugin.init_plugin(dict(self.config, onlyonce=True))
        self.assertFalse(self.plugin.saved_config['onlyonce'])
        self.assertTrue(self.plugin._scan_requested)

    def test_scan_request_arriving_during_discovery_is_not_lost(self):
        original = self.gateway.histories
        arrived = False
        def histories(media_id=None):
            nonlocal arrived
            result = original(media_id)
            if media_id == '123' and not arrived:
                arrived = True
                self.plugin.api_scan()
            return result
        self.gateway.histories = histories
        self.plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧'}}))
        self.plugin.api_scan()
        self.plugin.run_cycle()
        self.assertTrue(self.plugin._scan_requested)
        self.assertEqual(self.gateway.history_queries, ['123'])

    def test_future_state_version_is_preserved_without_execution(self):
        saved = {'schema_version': 999, 'jobs': {'future': {'custom': 'data'}}}
        self.plugin.save_data('state', saved)
        self.plugin.init_plugin(dict(self.config, dry_run=True))
        self.assertFalse(self.plugin.get_state())
        self.assertEqual(self.plugin.get_data('state'), saved)
        self.plugin.run_cycle()
        self.assertFalse(self.gateway.history_queries or self.gateway.previewed or self.gateway.copied)

    def test_disabled_plugin_keeps_pending_job_without_uploading(self):
        key = self.discover()
        self.plugin._jobs[key]['observation']['first_seen'] -= 24 * 3600
        self.plugin._jobs[key]['next_run'] = 0
        self.plugin._persist()
        before = self.plugin.get_data('state')
        self.plugin.init_plugin(dict(self.config, enabled=False, dry_run=True))
        self.plugin.run_cycle()
        self.assertFalse(self.plugin.get_state())
        self.assertFalse(self.gateway.previewed or self.gateway.copied)
        self.assertEqual(self.plugin.get_data('state'), before)
        self.assertFalse(self.plugin.api_scan()['success'])
        self.assertFalse(self.plugin.api_confirm({'job_id': key, 'confirm': True})['success'])
        self.assertFalse(self.plugin.api_retry({'job_id': key})['success'])

    def test_subscription_without_local_history_remains_visible(self):
        self.gateway.rows = []
        self.plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧', 'name': 'Example'}}))
        self.plugin.run_cycle()
        records = self.plugin.api_records()['data']
        self.assertEqual(len(records['subscriptions']), 1)
        self.assertEqual(len(records['jobs']), 1)
        self.assertEqual(records['jobs'][0]['state'], 'waiting_complete')
        self.assertTrue(self.plugin.get_page())
        self.assertFalse(self.gateway.copied)

    def test_corrupt_boolean_does_not_enable_upload(self):
        for key in ('enabled', 'watch_subscriptions', 'notify'):
            with self.subTest(key=key):
                self.plugin.init_plugin(dict(self.config, **{key: 'false'}))
                self.assertFalse(self.plugin.get_state())
                self.plugin.run_cycle()
                self.assertFalse(self.gateway.copied)

    def test_legacy_sidecar_setting_is_removed_even_when_enabled_or_invalid(self):
        for old in (True, False, 'true'):
            with self.subTest(old=old):
                self.plugin.init_plugin(dict(self.config, include_sidecar=old))
                self.assertTrue(self.plugin.get_state())
                self.assertNotIn('include_sidecar', self.plugin._config)
                self.assertNotIn('include_sidecar', self.plugin.saved_config)

    def test_ui_and_post_only_mutations(self):
        self.discover()
        form, defaults = self.plugin.get_form()
        self.assertTrue(form)
        self.assertNotIn('dry_run', defaults)
        self.assertNotIn('dry_run', self.plugin.api_records()['data'])
        self.assertTrue(self.plugin.get_page())
        calls = buttons(self.plugin.get_page())
        self.assertTrue(calls)
        for _, click in calls:
            self.assertEqual(click['method'], 'post')
            self.assertEqual(click['api'], 'plugin/Completed115Transfer/quick')
        for api in self.plugin.get_api():
            self.assertEqual(api['auth'], 'bear')
            self.assertIn('response_model', api)
            if api['path'] != '/records':
                self.assertEqual(api['methods'], ['POST'])

    def test_api_responses_use_strict_envelope(self):
        key = self.discover()
        responses = [
            self.plugin.api_records(), self.plugin.api_scan(),
            self.plugin.api_confirm({'job_id': key}),
            self.plugin.api_confirm({'job_id': 'missing', 'confirm': True}),
            self.plugin.api_confirm({'job_id': key, 'confirm': True, 'total_episodes': 3}),
            self.plugin.api_retry({}),
        ]
        self.plugin.stop_service()
        responses += [self.plugin.api_scan(), self.plugin.api_confirm({}), self.plugin.api_retry({})]
        for response in responses:
            self.assertEqual(set(response), {'success', 'message', 'data'})
            self.assertIsInstance(response['message'], str)
            self.assertIsInstance(response['data'], dict)

    def test_failed_page_has_retry_and_direct_retry_api_remains_available(self):
        self.gateway.query_error = True
        job = self.manual()
        self.assertEqual(job['state'], 'failed')
        self.assertEqual({c['params']['action'] for _, c in buttons(self.plugin.get_page())},
                         {'refresh', 'sync', 'retry', 'stop', 'cleanup_on'})
        self.gateway.query_error = False
        endpoint = {api['path']: api['endpoint'] for api in self.plugin.get_api()}['/retry']
        response = endpoint({'job_id': job['id']})
        self.assertTrue(response['success'])
        self.assertEqual(response['data']['reset'], 1)
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')
        self.assertEqual({c['params']['action'] for _, c in buttons(self.plugin.get_page())},
                         {'refresh', 'sync', 'cleanup_now'})
        self.plugin.stop_service()
        self.assertFalse(buttons(self.plugin.get_page()))

    def test_waiting_page_has_confirm_and_direct_confirm_api_remains_available(self):
        key = self.discover()
        self.assertEqual(self.plugin._jobs[key]['state'], 'waiting_stability')
        self.assertEqual({c['params']['action'] for _, c in buttons(self.plugin.get_page())},
                         {'refresh', 'sync', 'check', 'push', 'stop', 'confirm', 'correct', 'cleanup_on'})
        endpoint = {api['path']: api['endpoint'] for api in self.plugin.get_api()}['/confirm']
        self.assertTrue(endpoint({'job_id': key, 'confirm': True, 'total_episodes': 0})['success'])
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._jobs[key]['state'], 'completed')

    def test_notifications_use_plugin_message_type(self):
        self.plugin.init_plugin(dict(self.config, notify=True))
        self.manual()
        self.assertTrue(self.plugin.messages)
        self.assertTrue(all(m['mtype'] is MessageType.Plugin for m in self.plugin.messages))
