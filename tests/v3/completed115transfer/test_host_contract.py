"""Check the actual adapter's native call arguments and the current source ABI."""
import ast
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from support import Gateway, PACKAGE, ROOT


def fake_module(name, **fields):
    result = types.ModuleType(name)
    result.__dict__.update(fields)
    return result


class DTO:
    def __init__(self, **values):
        self.__dict__.update(values)

    @classmethod
    def model_validate(cls, values):
        return cls(**values)


class NativeChain:
    calls = []

    def do_transfer(self, fileitem, mtype=None, media_source=None, media_id=None, season=None,
                    target_directory=None, target_storage=None, target_path=None, transfer_type=None,
                    background=True, manual=False, force=False, preview=False, reorganize=False,
                    sync_extra_files=False, continue_callback=None):
        args = dict(locals())
        args.pop('self')
        self.calls.append(args)
        if preview:
            return True, {'items': [{'success': True, 'source': fileitem.path, 'source_storage': 'local',
                                    'target': '/cloud/Example/Season 01/S01E01.mkv', 'season': 1, 'episode': 1}]}
        return True, ''


class HostContract(unittest.TestCase):
    source = {'source': str(Path('/library/Example/Season 01/S01E01.mkv'))}

    @classmethod
    def preview_item(cls, name='S01E01.mkv', **updates):
        return dict({
            'success': True,
            'source': str(Path(cls.source['source']).with_name(name)),
            'source_storage': 'local',
            'target': '/cloud/Example/Season 01/' + name,
            'season': 1,
            'episode': 1,
        }, **updates)

    def preview_result(self, result, success=True):
        with patch.object(Gateway, '_transfer', return_value=(success, result)):
            return Gateway.preview(self.source, '123', 1, {}, True, lambda: True)

    def test_actual_adapter_uses_internal_copy_and_never_reorganizes(self):
        NativeChain.calls.clear()
        replacements = {
            'app.chain.transfer': fake_module('app.chain.transfer', TransferChain=NativeChain),
            'app.schemas.file': fake_module('app.schemas.file', FileItem=DTO),
            'app.schemas.system': fake_module('app.schemas.system', TransferDirectoryConf=DTO),
            'app.schemas.types': fake_module('app.schemas.types', MediaSource=types.SimpleNamespace(TMDB='themoviedb'),
                                             MediaType=types.SimpleNamespace(TV='电视剧')),
        }
        with tempfile.TemporaryDirectory() as temp, patch.dict('sys.modules', replacements):
            source = Path(temp) / 'S01E01.mkv'
            source.write_bytes(b'video')
            item = {'source': str(source)}
            target = {'name': '115', 'library_path': '/cloud', 'library_storage': 'u115',
                      'transfer_type': 'copy', 'overwrite_mode': 'never'}
            Gateway.preview(item, '123', 1, target, True, lambda: True)
            Gateway.copy(item, '123', 1, target, True, lambda: True)
            self.assertTrue(source.exists())
        self.assertEqual(len(NativeChain.calls), 2)
        self.assertTrue(NativeChain.calls[0]['preview'])
        self.assertFalse(NativeChain.calls[1]['preview'])
        for call in NativeChain.calls:
            self.assertEqual(call['transfer_type'], 'copy')
            self.assertEqual(call['target_directory'].transfer_type, 'copy')
            self.assertEqual(call['target_directory'].overwrite_mode, 'never')
            self.assertEqual(call['target_storage'], 'u115')
            self.assertFalse(call['background'])
            self.assertFalse(call['manual'])
            self.assertFalse(call['reorganize'])
            self.assertTrue(call['force'])  # Per-source native history must not suppress another target.
            self.assertEqual(call['media_source'], 'themoviedb')
            self.assertEqual(call['media_id'], '123')
            self.assertTrue(call['sync_extra_files'])
            self.assertTrue(call['continue_callback']())

    def test_target_directory_forces_copy_without_overwriting(self):
        native = {'name': '115', 'library_path': '/cloud', 'library_storage': 'u115',
                  'transfer_type': 'move', 'overwrite_mode': 'always'}
        from support import logic
        target = Gateway.target_directory(logic.directory_key(native), [native])
        self.assertEqual(target['transfer_type'], 'copy')
        self.assertEqual(target['overwrite_mode'], 'never')
        self.assertEqual(native['transfer_type'], 'move')
        self.assertEqual(native['overwrite_mode'], 'always')

    def test_preview_returns_requested_video_among_successful_sidecars(self):
        video = self.preview_item()
        items = [self.preview_item('S01E01.zh.srt'), video,
                 self.preview_item('S01E01.ac3'), self.preview_item('poster.jpg')]
        self.assertIs(self.preview_result({'items': items}), video)

    def test_preview_accepts_skipped_sidecars_and_existing_main_video(self):
        for skipped in ('main', 'sidecar'):
            for overall_success in (True, False):
                with self.subTest(skipped=skipped, overall_success=overall_success):
                    video = self.preview_item()
                    subtitle = self.preview_item('S01E01.zh.srt')
                    item = video if skipped == 'main' else subtitle
                    item.update(success=False, overwrite_skipped=True, message='目标文件已存在')
                    self.assertIs(self.preview_result({'items': [subtitle, video]}, overall_success), video)

    def test_preview_rejects_absent_or_duplicate_requested_video(self):
        for items in ([], [self.preview_item('S01E01.zh.srt')],
                      [self.preview_item(), self.preview_item()]):
            with self.subTest(items=items):
                with self.assertRaisesRegex(RuntimeError, '未包含本次视频'):
                    self.preview_result({'items': items})

    def test_preview_requires_exact_source_not_only_the_filename(self):
        wrong = self.preview_item(source=str(Path('/other/Season 01/S01E01.mkv')))
        with self.assertRaisesRegex(RuntimeError, '未包含本次视频'):
            self.preview_result({'items': [wrong]})

    def test_preview_rejects_other_videos_even_when_skipped(self):
        for name in ('S01E02.mkv', 'S01E02.MP4'):
            for skipped in (True, False):
                with self.subTest(name=name, skipped=skipped):
                    extra = self.preview_item(name, success=not skipped, overwrite_skipped=skipped)
                    with self.assertRaisesRegex(RuntimeError, '包含其他视频'):
                        self.preview_result({'items': [self.preview_item(), extra]})

    def test_preview_rejects_failed_main_or_sidecar_despite_other_skips(self):
        for failed_name in ('S01E01.mkv', 'S01E01.zh.srt'):
            for overall_success in (True, False):
                with self.subTest(failed=failed_name, overall_success=overall_success):
                    items = [self.preview_item(), self.preview_item('S01E01.zh.srt'),
                             self.preview_item('poster.jpg', success=False, overwrite_skipped=True)]
                    failed = next(item for item in items if Path(item['source']).name == failed_name)
                    failed.update(success=False, message='存储查询失败')
                    with self.assertRaisesRegex(RuntimeError, '存储查询失败'):
                        self.preview_result({'items': items}, overall_success)

    def test_preview_requires_successful_native_summary_without_skips(self):
        with self.assertRaisesRegex(RuntimeError, '整理已取消'):
            self.preview_result({'items': [self.preview_item()], 'message': '整理已取消'}, False)

    def test_preview_rejects_non_preview_native_results(self):
        for result in (None, '', '识别失败', {}):
            with self.subTest(result=result):
                with self.assertRaises(RuntimeError):
                    self.preview_result(result, False)

    def copy_after_cover_skip(self, *, message=None, video=None, sidecars=None, remote=None, active=True):
        source = dict(self.source, resolved_source=str(Path(self.source['source']).resolve()),
                      episodes=[1], target='/cloud/Example/Season 01/S01E01.mkv', size=123)
        reason = '媒体库存在同名文件，当前覆盖模式为不覆盖'
        if video is None:
            video = self.preview_item(success=False, overwrite_skipped=True, message=reason)
        if sidecars is None:
            sidecars = [self.preview_item('poster.jpg', success=False, overwrite_skipped=True, message=reason)]
        if message is None:
            message = 'poster.jpg ' + reason
        if remote is None:
            remote = {'type': 'file', 'path': source['target'], 'size': 123}
        with patch.object(Gateway, '_transfer', side_effect=[
            (False, message), (False, {'items': [video, *sidecars]})
        ]) as transfer, patch.object(Gateway, 'remote_item',
                                     **({'side_effect': remote} if isinstance(remote, Exception) else {'return_value': remote})) as query:
            Gateway.copy(source, '123', 1, {'library_path': '/cloud'}, True, lambda: active)
            self.assertEqual(transfer.call_count, 2)
            query.assert_called_once_with(source['target'])

    def test_copy_reconciles_only_confirmed_video_and_explicit_sidecar_skips(self):
        self.copy_after_cover_skip()
        self.copy_after_cover_skip(message={'message': 'poster.jpg 媒体库存在同名文件，当前覆盖模式为不覆盖'})
        reason = '媒体库存在同名文件，当前覆盖模式为不覆盖'
        self.copy_after_cover_skip(
            message='poster.jpg ' + reason + '、fanart.jpg ' + reason,
            sidecars=[self.preview_item(name, success=False, overwrite_skipped=True, message=reason)
                      for name in ('poster.jpg', 'fanart.jpg')])

    def test_copy_does_not_mask_native_video_or_unknown_or_truncated_errors(self):
        for message in ('S01E01.mkv 上传失败', '存储连接超时', '',
                        'poster.jpg 媒体库存在同名文件，当前覆盖模式为不覆盖，等3个文件错误！'):
            with self.subTest(message=message), self.assertRaises(RuntimeError):
                self.copy_after_cover_skip(message=message)

    def test_copy_requires_exact_nonzero_cloud_video_before_reconciling_cover_skip(self):
        for remote in ({}, {'type': 'file', 'path': '/elsewhere/S01E01.mkv', 'size': 123},
                       {'type': 'file', 'path': '/cloud/Example/Season 01/S01E01.mkv', 'size': 122},
                       {'type': 'file', 'path': '/cloud/Example/Season 01/S01E01.mkv', 'size': None}):
            with self.subTest(remote=remote), self.assertRaises(RuntimeError):
                self.copy_after_cover_skip(remote=remote)

    def test_copy_does_not_accept_a_video_still_only_planned_or_queued(self):
        with self.assertRaises(RuntimeError):
            self.copy_after_cover_skip(video=self.preview_item())

    def test_copy_rechecks_native_plan_identity_and_all_sidecar_failures(self):
        for changes in ({'episode': 2}, {'season': 2}, {'target': '/cloud/other/S01E01.mkv'}):
            with self.subTest(changes=changes), self.assertRaises((RuntimeError, ValueError)):
                self.copy_after_cover_skip(video=self.preview_item(
                    success=False, overwrite_skipped=True, **changes))
        with self.assertRaises(RuntimeError):
            self.copy_after_cover_skip(sidecars=[self.preview_item('poster.jpg', success=False, message='上传失败')])
        with self.assertRaises(RuntimeError):
            self.copy_after_cover_skip(sidecars=[self.preview_item('S01E02.mkv', success=False, overwrite_skipped=True)])

    def test_copy_preserves_cancel_and_remote_query_errors(self):
        with self.assertRaises(RuntimeError):
            self.copy_after_cover_skip(active=False)
        with self.assertRaisesRegex(RuntimeError, '115查询失败'):
            self.copy_after_cover_skip(remote=RuntimeError('115查询失败'))

    def test_copy_without_sidecars_keeps_native_failure(self):
        with patch.object(Gateway, '_transfer', return_value=(False, '上传失败')) as transfer:
            with self.assertRaisesRegex(RuntimeError, '上传失败'):
                Gateway.copy(self.source, '123', 1, {}, False, lambda: True)
            transfer.assert_called_once()

    def test_downloaded_current_v3_signature_accepts_all_adapter_keywords(self):
        contract = ROOT / '_reference/app/chain/transfer/workflow.py'
        if not contract.exists():
            self.skipTest('public source reference is a development-only cache')
        tree = ast.parse(contract.read_text(encoding='utf-8'))
        native = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'do_transfer')
        available = {arg.arg for arg in native.args.args + native.args.kwonlyargs}
        adapter = ast.parse((PACKAGE / 'host.py').read_text(encoding='utf-8'))
        call = next(node for node in ast.walk(adapter) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute) and node.func.attr == 'do_transfer')
        self.assertTrue({kw.arg for kw in call.keywords}.issubset(available))

    def test_market_metadata_matches_plugin_identity_and_version(self):
        index = json.loads((ROOT / 'package.v3.json').read_text(encoding='utf-8'))
        from support import Plugin
        meta = index[Plugin.__name__]
        self.assertEqual(meta['version'], Plugin.plugin_version)
        self.assertEqual(meta['name'], Plugin.plugin_name)
        self.assertEqual(PACKAGE.name, Plugin.__name__.lower())
        self.assertIn('v' + meta['version'], meta['history'])

    def test_native_query_matches_exact_path_size_and_file_type(self):
        exact = {'type': 'file', 'path': '/cloud/show/S01/a.mkv', 'size': 123}
        self.assertTrue(Gateway.matches(exact, exact['path'], 123))
        for update in ({'path': '/other/a.mkv'}, {'size': None}, {'size': '123'}, {'size': 122}, {'type': 'dir'}):
            self.assertFalse(Gateway.matches(dict(exact, **update), exact['path'], 123))
