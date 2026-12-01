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
        self.config = {'enabled': True, 'dry_run': False, 'source_directories': [logic.directory_key(self.local)],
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

    def test_dry_run_never_uploads_and_manual_does_not_override_it(self):
        self.plugin.init_plugin(dict(self.config, dry_run=True))
        job = self.manual()
        self.assertEqual(job['state'], 'simulated')
        self.assertEqual(len(job['manifest']), 3)
        self.assertFalse(self.gateway.copied)
        self.assertEqual(self.gateway.history_queries, ['123', '123'])

    def test_99_metadata_waits_but_manual_override_works(self):
        self.gateway.seasons[0]['episode_count'] = 99
        key = self.discover()
        self.assertEqual(self.plugin._jobs[key]['state'], 'waiting_metadata')
        self.plugin.api_confirm({'job_id': key, 'confirm': True, 'total_episodes': 3})
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._jobs[key]['state'], 'completed')

    def test_automatic_requires_stability_before_copy(self):
        key = self.discover()
        job = self.plugin._jobs[key]
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertFalse(self.gateway.copied)
        job['observation']['first_seen'] -= 24 * 3600
        job['next_run'] = 0
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')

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
        self.plugin.init_plugin(self.config)
        self.assertFalse(self.plugin.get_state())
        self.assertEqual(self.plugin.get_data('state'), saved)

    def test_subscription_without_local_history_remains_visible(self):
        self.gateway.rows = []
        self.plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧', 'name': 'Example'}}))
        self.plugin.run_cycle()
        self.assertEqual(len(self.plugin.api_records()['data']['pending_subscriptions']), 1)
        self.assertTrue(self.plugin.get_page())
        self.assertFalse(self.gateway.copied)

    def test_corrupt_boolean_does_not_enable_upload(self):
        self.plugin.init_plugin(dict(self.config, dry_run='false'))
        self.assertFalse(self.plugin.get_state())

    def test_ui_and_post_only_mutations(self):
        self.discover()
        form, defaults = self.plugin.get_form()
        self.assertTrue(form and defaults['dry_run'])
        self.assertTrue(self.plugin.get_page())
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

    def test_page_buttons_match_job_state_and_drive_the_api(self):
        self.gateway.query_error = True
        job = self.manual()
        self.assertEqual(job['state'], 'failed')
        found = dict(buttons(self.plugin.get_page()))
        self.assertEqual(set(found), {'立即检查', '重试全部失败任务', '重试此任务', '确认完结（按TMDB集数）'})
        for click in found.values():
            self.assertEqual(click['method'], 'post')
            self.assertTrue(click['api'].startswith('plugin/Completed115Transfer/'))
        self.assertEqual(found['重试此任务']['params'], {'job_id': job['id']})
        self.assertEqual(found['确认完结（按TMDB集数）']['params'],
                         {'job_id': job['id'], 'confirm': True, 'total_episodes': 0})
        # Simulate the host posting the button's params to the named endpoint.
        self.gateway.query_error = False
        click = found['重试此任务']
        endpoint = {api['path']: api['endpoint'] for api in self.plugin.get_api()}['/' + click['api'].rsplit('/', 1)[1]]
        self.assertTrue(endpoint(click['params'])['success'])
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')
        self.assertEqual([text for text, _ in buttons(self.plugin.get_page())], ['立即检查'])
        self.plugin.stop_service()
        self.assertFalse(buttons(self.plugin.get_page()))

    def test_page_confirm_button_admits_waiting_job(self):
        key = self.discover()
        self.assertEqual(self.plugin._jobs[key]['state'], 'waiting_stability')
        click = dict(buttons(self.plugin.get_page()))['确认完结（按TMDB集数）']
        self.assertTrue(self.plugin.api_confirm(click['params'])['success'])
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._jobs[key]['state'], 'completed')

    def test_notifications_use_plugin_message_type(self):
        self.plugin.init_plugin(dict(self.config, notify=True))
        self.manual()
        self.assertTrue(self.plugin.messages)
        self.assertTrue(all(m['mtype'] is MessageType.Plugin for m in self.plugin.messages))
