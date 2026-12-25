"""Real temporary files/hardlinks with mocked network and download clients."""
import copy
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from support import Event, FakeGateway, Gateway, Plugin, PluginBase, logic

cleanup = sys.modules['app.plugins.completed115transfer.cleanup']


class SeasonCleanup(unittest.TestCase):
    def setUp(self):
        PluginBase.database.clear()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.library, self.download = self.root / 'library', self.root / 'downloads'
        self.season = self.library / 'Example' / 'Season 1'
        self.pack = self.download / 'Example.S01'
        self.other = self.library / 'Example' / 'Season 2'
        for d in (self.season, self.pack, self.other):
            d.mkdir(parents=True)
        self.other_video = self.other / 'Example.S02E01.mkv'
        self.other_video.write_bytes(b'other season')
        self.shared = self.season.parent / 'tvshow.nfo'
        self.shared.write_text('shared metadata')
        self.local = {'name': 'TV', 'library_path': str(self.library), 'library_storage': 'local',
                      'download_path': str(self.download), 'storage': 'local'}
        self.target = {'name': '115', 'library_path': '/cloud', 'library_storage': 'u115'}
        self.rows, self.pairs = [], []
        self.tid = 'a' * 40
        for e in (1, 2):
            src, dst = self.pack / f'Example.S01E{e:02}.mkv', self.season / f'Example.S01E{e:02}.mkv'
            src.write_bytes(b'episode' * (e + 2))
            os.link(src, dst)
            os.utime(src, (time.time() - 3600,) * 2)
            self.pairs.append((src, dst))
            self.rows.append({'id': e, 'status': True, 'media_source': 'themoviedb', 'media_id': '123',
                              'seasons': 'S01', 'episodes': f'E{e:02}', 'src_storage': 'local', 'src': str(src),
                              'dest_storage': 'local', 'dest': str(dst), 'downloader': 'QB', 'download_hash': self.tid})
        self.sidecars = [self.season / 'poster.jpg', self.season / 'Example.S01E01.nfo', self.pack / 'release.nfo']
        for p in self.sidecars:
            p.write_bytes(b'sidecar')
        self.gateway = FakeGateway([self.local, self.target], self.rows,
            [{'season_number': 1, 'episode_count': 2}],
            [{'season_number': 1, 'episode_number': e, 'air_date': '2000-01-01'} for e in (1, 2)])
        self.gateway.torrents[('QB', self.tid)] = {'exists': True, 'binding': 'qb-config',
            'save_path': str(self.download), 'files': sorted([
                {'path': str(p), 'size': p.stat().st_size} for p in [*(s for s, _ in self.pairs), self.sidecars[-1]]
            ], key=lambda x: x['path'])}
        files = logic.collect_files(self.rows, 1, str(self.library))
        self.job = {'id': 'job', 'media_id': '123', 'season': 1, 'source_key': logic.directory_key(self.local),
                    'manifest': [dict(x, verified=True, size=x['signature']['size'], target=f'/cloud/{i}.mkv')
                                 for i, x in enumerate(files)]}
        self.config = {'enabled': True, 'cleanup_after_upload': True,
                       'source_directories': [logic.directory_key(self.local)],
                       'target_directory': logic.directory_key(self.target), 'notify': False}
        self.saved = []

    def plan(self):
        return cleanup.build_plan(self.job, self.rows, self.gateway.dirs, self.gateway, lambda: True)

    def run_plan(self, plan, checkpoint=None, verify=None):
        cleanup.execute_plan(plan, self.gateway, verify or (lambda: None),
                             checkpoint or (lambda: self.saved.append(copy.deepcopy(plan))), lambda: True)

    def assert_local_intact(self):
        for s, d in self.pairs:
            self.assertTrue(s.exists() and d.exists())
        self.assertTrue(all(p.exists() for p in self.sidecars))
        self.assertTrue(self.other_video.exists() and self.shared.exists())

    def start_plugin(self, enabled=True):
        plugin = Plugin()
        plugin._gateway = self.gateway
        plugin.init_plugin(dict(self.config, cleanup_after_upload=enabled))
        plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb',
            'media_id': '123', 'season': 1, 'type': '电视剧', 'name': 'Example'}}))
        plugin.run_cycle()
        key = next(iter(plugin._jobs))
        plugin.api_confirm({'job_id': key, 'confirm': True})
        return plugin, key

    def test_only_current_season_sources_links_sidecars_and_tasks_removed(self):
        plan = self.plan()
        self.assert_local_intact()
        self.run_plan(plan)
        cleanup.prune_empty(plan, lambda: True)
        self.assertTrue(plan['files_complete'])
        self.assertEqual(self.gateway.detached, [('QB', self.tid)])
        self.assertFalse(any(s.exists() or d.exists() for s, d in self.pairs))
        self.assertFalse(any(p.exists() for p in self.sidecars))
        self.assertTrue(self.other_video.exists() and self.shared.exists())
        self.assertTrue(self.library.exists() and self.download.exists())

    def test_remote_failure_never_removes_task_or_file(self):
        plan = self.plan()
        def fail():
            raise RuntimeError('remote incomplete')
        with self.assertRaisesRegex(RuntimeError, 'remote'):
            self.run_plan(plan, verify=fail)
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)

    def test_pack_and_single_torrent_share_only_verified_sources(self):
        single = 'b' * 40
        self.rows[1]['download_hash'] = single
        task = copy.deepcopy(self.gateway.torrents[('QB', self.tid)])
        task['files'] = [item for item in task['files'] if item['path'] == self.rows[1]['src']]
        self.gateway.torrents[('QB', single)] = task
        plan = self.plan()
        self.assertEqual(len(plan['torrents']), 2)
        self.assertEqual(len(plan['files']), 7)
        self.run_plan(plan)
        self.assertEqual(set(self.gateway.detached), {('QB', single), ('QB', self.tid)})
        self.assertTrue(self.other_video.exists())

    def test_pack_cannot_claim_a_different_downloader_or_omit_own_source(self):
        single = 'b' * 40
        self.rows[1].update(download_hash=single, downloader='TR')
        with self.assertRaisesRegex(ValueError, '其他季'):
            self.plan()
        self.rows[1]['downloader'] = 'QB'
        self.gateway.torrents[('QB', self.tid)]['files'] = [
            {'path': self.rows[1]['src'], 'size': self.pairs[1][0].stat().st_size}]
        with self.assertRaisesRegex(ValueError, '其他季'):
            self.plan()
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)

    def test_normalized_roots_keep_trailing_slash_journals_resumable(self):
        self.local['library_path'] += '/'
        self.local['download_path'] += '/'
        self.config['source_directories'] = [logic.directory_key(self.local)]
        plugin, key = self.start_plugin()
        self.gateway.detach_effective = False
        plugin.run_cycle()
        plan = plugin._jobs[key]['cleanup']['plan']
        self.assertEqual(plan['torrents'][0]['state'], 'removing')
        for item in plan['files']:
            item['root'] += '/'
        self.gateway.detach_effective = True
        plugin.api_retry({'job_id': key})
        plugin.run_cycle()
        self.assertEqual(plugin._jobs[key]['cleanup']['state'], 'completed')
        self.assertTrue(self.library.is_dir() and self.download.is_dir())

    def test_extra_season_in_torrent_blocks_all_effects(self):
        self.gateway.torrents[('QB', self.tid)]['files'].append({'path': str(self.other_video), 'size': 12})
        with self.assertRaisesRegex(ValueError, '其他季'):
            self.plan()
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)

    def test_last_local_season_also_removes_exclusive_series_scrape_files(self):
        self.other_video.unlink()
        self.other.rmdir()
        plan = self.plan()
        self.assertIn(str(self.shared), {x['path'] for x in plan['files']})
        self.run_plan(plan)
        cleanup.prune_empty(plan, lambda: True)
        self.assertFalse(self.shared.exists())
        self.assertTrue(self.library.exists())

    def test_unuploaded_video_in_season_directory_blocks_all_effects(self):
        (self.season / 'S01E03.mkv').write_bytes(b'unuploaded')
        with self.assertRaisesRegex(ValueError, '未上传'):
            self.plan()
        self.assert_local_intact()

    def test_missing_history_hash_unknown_root_or_wrong_season_blocks(self):
        for change in ({'download_hash': None}, {'src': str(self.other_video)}, {'seasons': 'S02'}):
            with self.subTest(change=change):
                original = copy.deepcopy(self.rows[0])
                self.rows[0].update(change)
                with self.assertRaises(ValueError):
                    self.plan()
                self.rows[0] = original
        self.assert_local_intact()

    def test_untracked_hardlink_blocks_instead_of_leaving_incomplete_cleanup(self):
        os.link(self.pairs[0][0], self.root / 'third-link.mkv')
        with self.assertRaisesRegex(ValueError, '清单外的硬链接'):
            self.plan()
        self.assert_local_intact()

    def test_copied_source_requires_content_equality_not_just_size(self):
        src, dst = self.pairs[0]
        data = src.read_bytes()
        src.unlink()
        src.write_bytes(b'x' * len(data))
        with self.assertRaisesRegex(ValueError, '内容不一致'):
            self.plan()
        src.write_bytes(data)
        self.plan()
        self.assert_local_intact()

    def test_new_file_or_replacement_after_plan_prevents_any_deletion(self):
        plan = self.plan()
        new = self.season / 'new.strm'
        new.write_text('CMS output')
        with self.assertRaisesRegex(ValueError, '内容发生变化'):
            self.run_plan(plan)
        self.assert_local_intact()
        new.unlink()
        self.pairs[0][1].write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '被替换'):
            self.run_plan(plan)
        self.assertFalse(self.gateway.detached)

    def test_task_removal_must_be_confirmed_before_files(self):
        plan = self.plan()
        self.gateway.detach_effective = False
        with self.assertRaisesRegex(ValueError, '尚未确认'):
            self.run_plan(plan)
        self.assert_local_intact()
        self.assertEqual(plan['torrents'][0]['state'], 'removing')
        self.gateway.detach_effective = True
        self.run_plan(plan)
        self.assertTrue(plan['files_complete'])

    def test_resume_after_effect_before_checkpoint_is_safe(self):
        plan = self.plan()
        saved = None
        def interrupted():
            nonlocal saved
            saved = copy.deepcopy(plan)
            if any(x['state'] == 'deleted' for x in plan['files']):
                raise RuntimeError('power loss')
        with self.assertRaisesRegex(RuntimeError, 'power loss'):
            self.run_plan(plan, checkpoint=interrupted)
        # Simulate the persisted deletion intent before its success checkpoint.
        for x in saved['files']:
            if x['state'] == 'deleted':
                x['state'] = 'deleting'
        self.run_plan(saved)
        self.assertTrue(saved['files_complete'])
        self.assertEqual(len(self.gateway.detached), 1)
        self.assertTrue(self.other_video.exists())

    def test_link_monitor_removes_counterpart_and_empty_folders(self):
        plan = self.plan()
        def simulate_monitor():
            for src, dst in self.pairs:
                if not dst.exists() and src.exists():
                    src.unlink()
                    for sidecar in self.sidecars:
                        sidecar.unlink(missing_ok=True)
                    for folder in (self.season, self.pack):
                        if folder.exists() and not list(folder.iterdir()):
                            folder.rmdir()
        self.run_plan(plan, checkpoint=simulate_monitor)
        self.assertTrue(plan['files_complete'])
        self.assertTrue(self.shared.exists() and self.other_video.exists())
        self.assertTrue(all(i['state'] == 'deleted' for i in plan['files']))

    def test_pack_disappears_between_directory_and_file_checks(self):
        plan = self.plan()
        self.run_plan(plan)
        real_guard = cleanup.guard

        def racing_guard(raw, boundary, *, missing=False):
            if missing and Path(raw).parent == self.pack and self.pack.exists():
                self.pack.rmdir()
            return real_guard(raw, boundary, missing=missing)

        with patch.object(cleanup, 'guard', side_effect=racing_guard):
            cleanup.validate_plan(plan)
        self.assertFalse(self.pack.exists())
        self.assertTrue(self.download.is_dir())

    def test_season_and_pack_disappear_successively_during_validation(self):
        plan = self.plan()
        self.run_plan(plan)
        real_guard = cleanup.guard
        pending = {self.season, self.pack}

        def racing_guard(raw, boundary, *, missing=False):
            parent = Path(raw).parent
            if missing and parent in pending:
                parent.rmdir()
                pending.remove(parent)
            return real_guard(raw, boundary, missing=missing)

        with patch.object(cleanup, 'guard', side_effect=racing_guard):
            cleanup.validate_plan(plan)
        self.assertFalse(pending)
        self.assertTrue(self.other_video.exists() and self.shared.exists())

    def test_pack_disappears_during_prune_without_manual_retry(self):
        plugin, key = self.start_plugin()
        real_guard = cleanup.guard
        raced = []

        def racing_guard(raw, boundary, *, missing=False):
            if Path(raw) == self.pack and not raced:
                plan = (plugin._jobs[key].get('cleanup') or {}).get('plan') or {}
                if plan.get('files_complete'):
                    self.pack.rmdir()
                    raced.append(raw)
            return real_guard(raw, boundary, missing=missing)

        with patch.object(cleanup, 'guard', side_effect=racing_guard):
            plugin.run_cycle()
        self.assertEqual(raced, [str(self.pack)])
        result = plugin._jobs[key]['cleanup']
        self.assertEqual(result['state'], 'completed', result['message'])
        self.assertEqual(self.gateway.detached, [('QB', self.tid)])
        self.assertTrue(self.other_video.exists() and self.shared.exists())
        self.assertTrue(self.download.is_dir() and self.library.is_dir())

    def test_prune_rejects_missing_root_even_if_every_file_is_gone(self):
        plan = self.plan()
        self.run_plan(plan)
        self.pack.rmdir()
        self.download.rmdir()
        with self.assertRaises((FileNotFoundError, ValueError)):
            cleanup.prune_empty(plan, lambda: True)

    def test_prune_rejects_replaced_empty_pack(self):
        plan = self.plan()
        self.run_plan(plan)
        self.pack.rename(self.download / 'original')
        self.pack.mkdir()
        with self.assertRaises(ValueError):
            cleanup.prune_empty(plan, lambda: True)
        self.assertTrue(self.pack.is_dir())

    def test_prune_stops_if_deleted_file_reappears_on_resume(self):
        plan = self.plan()
        self.run_plan(plan)
        restored = self.pairs[0][0]
        restored.write_bytes(b'restored')
        with self.assertRaisesRegex(ValueError, '重新出现'):
            cleanup.prune_empty(plan, lambda: True)
        self.assertEqual(restored.read_bytes(), b'restored')

    def test_prune_keeps_new_files_and_shared_directories(self):
        plan = self.plan()
        self.run_plan(plan)
        late = self.pack / 'new.mkv'
        late.write_bytes(b'other')
        cleanup.prune_empty(plan, lambda: True)
        self.assertEqual(late.read_bytes(), b'other')
        self.assertTrue(self.shared.exists() and self.other_video.exists())

    def test_prune_handles_concurrent_rmdir_of_season_and_parent(self):
        self.other_video.unlink()
        self.other.rmdir()
        plan = self.plan()
        self.run_plan(plan)
        real_rmdir = Path.rmdir

        def racing_rmdir(path):
            if path == self.season:
                real_rmdir(path)
                real_rmdir(path.parent)
            real_rmdir(path)

        with patch.object(Path, 'rmdir', racing_rmdir):
            cleanup.prune_empty(plan, lambda: True)
        self.assertFalse(self.season.parent.exists() or self.pack.exists())
        self.assertTrue(self.library.is_dir() and self.download.is_dir())

    def test_prune_does_not_hide_permission_error(self):
        plan = self.plan()
        self.run_plan(plan)
        with patch.object(Path, 'rmdir', side_effect=PermissionError('denied')):
            with self.assertRaises(PermissionError):
                cleanup.prune_empty(plan, lambda: True)

    def test_unjournaled_pack_loss_stops_cleanup(self):
        plan = self.plan()
        plan['torrents'][0]['state'] = 'removed'
        self.pack.rename(self.download / 'moved')
        with self.assertRaises(FileNotFoundError):
            cleanup.validate_plan(plan)
        self.assertTrue(all(i['state'] == 'pending' for i in plan['files']))
        self.assertTrue(all(dst.exists() for _, dst in self.pairs))

    def test_resume_last_sidecar_unlinked_before_checkpoint_and_pack_gone(self):
        plan = self.plan()
        self.run_plan(plan)
        plan.pop('files_complete')
        next(i for i in plan['files'] if i['path'] == str(self.sidecars[-1]))['state'] = 'deleting'
        self.pack.rmdir()
        self.run_plan(plan)
        self.assertTrue(plan['files_complete'])
        self.assertEqual(self.gateway.detached, [('QB', self.tid)])

    def test_link_monitor_cannot_mask_unrelated_missing_episode(self):
        plan = self.plan()
        def simulate_monitor():
            if not self.pairs[0][1].exists():
                self.pairs[1][1].unlink(missing_ok=True)
        with self.assertRaisesRegex(ValueError, '消失'):
            self.run_plan(plan, checkpoint=simulate_monitor)
        self.assertTrue(self.pairs[1][0].exists())

    def test_link_monitor_mid_validation_sidecar_race_is_reconciled(self):
        plan = self.plan()
        for task in plan['torrents']:
            task['state'] = 'removed'
        self.pairs[0][1].unlink()
        for item in plan['files']:
            if item['path'] == str(self.pairs[0][1]):
                item['state'] = 'deleted'
        real_guard = cleanup.guard
        triggered = False

        def racing_guard(raw, boundary, *, missing=False):
            nonlocal triggered
            if not triggered and raw == str(self.sidecars[0]):
                triggered = True
                self.sidecars[0].unlink(missing_ok=True)
                self.pairs[0][0].unlink(missing_ok=True)
            return real_guard(raw, boundary, missing=missing)

        with patch.object(cleanup, 'guard', side_effect=racing_guard):
            cleanup.validate_plan(plan)
        states = {i['path']: i['state'] for i in plan['files']}
        self.assertEqual(states[str(self.sidecars[0])], 'deleted')
        self.assertEqual(states[str(self.pairs[0][0])], 'deleted')

    def test_reappearing_deleted_path_is_never_deleted_again(self):
        plan = self.plan()
        self.run_plan(plan)
        path = Path(plan['files'][0]['path'])
        path.write_bytes(b'new user file')
        with self.assertRaisesRegex(ValueError, '重新出现'):
            self.run_plan(plan)
        self.assertTrue(path.exists())

    def test_other_seeding_reference_blocks_all_effects(self):
        plan = self.plan()
        self.gateway.exclusive_error = True
        with self.assertRaisesRegex(ValueError, '其他做种'):
            self.run_plan(plan)
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached)

    def test_symlink_member_is_rejected(self):
        link = self.season / 'external.jpg'
        try:
            link.symlink_to(self.shared)
        except OSError:
            self.skipTest('symlink privilege unavailable')
        with self.assertRaisesRegex(ValueError, '符号链接'):
            self.plan()
        self.assert_local_intact()

    def test_plugin_upload_then_cleanup_uses_separate_persistent_state(self):
        plugin, key = self.start_plugin()
        plugin.run_cycle()
        job = plugin._jobs[key]
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(job['cleanup']['state'], 'completed')
        self.assertEqual(len(self.gateway.copied), 2)
        self.assertFalse(self.pairs[0][0].exists())
        self.assertTrue(self.other_video.exists())
        copied = list(self.gateway.copied)
        plugin.run_cycle()
        self.assertEqual(copied, self.gateway.copied)
        self.assertFalse(plugin.api_confirm({'job_id': key, 'confirm': True})['success'])

    def test_cleanup_failure_preserves_upload_success_and_retry_does_not_upload(self):
        plugin, key = self.start_plugin()
        self.gateway.detach_effective = False
        plugin.run_cycle()
        job = plugin._jobs[key]
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(job['cleanup']['state'], 'failed')
        self.assertEqual(job['cms_notify']['state'], 'pending')
        self.assertFalse(self.gateway.cms_jobs)
        self.assert_local_intact()
        uploaded = list(self.gateway.copied)
        self.gateway.detach_effective = True
        self.assertEqual(plugin.api_retry({'job_id': key})['data']['reset'], 1)
        plugin.run_cycle()
        self.assertEqual(plugin._jobs[key]['cleanup']['state'], 'completed')
        self.assertEqual(self.gateway.copied, uploaded)

    def test_enabling_cleanup_enrolls_existing_unfinished_jobs(self):
        plugin, key = self.start_plugin(enabled=False)
        plugin.init_plugin(self.config)
        plugin.run_cycle()
        self.assertTrue(plugin._jobs[key]['cleanup_requested'])
        self.assertEqual(plugin._jobs[key]['cleanup']['state'], 'completed')
        self.assertEqual(self.gateway.detached, [('QB', self.tid)])

    def test_discovery_uses_current_default_even_after_early_event(self):
        plugin = Plugin()
        plugin._gateway = self.gateway
        plugin.init_plugin(dict(self.config, cleanup_after_upload=False))
        plugin.on_subscribe_complete(Event({'subscribe_info': {'media_source': 'themoviedb', 'media_id': '123',
                                                            'season': 1, 'type': '电视剧'}}))
        plugin.init_plugin(self.config)
        plugin.run_cycle()
        self.assertTrue(next(iter(plugin._jobs.values()))['cleanup_requested'])

    def test_disabling_switch_pauses_cleanup_and_reenable_resumes(self):
        plugin, key = self.start_plugin()
        self.gateway.detach_effective = False
        plugin.run_cycle()
        plugin.init_plugin(dict(self.config, cleanup_after_upload=False))
        plugin.api_retry({'job_id': key})
        plugin.run_cycle()
        self.assert_local_intact()
        self.gateway.detach_effective = True
        plugin.init_plugin(self.config)
        plugin.run_cycle()
        self.assertEqual(plugin._jobs[key]['cleanup']['state'], 'completed')

    def test_cms_only_after_whole_season_once_and_after_cleanup(self):
        plugin, key = self.start_plugin()
        self.assertFalse(self.gateway.cms_jobs)
        original = self.gateway.notify_cms
        def notify(job, config, active=lambda: True):
            self.assertFalse(self.pairs[0][0].exists())
            original(job, config, active)
        self.gateway.notify_cms = notify
        plugin.run_cycle()
        self.assertEqual(self.gateway.cms_jobs, [key])
        self.assertEqual(plugin._jobs[key]['cms_notify']['state'], 'sent')
        plugin.run_cycle()
        self.assertEqual(self.gateway.cms_jobs, [key])

    def test_subscription_deleted_before_cleanup_preserves_all_files_and_torrents(self):
        plugin, key = self.start_plugin()
        original = self.gateway.check_cms
        def stop(config):
            plugin.on_subscribe_deleted(Event({'subscribe_id': 17, 'subscribe_info': {
                'media_id': '123', 'type': '电视剧', 'season': 1}}))
            return original(config)
        self.gateway.check_cms = stop
        plugin.run_cycle()
        self.assertEqual(plugin._jobs[key]['state'], 'completed')
        self.assertTrue(plugin._jobs[key]['tracking_stopped'])
        self.assert_local_intact()
        self.assertFalse(self.gateway.detached or self.gateway.cms_jobs)
        plugin.run_cycle()
        self.assertFalse(self.gateway.detached or self.gateway.cms_jobs)

    def test_cms_failure_blocks_cleanup_without_reupload_and_retries_independently(self):
        plugin, key = self.start_plugin()
        self.gateway.cms_error = True
        plugin.run_cycle()
        job = plugin._jobs[key]
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(job['cleanup']['state'], 'failed')
        self.assertEqual(job['cms_notify']['state'], 'failed')
        self.assert_local_intact()
        copies = list(self.gateway.copied)
        self.assertEqual(plugin.api_retry({'job_id': key})['data']['reset'], 1)
        self.gateway.cms_error = False
        plugin.run_cycle()
        self.assertEqual(self.gateway.copied, copies)
        self.assertEqual(plugin._jobs[key]['cleanup']['state'], 'completed')
        self.assertEqual(plugin._jobs[key]['cms_notify']['state'], 'sent')

    def test_no_cms_or_cleanup_on_partial_upload(self):
        plugin, key = self.start_plugin()
        self.gateway.failure_at = 2
        plugin.run_cycle()
        self.assertEqual(plugin._jobs[key]['state'], 'failed')
        self.assertFalse(self.gateway.detached or self.gateway.cms_jobs)
        self.assert_local_intact()

    def test_completed_legacy_upload_can_notify_cms_without_enrolling_cleanup(self):
        plugin, key = self.start_plugin(enabled=False)
        plugin._config['notify_cms'] = False
        plugin.run_cycle()
        self.assertFalse(self.gateway.cms_jobs)
        self.assertEqual(plugin._jobs[key]['state'], 'completed')
        copies = list(self.gateway.copied)
        plugin.init_plugin(self.config)
        plugin.run_cycle()
        self.assertEqual(self.gateway.cms_jobs, [key])
        self.assertEqual(copies, self.gateway.copied)
        self.assert_local_intact()

    def test_changed_downloader_binding_even_when_task_absent_blocks_resume(self):
        plan = self.plan()
        plan['torrents'][0]['state'] = 'removing'
        self.gateway.torrents[('QB', self.tid)] = {'exists': False, 'binding': 'another-server'}
        with self.assertRaisesRegex(ValueError, '下载器配置已变化'):
            self.run_plan(plan)
        self.assert_local_intact()
