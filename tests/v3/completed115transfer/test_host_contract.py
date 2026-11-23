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
