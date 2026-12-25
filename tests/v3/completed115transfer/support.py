"""An offline host harness; this does not claim to be a real MP runtime."""
from __future__ import annotations

import copy
import importlib.util
import logging
import sys
import types
from enum import Enum
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / 'plugins.v3' / 'completed115transfer'


def module(name, **attributes):
    """Register a minimal test double at its production import path."""
    mod = types.ModuleType(name)
    mod.__dict__.update(attributes)
    mod.__path__ = []
    sys.modules[name] = mod
    return mod


class PluginBase:
    """Deep-copying, instance-ID-scoped plugin_data test double."""
    database = {}

    def __init__(self):
        self.messages = []
        self.saved_config = None

    def get_data(self, key):
        return copy.deepcopy(self.database.get((self.__class__.__name__, key)))

    def save_data(self, key, data):
        self.database[(self.__class__.__name__, key)] = copy.deepcopy(data)

    def update_config(self, config):
        self.saved_config = copy.deepcopy(config)
        return True

    def get_config(self, plugin_id=None):
        return {'enabled': True, 'cms_domain': 'test-only', 'cms_api_token': 'test-only'}

    def post_message(self, **message):
        self.messages.append(message)


class EventType(Enum):
    SubscribeAdded = 'subscribe.added'
    SubscribeModified = 'subscribe.modified'
    SubscribeDeleted = 'subscribe.deleted'
    SubscribeComplete = 'subscribe.complete'
    TransferComplete = 'transfer.complete'


class Event:
    def __init__(self, data):
        self.event_data = data


class EventManager:
    @staticmethod
    def register(event):
        return lambda function: function


class MessageType(Enum):
    Plugin = '插件'


class Response:
    """Stands in for the generic pydantic envelope; only subscripting is needed here."""
    def __class_getitem__(cls, item):
        return cls


module('app')
module('app.plugins')
module('app.schemas', Response=Response)
module('app.schemas.types', EventType=EventType, MessageType=MessageType)
module('app.sdk')
module('app.sdk.plugin', _PluginBase=PluginBase)
module('app.sdk.events', Event=Event, eventmanager=EventManager())
module('app.sdk.logging', logger=logging.getLogger('completed115transfer-tests'))
SCHEDULED = []
module('app.sdk.scheduler',
       add_plugin_once_job=lambda *args, **kwargs: SCHEDULED.append((args, kwargs)) or True,
       remove_plugin_once_job=lambda *args: None)
module('app.sdk.config', settings=types.SimpleNamespace(TZ='Asia/Shanghai'))
module('apscheduler')
module('apscheduler.triggers')
module('apscheduler.triggers.interval', IntervalTrigger=lambda **kwargs: kwargs)

spec = importlib.util.spec_from_file_location('app.plugins.completed115transfer', PACKAGE / '__init__.py',
                                              submodule_search_locations=[str(PACKAGE)])
plugin_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = plugin_module
spec.loader.exec_module(plugin_module)
Plugin = plugin_module.Completed115Transfer
logic = sys.modules['app.plugins.completed115transfer.logic']
Gateway = sys.modules['app.plugins.completed115transfer.host'].MoviePilotGateway


class FakeGateway:
    """A deterministic native-copy and exact-path cloud-query boundary."""
    identity = staticmethod(Gateway.identity)
    source_directory = staticmethod(Gateway.source_directory)
    target_directory = staticmethod(Gateway.target_directory)
    matches = staticmethod(Gateway.matches)

    def __init__(self, directories, histories, seasons, episodes):
        self.dirs = directories
        self.rows = histories
        self.seasons = seasons
        self.episodes = episodes
        self.remote = {}
        self.copied = []
        self.previewed = []
        self.queries = 0
        self.history_queries = []
        self.failure_at = None
        self.on_copy = None
        self.query_error = False
        self.misidentify = False
        self.collision = False
        self.torrents = {}
        self.detached = []
        self.detach_effective = True
        self.exclusive_error = False
        self.cms_jobs = []
        self.cms_error = False
        self.current_subscriptions = []
        self.completed_subscription_history = {}

    def check_contracts(self):
        pass

    def directories(self):
        return copy.deepcopy(self.dirs)

    def histories(self, media_id=None):
        self.history_queries.append(media_id)
        return copy.deepcopy([h for h in self.rows if not media_id or h['media_id'] == media_id])

    def subscriptions(self):
        return copy.deepcopy(self.current_subscriptions)

    def completed_subscription(self, subscribe_id):
        return copy.deepcopy(self.completed_subscription_history.get(subscribe_id))

    def season(self, media_id, season):
        return copy.deepcopy(self.seasons), copy.deepcopy(self.episodes)

    def preview(self, source, media_id, season, target, active):
        self.previewed.append(source['source'])
        assert target['transfer_type'] == 'copy' and target['overwrite_mode'] == 'never'
        name = 'collision.mkv' if self.collision else Path(source['source']).name
        return {'success': True, 'source': source['source'], 'source_storage': 'local',
                'season': season + 1 if self.misidentify else season,
                'episode': min(source['episodes']), 'episode_end': max(source['episodes']),
                'target': target['library_path'] + '/Example/Season 01/' + name}

    def copy(self, source, media_id, season, target, active):
        self.copied.append(source['source'])
        if self.failure_at == len(self.copied):
            raise RuntimeError('simulated upload interruption')
        name = Path(source['source']).name
        path = target['library_path'] + '/Example/Season 01/' + name
        self.remote[path] = {'path': path, 'size': source['size'], 'type': 'file', 'fileid': name}
        if self.on_copy:
            self.on_copy(source)

    def remote_item(self, path):
        self.queries += 1
        if self.query_error:
            raise RuntimeError('115 authentication/query failure')
        return copy.deepcopy(self.remote.get(path))

    def verify_history_batch(self, manifest, active):
        return {v['source']: self.verify_history_video(v) for v in manifest}

    def torrent_snapshot(self, name, torrent_hash):
        return copy.deepcopy(self.torrents.get((name, torrent_hash), {'exists': False, 'binding': 'qb-config'}))

    def detach_torrent(self, name, torrent_hash):
        self.detached.append((name, torrent_hash))
        if self.detach_effective:
            self.torrents.pop((name, torrent_hash), None)

    def ensure_cleanup_exclusive(self, plan):
        if self.exclusive_error:
            raise ValueError('存在其他做种任务引用本季文件')

    def check_cms(self, config):
        if self.cms_error:
            raise RuntimeError('CMS通知V3 unavailable')
        return 'app.plugins.cmsnotify.CMSNotify.monitor'

    def notify_cms(self, job, config, active=lambda: True):
        if not active():
            raise logic.Cancelled()
        self.check_cms(config)
        assert all(x['verified'] for x in job['manifest'])
        self.cms_jobs.append(job['id'])
