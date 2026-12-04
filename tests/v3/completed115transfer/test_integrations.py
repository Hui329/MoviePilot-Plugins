"""Contracts for downloader safety and the existing CMS V3 event consumer."""
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from support import Gateway, plugin_module


def module(name, **values):
    result = types.ModuleType(name)
    result.__dict__.update(values)
    return result


class DTO:
    def __init__(self, **values):
        self.__dict__.update(values)

    @classmethod
    def model_validate(cls, values):
        return cls(**values)


class IntegrationContracts(unittest.TestCase):
    def setUp(self):
        self.tid = 'a' * 40
        self.base = Path(Path.cwd().anchor) / 'downloads'
        self.client = Mock()
        self.client.get_torrents.return_value = ([{'hash': self.tid, 'save_path': str(self.base)}], False)
        self.client.get_files.return_value = [{'name': 'Show/S01E01.mkv', 'size': 12}]
        self.service = types.SimpleNamespace(name='QB', type='qbittorrent', instance=self.client,
            config={'name': 'QB', 'config': {'host': 'private-test-only'}},
            module=types.SimpleNamespace(normalize_return_path=lambda p, downloader: str(p)))

    def snapshot(self):
        with patch.object(Gateway, '_download_service', return_value=self.service):
            return Gateway.torrent_snapshot('QB', self.tid)

    def test_exact_hash_file_query_and_native_reverse_path_mapping(self):
        local = Path(self.base.anchor) / 'local'
        self.service.module.normalize_return_path = lambda p, downloader: str(local / p.relative_to(self.base))
        result = self.snapshot()
        self.assertTrue(result['exists'])
        self.assertEqual(result['files'], [{'path': str(local / 'Show/S01E01.mkv'), 'size': 12}])
        self.client.get_torrents.assert_called_once_with(ids=self.tid)
        self.client.get_files.assert_called_once_with(tid=self.tid)
        self.assertNotIn('private-test-only', str(result))

    def test_transmission_object_members_and_hash_fields(self):
        self.client.get_torrents.return_value = ([types.SimpleNamespace(hash_string=self.tid, download_dir=str(self.base))], False)
        self.client.get_files.return_value = [types.SimpleNamespace(name='Show/S01E01.mkv', size=12)]
        self.assertEqual(len(self.snapshot()['files']), 1)

    def test_errors_never_mean_absence_but_confirmed_absence_keeps_binding(self):
        self.client.get_torrents.return_value = ([], True)
        with self.assertRaisesRegex(RuntimeError, '查询失败'):
            self.snapshot()
        self.client.get_torrents.return_value = ([], False)
        result = self.snapshot()
        self.assertFalse(result['exists'])
        self.assertTrue(result['binding'])
        self.client.get_torrents.return_value = ([{'hash': 'b' * 40}], False)
        with self.assertRaisesRegex(RuntimeError, '唯一匹配'):
            self.snapshot()

    def test_unknown_or_escaping_file_members_are_rejected(self):
        for files in (None, [], [{'name': '../S01E01.mkv', 'size': 12}],
                      [{'name': str(Path('/outside/S01E01.mkv')), 'size': 12}],
                      [{'name': 'S01E01.mkv', 'size': None}]):
            with self.subTest(files=files):
                self.client.get_files.return_value = files
                with self.assertRaises((ValueError, RuntimeError)):
                    self.snapshot()

    def test_remote_storage_mapping_never_becomes_a_local_delete_path(self):
        self.service.module.normalize_return_path = lambda p, downloader: 'u115:/remote/path'
        with self.assertRaisesRegex(ValueError, '本地路径'):
            self.snapshot()

    def test_detach_never_asks_download_client_to_delete_data(self):
        with patch.object(Gateway, '_download_service', return_value=self.service):
            Gateway.detach_torrent('QB', self.tid)
        self.client.delete_torrents.assert_called_once_with(delete_file=False, ids=self.tid)

    def cms_context(self, eventmanager):
        return patch.dict('sys.modules', {
            'app.sdk.events': module('app.sdk.events', TransferResultContractData=DTO, eventmanager=eventmanager),
            'app.schemas.file': module('app.schemas.file', FileItem=DTO),
            'app.schemas.transfer': module('app.schemas.transfer', TransferInfo=DTO),
            'app.schemas.types': module('app.schemas.types', EventType=types.SimpleNamespace(TransferComplete='transfer.complete')),
        })

    def cms_job(self):
        return {'id': 'job', 'manifest': [{'source': '/library/S01E01.mkv', 'target': '/cloud/S01E01.mkv', 'size': 12, 'verified': True},
                                         {'source': '/library/S01E02.mkv', 'target': '/cloud/S01E02.mkv', 'size': 15, 'verified': True}]}

    def test_cms_receives_one_typed_season_result_only_after_all_remote_videos_match(self):
        manager = Mock()
        handler = 'app.plugins.cmsnotify.CMSNotify.monitor'
        manager.broadcast_handler_ids.return_value = [handler, 'unrelated.plugin.handler']
        job = self.cms_job()
        remote = {x['target']: {'path': x['target'], 'size': x['size'], 'type': 'file', 'storage': 'u115'}
                  for x in job['manifest']}
        with self.cms_context(manager), patch.object(Gateway, 'remote_item', side_effect=remote.get):
            Gateway.notify_cms(job, {'enabled': True, 'cms_domain': 'test', 'cms_api_token': 'test'})
        manager.send_event_strict.assert_called_once()
        args, kwargs = manager.send_event_strict.call_args
        self.assertEqual(kwargs, {'handler_id': handler})
        payload = args[1]
        self.assertEqual(payload.transferinfo.file_count, 2)
        self.assertEqual(payload.transferinfo.target_diritem.storage, 'u115')
        self.assertTrue(payload.transferinfo.success)
        self.assertFalse(payload.transferinfo.need_scrape)
        self.assertEqual(payload.transferinfo.transfer_type, 'copy')
        manager.send_event.assert_not_called()

    def test_cms_does_not_receive_partial_or_unknown_uploads(self):
        manager = Mock()
        manager.broadcast_handler_ids.return_value = ['app.plugins.cmsnotify.CMSNotify.monitor']
        with self.cms_context(manager), patch.object(Gateway, 'remote_item', return_value=None):
            with self.assertRaisesRegex(ValueError, '未全部确认'):
                Gateway.notify_cms(self.cms_job(), {'enabled': True, 'cms_domain': 'test', 'cms_api_token': 'test'})
        manager.send_event_strict.assert_not_called()

    def test_cms_cancellation_after_remote_verification_stops_delivery(self):
        from support import logic
        manager = Mock()
        manager.broadcast_handler_ids.return_value = ['app.plugins.cmsnotify.CMSNotify.monitor']
        job = self.cms_job()
        remote = {x['target']: {'path': x['target'], 'size': x['size'], 'type': 'file', 'storage': 'u115'}
                  for x in job['manifest']}
        with self.cms_context(manager), patch.object(Gateway, 'remote_item', side_effect=remote.get):
            with self.assertRaises(logic.Cancelled):
                Gateway.notify_cms(job, {'enabled': True, 'cms_domain': 'test', 'cms_api_token': 'test'},
                                   Mock(side_effect=[True, True, False]))
        manager.send_event_strict.assert_not_called()

    def test_cms_disabled_or_missing_listener_never_reports_success(self):
        manager = Mock()
        manager.broadcast_handler_ids.return_value = []
        with self.cms_context(manager):
            with self.assertRaisesRegex(RuntimeError, '未启用'):
                Gateway.notify_cms(self.cms_job(), {'enabled': False})
            with self.assertRaisesRegex(RuntimeError, '监听未就绪'):
                Gateway.notify_cms(self.cms_job(), {'enabled': True, 'cms_domain': 'test', 'cms_api_token': 'test'})
        manager.send_event_strict.assert_not_called()

    def test_completed_tasks_are_excluded_from_manual_correction_choices(self):
        jobs = [{'id': 'done', 'title': 'Done', 'state': 'completed', 'season': 1, 'origin': 'subscribe'},
                {'id': 'waiting', 'title': 'Waiting', 'state': 'waiting_metadata', 'season': 1, 'origin': 'subscribe'}]
        tree, defaults = plugin_module.ui.form([], jobs, '')
        def nodes(items):
            for x in items:
                yield x
                yield from nodes(x.get('content', []))
        select = next(n for n in nodes(tree) if n.get('props', {}).get('model') == 'manual_job')
        self.assertEqual([x['value'] for x in select['props']['items']], ['waiting'])
        self.assertFalse(defaults['cleanup_after_upload'])
        self.assertTrue(defaults['notify_cms'])
