"""Read-only upload reporting, independent of live MP rendering."""
import copy
import unittest

from support import plugin_module

ui = plugin_module.ui


def nodes(tree):
    for node in tree if isinstance(tree, list) else [tree]:
        yield node
        yield from nodes(node.get('content', []))


def visible_text(tree):
    return '\n'.join(str(text) for node in nodes(tree) if node.get('component') != 'style'
                     if (text := node.get('text') or node.get('props', {}).get('text')))


class UploadReport(unittest.TestCase):
    def setUp(self):
        self.files = [
            {'source': f'/library/Example/Example.S01E{episode:02}.mkv', 'episodes': [episode]}
            for episode in (1, 2, 3)
        ]
        self.job = {
            'id': 'internal-task-id', 'media_id': '123', 'title': 'Example', 'season': 1,
            'state': 'pending', 'origin': 'subscribe', 'files': self.files, 'manifest': [],
            'message': '待检查', 'updated_at': 1, 'transitions': [
                {'state': 'simulated', 'message': '试运行通过，内部预览与核验记录'},
            ],
        }

    def report(self, **changes):
        job = copy.deepcopy(self.job)
        job.update(changes)
        return ui.page([job], '', enabled=True)

    def manifest(self, complete=0):
        return [dict(item, target='/cloud/' + item['source'].rsplit('/', 1)[-1], verified=index < complete)
                for index, item in enumerate(self.files)]

    def test_waiting_task_counts_local_files_before_manifest_exists(self):
        text = visible_text(self.report(state='waiting_stability', message='等待相同季集数据的第二次复查，间隔至少24小时'))
        self.assertIn('本地3个视频', text)
        self.assertIn('间隔至少24小时', text)
        self.assertNotIn('0/0', text)
        self.assertNotIn('/library/', text)
        self.assertNotIn('internal-task-id', text)
        self.assertIn('Example.S01E01.mkv', text)

    def test_poster_uses_native_cache_and_fallback_without_exposing_secrets(self):
        report = self.report(poster='https://image.tmdb.org/t/p/w500/poster.jpg')
        img = next(n for n in nodes(report) if n['component'] == 'VImg')
        self.assertEqual(img['props']['src'], 'api/v1/system/cache/image?url=https%3A%2F%2Fimage.tmdb.org%2Ft%2Fp%2Fw500%2Fposter.jpg')
        for bad in ('file:///a.png', 'javascript:alert(1)', 'https://example.org/a?token=secret', 'https://u:p@example.org/a'):
            report = self.report(poster=bad)
            self.assertFalse(any(n['component'] == 'VImg' for n in nodes(report)))
            self.assertIn('Example', visible_text(report))
            self.assertNotIn(bad, str(report))

    def test_single_operation_and_guarded_directory_overrides(self):
        dirs = [{'name': 'TV', 'library_path': '/library', 'library_storage': 'local'}]
        tree, defaults = ui.form(dirs, [self.job], '')
        fields = {n['props']['model']: n for n in nodes(tree) if n.get('props', {}).get('model')}
        self.assertTrue(set(fields).isdisjoint({'onlyonce', 'manual_push', 'manual_stop', 'manual_confirm', 'retry_failed'}))
        self.assertEqual(defaults['operation'], 'none')
        self.assertEqual(len(fields['operation']['props']['items']), 6)
        self.assertTrue(any('source_directories' in n.get('props', {}).get('show', '') for n in nodes(tree)))

    def test_all_states_are_read_only_without_internal_steps(self):
        for state in ('pending', 'checking', 'waiting_metadata', 'waiting_complete', 'waiting_stability',
                      'simulated', 'transferring', 'verifying', 'completed', 'failed', 'paused'):
            with self.subTest(state=state):
                report = self.report(state=state, message='必要的等待或失败原因')
                self.assertFalse(any(node.get('component') == 'VBtn' or node.get('events') for node in nodes(report)))
                text = visible_text(report)
                for internal in ('等待预览', '待核验', '试运行', '最近处理记录', '确认完结（', '0/0'):
                    self.assertNotIn(internal, text)

    def test_active_file_is_distinct_from_completed_and_queued_files(self):
        report = self.report(state='transferring', manifest=self.manifest(1), current_source=self.files[1]['source'])
        self.assertIn('上传中\n已完成1/3个视频', visible_text(report))
        cells = [node['text'] for node in nodes(report) if node.get('component') == 'td']
        self.assertEqual(cells, ['Example.S01E01.mkv', '1', '已上传',
                                 'Example.S01E02.mkv', '2', '上传中',
                                 'Example.S01E03.mkv', '3', '等待上传'])

    def test_confirming_result_stays_in_upload_progress(self):
        report = self.report(state='verifying', manifest=self.manifest(1), current_source=self.files[1]['source'],
                             message='核验第2/3个视频')
        text = visible_text(report)
        self.assertIn('上传中\n已完成1/3个视频', text)
        self.assertIn('确认上传结果', text)
        self.assertNotIn('核验', text)

    def test_completed_progress_distinguishes_existing_cloud_file(self):
        manifest = self.manifest(3)
        manifest[0]['skipped_existing'] = True
        report = self.report(state='completed', manifest=manifest, message='3个视频已核验，本地文件保留')
        text = visible_text(report)
        self.assertIn('上传完成\n已完成3/3个视频', text)
        self.assertIn('115已存在', text)
        self.assertEqual(sum(node.get('text') == '已上传' for node in nodes(report)), 2)
        self.assertNotIn('核验', text)

    def test_partial_failure_keeps_completed_count_and_failure_reason(self):
        report = self.report(state='failed', manifest=self.manifest(1), message='115连接失败')
        text = visible_text(report)
        self.assertIn('上传失败，等待重试\n已完成1/3个视频', text)
        self.assertIn('115连接失败', text)
        self.assertEqual(sum(node.get('text') == '未完成' for node in nodes(report)), 2)

    def test_paused_history_is_disabled_not_retry_exhausted(self):
        text = visible_text(self.report(state='paused', origin='history', message='全库历史扫描任务已停用'))
        self.assertIn('已停用\n本地3个视频', text)
        self.assertNotIn('重试次数', text)
        paused = visible_text(self.report(state='paused', message='115连接失败'))
        self.assertIn('重试次数已用完', paused)
        self.assertIn('115连接失败', paused)

    def test_empty_task_avoids_zero_denominator_and_empty_table(self):
        report = self.report(files=[], manifest=[])
        text = visible_text(report)
        self.assertIn('尚未发现本地视频', text)
        self.assertNotIn('0/0', text)
        self.assertFalse(any(node.get('component') == 'VTable' for node in nodes(report)))

    def test_manifest_is_the_upload_progress_source(self):
        report = self.report(state='transferring', files=self.files[:1], manifest=self.manifest(1))
        self.assertIn('已完成1/3个视频', visible_text(report))

    def test_rechecking_uses_current_files_instead_of_old_completed_manifest(self):
        stale = [{'source': '/library/Old.S01E01.mkv', 'episodes': [1], 'verified': True}]
        for state in ('pending', 'checking', 'waiting_metadata', 'waiting_complete', 'waiting_stability', 'simulated'):
            with self.subTest(state=state):
                report = self.report(state=state, files=self.files, manifest=stale, message='等待本季正确集数')
                text = visible_text(report)
                self.assertIn('本地3个视频', text)
                self.assertIn('Example.S01E03.mkv', text)
                self.assertNotIn('Old.S01E01.mkv', text)
                self.assertNotIn('已上传', text)
                self.assertNotIn('1/1', text)
                self.assertNotIn('已完成', text)
        self.assertTrue(stale[0]['verified'])

    def test_rechecking_without_local_files_does_not_fall_back_to_old_manifest(self):
        report = self.report(state='checking', files=[], manifest=self.manifest(3))
        text = visible_text(report)
        self.assertIn('尚未发现本地视频', text)
        self.assertNotIn('已上传', text)
        self.assertNotIn('3/3', text)

    def test_windows_file_paths_are_displayed_as_names(self):
        report = self.report(files=[{'source': r'D:\Library\Example\S01E01.mkv', 'episodes': [1]}])
        text = visible_text(report)
        self.assertIn('S01E01.mkv', text)
        self.assertNotIn('Library', text)

    def test_pending_subscriptions_show_waiting_reason_without_internal_ids(self):
        report = ui.page([], '', [{'title': 'Example', 'season': 1, 'media_id': '987654'}], enabled=True)
        text = visible_text(report)
        self.assertIn('等待本地整理完成', text)
        self.assertIn('Example · 第1季', text)
        self.assertNotIn('987654', text)

    def test_view_separates_history_from_work_and_suppresses_duplicate_events(self):
        stopped = dict(self.job, title='Stopped', state='cancelled', tracking_stopped=True)
        archived = dict(self.job, title='Empty', state='archived')
        finished = dict(self.job, title='Uploaded', state='completed', cms_notify={'state': 'sent'})
        followup = dict(finished, title='Retry', cms_notify={'state': 'failed'})
        tree = ui.page([stopped, archived, finished, followup, self.job], '', [stopped], enabled=True)
        views = {n['props']['class']: visible_text(n) for n in nodes(tree)
                 if n.get('props', {}).get('class') in ('current', 'past')}
        for title in ('Stopped', 'Empty', 'Uploaded'):
            self.assertNotIn(title, views['current'])
            self.assertIn(title, views['past'])
        for title in ('Retry ·', 'Example ·'):
            self.assertIn(title, views['current'])
            self.assertNotIn(title, views['past'])
        self.assertEqual([n['props']['checked'] for n in nodes(tree) if n['component']=='input'], [True, False])

    def test_single_missing_episode_and_empty_known_season(self):
        report = self.report(files=[], state='waiting_complete', required_episodes=[1], message='本地缺少目标集号：[1]')
        self.assertIn('已入库 0 / 1 集', visible_text(report))
        self.assertIn('E1', visible_text(report))
        self.assertNotIn('[1]', visible_text(report))

    def test_coverage_uses_episode_set_not_file_count(self):
        report = self.report(files=[dict(self.files[0], episodes=[1, 2])], required_episodes=[1, 2, 3, 4],
                             state='waiting_complete', message='本地缺少目标集号：[3, 4]')
        self.assertIn('已入库 2 / 4 集', visible_text(report))
        self.assertIn('E3-E4', visible_text(report))
        self.assertEqual(next(n for n in nodes(report) if n['component']=='VProgressLinear')['props']['model-value'], 50)

    def test_settings_remove_dry_run_but_keep_existing_completion_rules(self):
        job = dict(self.job, state='simulated')
        form, defaults = ui.form([], [job], '')
        self.assertNotIn('dry_run', defaults)
        self.assertEqual(defaults['wait_days'], 3)
        self.assertFalse(any(node.get('props', {}).get('model') == 'dry_run' for node in nodes(form)))
        self.assertNotIn('试运行', str(form))
        self.assertIn('24小时', visible_text(form))

    def test_settings_offer_video_upload_only_without_sidecar_switch(self):
        form, defaults = ui.form([], [], '')
        self.assertNotIn('include_sidecar', defaults)
        self.assertFalse(any(node.get('props', {}).get('model') == 'include_sidecar' for node in nodes(form)))
        text = visible_text(form)
        self.assertIn('仅上传视频文件', text)
        self.assertIn('不上传字幕、海报、NFO', text)
        self.assertIn('不刮削', text)
        self.assertIn('CMS', text)

    def test_interval_fields_have_responsive_columns_and_explicit_vertical_spacing(self):
        form, defaults = ui.form([], [], '')
        row = next(node for node in nodes(form) if node.get('component') == 'VRow'
                   and any(n.get('props', {}).get('model') == 'wait_days' for n in nodes(node)))
        columns = row['content']
        self.assertEqual(len(columns), 4)
        for column in columns:
            self.assertEqual(column['component'], 'VCol')
            self.assertEqual(column['props'], {'cols': 12, 'md': 6, 'class': 'py-3'})
            field = column['content'][0]['props']
            self.assertEqual(field['variant'], 'outlined')
            self.assertEqual(field['density'], 'comfortable')
            self.assertEqual(field['class'], 'mb-2')
        self.assertEqual(defaults['check_interval_minutes'], 60)
        self.assertEqual(defaults['retry_interval_minutes'], 60)

    def test_settings_and_page_describe_current_subscriptions_and_stop_deleted_tasks(self):
        stopped = dict(self.job, state='cancelled', tracking_stopped=True)
        tree, _ = ui.form([], [self.job, stopped], '')
        text = visible_text(tree)
        self.assertIn('仍在追更', text)
        self.assertIn('手动删除后停止跟踪', text)
        self.assertNotIn('不能选择MP中尚未完成', text)
        select = next(n for n in nodes(tree) if n.get('props', {}).get('model') == 'manual_job')
        self.assertEqual(len(select['props']['items']), 1)
        report = ui.page([stopped], '', enabled=True, subscriptions=[{'status': 'active'}, {'status': 'completed'}])
        self.assertIn('MP 在订 1 项', visible_text(report))
        self.assertIn('已停止跟踪', visible_text(report))


if __name__ == '__main__':
    unittest.main()
