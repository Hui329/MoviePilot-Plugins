"""Current-list synchronization, completion recovery and cancellation boundaries."""
import copy
import types
import unittest
from unittest.mock import Mock, patch

import test_workflow as workflow
from support import Event, Gateway, Plugin, logic, plugin_module


class SubscriptionSync(unittest.TestCase):
    setUp = workflow.Workflow.setUp

    @staticmethod
    def subscription(sid=17, media_id='123', season=1, **changes):
        return dict({'id': sid, 'media_source': 'themoviedb', 'media_id': media_id,
                     'season': season, 'type': '电视剧', 'name': 'Example', 'date': '2026-12-04'}, **changes)

    def enroll(self):
        self.gateway.current_subscriptions = [self.subscription()]
        self.plugin.run_cycle()
        return next(iter(self.plugin._jobs.values()))

    def ready(self, job):
        job['observation']['first_seen'] -= 24 * 3600
        job['next_run'] = 0

    def delete(self, sid=17):
        self.gateway.current_subscriptions = [x for x in self.gateway.current_subscriptions if x['id'] != sid]
        self.plugin.on_subscribe_deleted(Event({'subscribe_id': sid, 'subscribe_info': self.subscription(sid)}))

    def test_existing_subscription_is_checked_before_completion_event(self):
        job = self.enroll()
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertEqual(self.gateway.history_queries, ['123'])
        self.assertEqual(self.plugin._subscriptions['17']['status'], 'active')
        self.assertFalse(self.gateway.copied)
        self.ready(job)
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(len(self.gateway.copied), 3)

    def test_subscription_without_history_is_visible_and_can_correct_count(self):
        self.gateway.rows = []
        job = self.enroll()
        self.assertEqual(job['state'], 'waiting_complete')
        self.assertTrue(self.plugin.api_confirm({'job_id': job['id'], 'confirm': True, 'total_episodes': 12})['success'])
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_complete')
        self.assertFalse(self.gateway.copied)

    def test_new_subscription_and_season_are_added_by_next_sync(self):
        self.enroll()
        self.gateway.current_subscriptions.append(self.subscription(18, season=2))
        self.plugin.on_subscribe_changed(Event({'subscribe_id': 18, 'mediainfo': {}}))
        self.plugin.run_cycle()
        self.assertEqual({j['season'] for j in self.plugin._jobs.values()}, {1, 2})
        self.assertNotIn(None, self.gateway.history_queries)

    def test_explicit_delete_stops_queries_confirmation_and_retry(self):
        job = self.enroll()
        self.delete()
        self.assertEqual(job['state'], 'cancelled')
        before = list(self.gateway.history_queries)
        for _ in range(2):
            self.plugin.run_cycle()
        self.assertEqual(self.gateway.history_queries, before)
        self.assertFalse(self.plugin.api_confirm({'job_id': job['id'], 'confirm': True})['success'])
        self.assertEqual(self.plugin.api_retry({'job_id': job['id']})['data']['reset'], 0)
        self.assertFalse(self.gateway.copied or self.gateway.detached or self.gateway.cms_jobs)

    def test_disappeared_subscription_is_stopped_without_delete_event(self):
        job = self.enroll()
        self.gateway.current_subscriptions = []
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'cancelled')
        self.assertEqual(self.plugin._subscriptions['17']['status'], 'missing')
        with patch.object(self.gateway, 'completed_subscription', side_effect=AssertionError('must stop polling')):
            self.plugin.run_cycle()
        self.assertFalse(self.gateway.copied)

    def test_normal_completion_continues_after_removal_from_current_list(self):
        job = self.enroll()
        self.gateway.current_subscriptions = []
        self.plugin.on_subscribe_complete(Event({'subscribe_id': 17, 'subscribe_info': self.subscription()}))
        self.ready(job)
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._subscriptions['17']['status'], 'completed')
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(len(self.gateway.copied), 3)

    def test_restart_recovers_only_previously_tracked_completion_id(self):
        job = self.enroll()
        self.gateway.current_subscriptions = []
        self.gateway.completed_subscription_history[17] = self.subscription()
        self.ready(job)
        self.plugin._persist()
        self.plugin.stop_service()
        restored = Plugin()
        restored._gateway = self.gateway
        restored.init_plugin(self.config)
        with patch.object(self.gateway, 'completed_subscription', wraps=self.gateway.completed_subscription) as lookup:
            restored.run_cycle()
        lookup.assert_called_once_with(17)
        self.assertEqual(restored._jobs[job['id']]['state'], 'completed')
        self.assertEqual(restored._subscriptions['17']['status'], 'completed')

    def test_wrong_completion_identity_cannot_keep_deleted_season_alive(self):
        job = self.enroll()
        self.gateway.current_subscriptions = []
        self.gateway.completed_subscription_history[17] = self.subscription(season=2)
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'cancelled')
        self.assertFalse(self.gateway.copied)

    def test_failed_snapshot_never_cancels_or_uploads_existing_jobs(self):
        job = self.enroll()
        self.ready(job)
        with patch.object(self.gateway, 'subscriptions', side_effect=RuntimeError('subscription read failed')):
            self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertEqual(self.plugin._subscriptions['17']['status'], 'active')
        self.assertIn('subscription read failed', self.plugin._error)
        self.assertFalse(self.gateway.copied)

    def test_failed_completion_query_is_unknown_and_does_not_cancel(self):
        job = self.enroll()
        self.gateway.current_subscriptions = []
        with patch.object(self.gateway, 'completed_subscription', side_effect=RuntimeError('history unavailable')):
            self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertFalse(self.gateway.copied)

    def test_deleting_one_of_two_matching_subscriptions_keeps_the_other(self):
        job = self.enroll()
        self.gateway.current_subscriptions.append(self.subscription(18))
        self.plugin.run_cycle()
        self.delete()
        self.assertFalse(job.get('tracking_stopped'))
        self.ready(job)
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')

    def test_delete_during_upload_stops_remaining_files_and_cms(self):
        job = self.enroll()
        self.ready(job)
        self.gateway.on_copy = lambda item: self.delete()
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'cancelled')
        self.assertEqual(len(self.gateway.copied), 1)
        self.assertFalse(self.gateway.cms_jobs or self.gateway.detached)
        self.assertTrue(all(a.exists() and b.exists() for a, b in self.paths))

    def test_delete_during_preview_aborts_before_any_upload(self):
        job = self.enroll()
        self.ready(job)
        original = self.gateway.preview
        def preview(*args):
            result = original(*args)
            self.delete()
            return result
        self.gateway.preview = preview
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'cancelled')
        self.assertFalse(self.gateway.copied)

    def test_newer_delete_event_wins_over_stale_snapshot(self):
        job = self.enroll()
        snapshot = copy.deepcopy(self.gateway.current_subscriptions)
        def stale():
            self.delete()
            return snapshot
        with patch.object(self.gateway, 'subscriptions', side_effect=stale):
            self.plugin.run_cycle()
        self.assertEqual(job['state'], 'cancelled')
        self.assertEqual(self.plugin._subscriptions['17']['status'], 'deleted')
        self.assertFalse(self.gateway.copied)

    def test_delayed_completion_replay_does_not_undo_explicit_delete(self):
        job = self.enroll()
        self.delete()
        self.plugin.on_subscribe_complete(Event({'subscribe_id': 17, 'subscribe_info': self.subscription()}))
        self.gateway.current_subscriptions = [self.subscription()]
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'cancelled')
        self.assertEqual(self.plugin._subscriptions['17']['status'], 'deleted')

    def test_resubscribe_with_new_id_rechecks_without_reuploading_existing_video(self):
        job = self.enroll()
        self.ready(job)
        self.gateway.on_copy = lambda item: self.delete()
        self.plugin.run_cycle()
        first = self.gateway.copied[0]
        self.gateway.on_copy = None
        self.gateway.current_subscriptions = [self.subscription(18)]
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertFalse(job['manual'])
        self.ready(job)
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(self.gateway.copied.count(first), 1)

    def test_modified_identity_stops_old_season_and_tracks_new_season(self):
        job = self.enroll()
        new = self.subscription(season=2)
        self.gateway.current_subscriptions = [new]
        self.plugin.on_subscribe_changed(Event({'subscribe_id': 17, 'subscribe_info': new}))
        self.assertEqual(job['state'], 'cancelled')
        self.plugin.run_cycle()
        self.assertEqual({j['season'] for j in self.plugin._jobs.values()}, {1, 2})
        self.assertFalse(self.gateway.copied)

    def test_cleanup_choice_is_frozen_when_subscription_first_enrolled(self):
        job = self.enroll()
        self.plugin.init_plugin(dict(self.config, cleanup_after_upload=True))
        self.plugin.run_cycle()
        self.assertFalse(self.plugin._jobs[job['id']]['cleanup_requested'])
        self.assertFalse(self.plugin._subscriptions['17']['cleanup_requested'])

    def test_movies_non_tmdb_and_specials_are_not_admitted(self):
        self.gateway.current_subscriptions = [self.subscription(type='电影'),
            self.subscription(18, media_source='bangumi'), self.subscription(19, season=0)]
        self.plugin.run_cycle()
        self.assertFalse(self.plugin._jobs or self.gateway.history_queries)

    def test_local_sorting_wakes_current_subscription_but_cloud_upload_does_not(self):
        job = self.enroll()
        event = {'fileitem': {'storage': 'local'}, 'transferinfo': {'success': True,
            'target_item': {'storage': 'local'}}, 'mediainfo': {'media_id': '123'}, 'meta': {'begin_season': 1}}
        self.assertGreater(job['next_run'], 0)
        self.plugin.on_transfer_complete(Event(event))
        self.assertEqual(job['next_run'], 0)
        job['next_run'] = 123456789
        event['transferinfo']['target_item']['storage'] = 'u115'
        self.plugin.on_transfer_complete(Event(event))
        self.assertEqual(job['next_run'], 123456789)

    def test_changing_subscription_to_unsupported_identity_stops_old_task_immediately(self):
        job = self.enroll()
        self.plugin.on_subscribe_changed(Event({'subscribe_id': 17,
            'subscribe_info': self.subscription(media_source='bangumi')}))
        self.assertEqual(job['state'], 'cancelled')

    def test_stale_delete_of_old_identity_does_not_remove_modified_subscription(self):
        self.enroll()
        updated = self.subscription(season=2)
        self.gateway.current_subscriptions = [updated]
        self.plugin.on_subscribe_changed(Event({'subscribe_id': 17, 'subscribe_info': updated}))
        self.plugin.on_subscribe_deleted(Event({'subscribe_id': 17, 'subscribe_info': self.subscription()}))
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._subscriptions['17']['status'], 'active')
        current = next(j for j in self.plugin._jobs.values() if j['season'] == 2)
        self.assertFalse(current.get('tracking_stopped'))

    def test_completed_upload_record_survives_deletion_without_later_cms_or_deletes(self):
        job = self.enroll()
        self.ready(job)
        self.plugin.run_cycle()
        copied = list(self.gateway.copied)
        self.delete()
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'completed')
        self.assertTrue(job['tracking_stopped'])
        self.assertEqual(self.gateway.copied, copied)
        self.assertEqual(len(self.gateway.cms_jobs), 1)
        self.assertFalse(self.gateway.detached)

    def test_old_completion_jobs_migrate_without_reupload_or_retroactive_cleanup(self):
        self.enroll()
        state = self.plugin.get_data('state')
        state.pop('subscriptions')
        key, job = next(iter(state['jobs'].items()))
        job.update(state='completed', cms_notify={'state': 'sent'}, cleanup_requested=False)
        self.plugin.save_data('state', state)
        self.gateway.current_subscriptions = []
        self.plugin.init_plugin(dict(self.config, cleanup_after_upload=True))
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._jobs[key]['state'], 'completed')
        self.assertFalse(self.plugin._jobs[key]['cleanup_requested'])
        self.assertFalse(self.gateway.history_queries[1:] or self.gateway.copied or self.gateway.detached)


    @staticmethod
    def local_event(meta):
        return Event({'fileitem': {'storage': 'local'}, 'transferinfo': {
            'success': True, 'target_item': {'storage': 'local'}}, 'mediainfo': {'media_id': '123'}, 'meta': meta})

    def test_exact_season_event_leaves_first_season_untouched(self):
        first = self.enroll()
        self.gateway.current_subscriptions.append(self.subscription(18, season=2))
        self.plugin.run_cycle()
        second = next(j for j in self.plugin._jobs.values() if j['season'] == 2)
        before = copy.deepcopy(first)
        self.plugin.on_transfer_complete(self.local_event(types.SimpleNamespace(begin_season=2, end_season=None)))
        self.assertEqual(second['next_run'], 0)
        self.plugin.run_cycle()
        self.assertEqual(first, before)

    def test_unrelated_ambiguous_and_default_s01_do_not_trigger_scan(self):
        job = self.enroll()
        for meta in ({}, {'begin_season': 0}, {'begin_season': 1, 'end_season': 2}, {'season': 'S02'},
                     {'end_season': 1}, types.SimpleNamespace(begin_season=None, season='S01')):
            with self.subTest(meta=meta), patch.object(self.plugin, '_schedule') as schedule:
                self.plugin.on_transfer_complete(self.local_event(meta))
                schedule.assert_not_called()
                self.assertGreater(job['next_run'], 0)

    def empty_completed(self):
        self.gateway.rows = []
        job = self.enroll()
        self.assertFalse(job.get('empty_since'))
        self.gateway.current_subscriptions = []
        self.plugin.on_subscribe_complete(Event({'subscribe_id': 17, 'subscribe_info': self.subscription()}))
        job['next_run'] = 0
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_complete')
        return job

    def archive_empty(self):
        job = self.empty_completed()
        job.update(next_run=0, empty_since=job['empty_since'] - 86401)
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'archived')
        self.assertFalse(self.gateway.queries or self.gateway.copied or self.gateway.detached or self.gateway.cms_jobs)
        self.assertTrue(all(link.exists() and src.exists() for src, link in self.paths))
        return job

    def test_empty_archive_skips_polling_after_restart_and_resumes_on_late_transfer(self):
        rows = self.gateway.rows
        key = self.archive_empty()['id']
        self.plugin.init_plugin(self.config)
        job = self.plugin._jobs[key]
        self.gateway.history_queries.clear()
        self.plugin.run_cycle()
        self.assertFalse(self.gateway.history_queries)
        self.plugin.on_transfer_complete(self.local_event({'begin_season': 2}))
        self.assertEqual(job['state'], 'archived')
        self.gateway.rows = rows
        self.plugin.on_transfer_complete(self.local_event({'begin_season': 1}))
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertFalse(self.gateway.copied)

    def test_scan_reopens_empty_archive_but_replay_does_not(self):
        job = self.archive_empty()
        self.plugin.on_subscribe_complete(Event({'subscribe_id': 17, 'subscribe_info': self.subscription()}))
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'archived')
        self.plugin.api_scan()
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_complete')

    def test_no_archive_before_grace_or_for_active_or_partially_local(self):
        rows = self.gateway.rows
        job = self.empty_completed()
        job.update(next_run=0, empty_since=job['empty_since'] - 86300)
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_complete')
        job.update(next_run=0, empty_since=job['empty_since'] - 200)
        self.gateway.rows = rows[:1]
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_complete')
        self.assertFalse(job.get('empty_since'))
        self.assertEqual(job['required_episodes'], [1, 2, 3])

    def test_missing_library_empty_mount_and_invalid_file_do_not_prove_absence(self):
        row = self.gateway.rows[0]
        self.assertFalse(logic.library_empty_for_season([], 1, str(self.library / 'missing')))
        for src, link in self.paths:
            link.unlink()
        self.assertFalse(logic.library_empty_for_season([row], 1, str(self.library)))
        (self.library / 'unrelated').touch()
        self.assertTrue(logic.library_empty_for_season([row], 1, str(self.library)))
        self.paths[0][1].touch()
        self.assertFalse(logic.library_empty_for_season([row], 1, str(self.library)))

    def test_archive_switch_and_new_subscription_restore_checking(self):
        job = self.archive_empty()
        self.gateway.current_subscriptions = [self.subscription(18)]
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_complete')
        self.assertFalse(job.get('empty_since'))
        self.gateway.current_subscriptions = []
        self.plugin.init_plugin(dict(self.config, auto_archive_empty=False))
        self.plugin._jobs[job['id']]['next_run'] = 0
        self.plugin.run_cycle()
        self.assertFalse(self.plugin._jobs[job['id']].get('empty_since'))

    def test_explicit_stop_persists_and_resubscription_preserves_history(self):
        job = self.enroll()
        self.assertTrue(self.plugin.api_stop({'job_id': job['id'], 'confirm': True})['success'])
        self.plugin.on_transfer_complete(self.local_event({'begin_season': 1}))
        self.plugin.api_scan()
        self.plugin.run_cycle()
        self.assertTrue(job['tracking_stopped'])
        self.gateway.current_subscriptions = [self.subscription(18)]
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_stability')
        self.plugin.init_plugin(self.config)
        self.assertEqual(len(self.plugin._archives), 1)
        self.assertTrue(self.plugin._archives[0]['tracking_stopped'])
        self.assertEqual(self.plugin._archives[0]['tracking_message'], '用户手动停止跟踪')


    def test_active_poster_is_bound_to_season_and_survives_stop_and_reload(self):
        poster = 'https://image.tmdb.org/t/p/w500/season2.jpg'
        self.gateway.current_subscriptions = [self.subscription(), self.subscription(18, season=2, poster=poster)]
        self.gateway.history_poster = Mock(return_value='')
        self.plugin.run_cycle()
        first, second = sorted(self.plugin._jobs.values(), key=lambda j: j['season'])
        self.assertFalse(first.get('poster'))
        self.assertEqual(second['poster'], poster)
        self.assertTrue(self.plugin._stop_job(second['id'])['success'])
        self.plugin.init_plugin(self.config)
        self.plugin.run_cycle()
        self.assertEqual(self.plugin._jobs[second['id']]['poster'], poster)
        self.gateway.history_poster.assert_called_once_with('123', 1)

    def test_legacy_backfill_does_not_wake_stopped_job_or_overwrite_dates(self):
        job = self.enroll()
        self.delete()
        stamp = job['updated_at']
        self.gateway.history_poster = Mock(return_value='/old.jpg')
        self.plugin.run_cycle()
        self.assertEqual(job['poster'], 'https://image.tmdb.org/t/p/w500/old.jpg')
        self.assertEqual(job['updated_at'], stamp)
        self.assertTrue(job['tracking_stopped'])
        self.assertEqual(job['state'], 'cancelled')
        self.assertFalse(self.gateway.copied)

    def test_missing_image_service_is_nonfatal_and_throttled(self):
        self.gateway.history_poster = Mock(side_effect=RuntimeError('offline'))
        job = self.enroll()
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_stability')
        self.assertEqual(self.gateway.history_poster.call_count, 1)
        self.assertFalse(self.plugin._error)

    def test_one_shot_action_resets_all_inputs_and_preserves_preferences(self):
        job = self.enroll()
        self.plugin.init_plugin(dict(self.config, operation='manual_confirm', manual_job=job['id'], manual_total='3'))
        self.assertTrue(self.plugin._jobs[job['id']]['manual'])
        self.assertEqual(self.plugin._jobs[job['id']]['manual_total'], 3)
        saved = self.plugin.saved_config
        self.assertEqual((saved['operation'], saved['manual_job'], saved['manual_total']), ('none', '', 0))
        self.assertFalse(saved['manual_confirm'])
        self.assertEqual(saved['target_directory'], self.config['target_directory'])

    def test_reject_conflicting_actions_and_failure_to_reset(self):
        key = self.enroll()['id']
        self.plugin.init_plugin(dict(self.config, operation='manual_stop', manual_push=True, manual_job=key))
        self.assertIn('只能执行一项', self.plugin._error)
        self.assertFalse(self.plugin._jobs[key].get('tracking_stopped'))
        with patch.object(self.plugin, 'update_config', return_value=False):
            self.plugin.init_plugin(dict(self.config, operation='manual_stop', manual_job=key))
        self.assertIn('未能复位', self.plugin._error)
        self.assertFalse(self.plugin._jobs[key].get('tracking_stopped'))

    def test_stale_previous_selection_is_cleared_on_upgrade(self):
        self.plugin.init_plugin(dict(self.config, manual_job='inactive'))
        self.assertFalse(self.plugin.saved_config['manual_job'])
        self.assertTrue(self.plugin._enabled)

    def test_paused_processing_refuses_manual_dispatch(self):
        key = self.enroll()['id']
        self.plugin.init_plugin(dict(self.config, operation='manual_push', manual_job=key, watch_subscriptions=False))
        self.assertIn('暂停', self.plugin._error)
        self.assertFalse(self.plugin.get_service())
        self.assertFalse(self.plugin.api_scan()['success'])
        self.assertFalse(self.plugin.api_retry({})['success'])
        self.assertFalse(self.plugin._jobs[key]['manual'])

    def test_empty_push_does_not_arm_next_episode(self):
        rows = self.gateway.rows
        self.gateway.rows = []
        key = self.enroll()['id']
        self.plugin.init_plugin(dict(self.config, operation='manual_push', manual_job=key))
        self.plugin.run_cycle()
        job = self.plugin._jobs[key]
        self.assertFalse(job['manual_push'])
        self.assertFalse(job['manual'])
        self.gateway.rows = rows[:1]
        job['next_run'] = 0
        self.plugin.run_cycle()
        self.assertEqual(job['state'], 'waiting_complete')
        self.assertFalse(self.gateway.copied)


class SubscriptionQueryContract(unittest.TestCase):
    def context(self, **attributes):
        sdk = types.ModuleType('app.sdk.queries')
        sdk.__dict__.update(attributes)
        types_module = types.ModuleType('app.schemas.types')
        types_module.MediaType = types.SimpleNamespace(TV='电视剧')
        return patch.dict('sys.modules', {'app.sdk.queries': sdk, 'app.schemas.types': types_module})

    def test_current_subscriptions_read_all_tv_pages_without_state_filter(self):
        query = Mock(side_effect=[types.SimpleNamespace(items=[{'id': 17}], has_next=True),
                                  types.SimpleNamespace(items=[{'id': 18}], has_next=False)])
        with self.context(list_subscriptions=query):
            self.assertEqual(Gateway.subscriptions(), [{'id': 17}, {'id': 18}])
        self.assertEqual(query.call_count, 2)
        for page, call in enumerate(query.call_args_list, 1):
            self.assertEqual(call.kwargs['filters'], {'media_types': ['电视剧']})
            self.assertEqual(call.kwargs['page'], {'page': page, 'count': 200, 'sort': {'field': 'id', 'direction': 'asc'}})

    def test_poster_query_is_scoped_to_tv_identity_and_exact_season(self):
        query = Mock(return_value=types.SimpleNamespace(items=[
            {'media_id': '123', 'season': 1, 'poster': '/wrong.jpg'},
            {'media_id': '456', 'season': 2, 'poster': '/wrong.jpg'},
            {'media_id': '123', 'season': 2, 'poster': '/match.jpg'}]))
        with self.context(list_subscription_history=query):
            import sys
            sys.modules['app.schemas.types'].MediaSource = types.SimpleNamespace(TMDB='themoviedb')
            self.assertTrue(Gateway.history_poster('123', 2).endswith('/match.jpg'))
        self.assertEqual(query.call_args.kwargs['filters'], {'media_source': 'themoviedb',
                         'media_id': '123', 'season': 2, 'media_types': ['电视剧']})

    def test_completion_recovery_queries_exact_id_without_listing_history(self):
        query = Mock(return_value={'id': 17, 'season': 1})
        with self.context(get_subscription_history=query):
            self.assertEqual(Gateway.completed_subscription(17), {'id': 17, 'season': 1})
        query.assert_called_once_with(17)
