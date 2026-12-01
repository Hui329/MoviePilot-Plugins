"""Wait for a completed season, then upload its videos through native MP V3 storage."""
from __future__ import annotations

import copy
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.schemas.types import EventType, MessageType
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .host import MoviePilotGateway
from .cleanup import build_plan, execute_plan, prune_empty
from .logic import (
    BUSY_STATES, Cancelled, Deferred, check_coverage, collect_files, directory_key,
    file_signature, fingerprint, job_key, local_file, numbers, observe, plain,
    season_snapshot, validate_preview, value,
)
from .ui import DEFAULTS, form, page


class Completed115Transfer(_PluginBase):
    """Persistent per-season tasks, with conservative automatic admission and manual override."""

    plugin_name = '完结剧集转存115'
    plugin_desc = '新完成订阅按季仅上传视频至115；可在整季确认上传后清理本季源文件、媒体库及做种任务，后续交给CMS。'
    plugin_icon = 'https://raw.githubusercontent.com/jxxghp/MoviePilot-Frontend/v3/src/assets/images/misc/u115.png'
    plugin_version = '0.2.0'
    plugin_author = 'local'
    plugin_config_prefix = 'completed115transfer_'
    plugin_order = 100
    auth_level = 1

    def __init__(self) -> None:
        """Keep locks and configuration scoped to this runtime plugin instance."""
        super().__init__()
        self._state_lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._enabled = False
        self._generation = 0
        self._jobs: dict[str, dict] = {}
        self._events: dict[str, dict] = {}
        self._config: dict = dict(DEFAULTS)
        self._scan_requested = False
        self._scan_revision = 0
        self._error = ''
        self._gateway = MoviePilotGateway()

    @staticmethod
    def _normalize_config(config: dict | None) -> dict:
        """Preserve per-library mappings and strictly validate numeric form values."""
        result = copy.deepcopy(DEFAULTS)
        result.update(config or {})
        # Ignore the removed legacy switch so stale configs cannot turn broad
        # library discovery back on.
        result.pop('scan_history', None)
        # Upload is automatic after admission. Retire the old preview-only flag
        # even when an older MP configuration still supplies it.
        result.pop('dry_run', None)
        result.pop('include_sidecar', None)
        for key in ('enabled', 'watch_subscriptions',
                    'notify', 'onlyonce', 'retry_failed', 'manual_confirm', 'cleanup_after_upload', 'notify_cms'):
            if not isinstance(result[key], bool):
                raise ValueError(f'{key}必须为布尔值，请重新保存插件配置')
        for key, lower, upper in (
            ('wait_days', 0, 30), ('check_interval_minutes', 5, 10080),
            ('retry_interval_minutes', 5, 10080), ('max_retries', 0, 20), ('manual_total', 0, 1000),
        ):
            raw = result[key]
            number = int(raw)
            if isinstance(raw, (bool, float)) or str(number) != str(raw).strip():
                raise ValueError(f'{key}必须为整数')
            if not lower <= number <= upper:
                raise ValueError(f'{key}必须在{lower}至{upper}之间')
            result[key] = number
        if not isinstance(result['source_directories'], list) or any(not isinstance(k, str) for k in result['source_directories']):
            raise ValueError('本地库选择必须为列表，请重新选择')
        result['source_directories'] = list(dict.fromkeys(result['source_directories']))
        return result

    def init_plugin(self, config: dict | None = None) -> None:
        """Reload safely, recover unfinished tasks, and enqueue one host-managed tick."""
        self.stop_service()
        self._error = ''
        try:
            normalized = self._normalize_config(config)
            state = self.get_data('state') or {'schema_version': 1}
            if not isinstance(state, dict) or state.get('schema_version', 1) != 1:
                raise ValueError('任务数据格式或版本不受支持，已停止运行并保留原数据')
            with self._state_lock:
                self._config = normalized
                self._jobs = copy.deepcopy(state.get('jobs', {}))
                self._events = copy.deepcopy(state.get('events', {}))
                if not isinstance(self._jobs, dict) or not isinstance(self._events, dict):
                    raise ValueError('任务记录损坏，已停止并保留原数据')
                self._scan_requested = bool(state.get('scan_requested', False))
                self._scan_revision = int(state.get('scan_revision', 0))
                for job in self._jobs.values():
                    if job.get('cleanup', {}).get('state') == 'running':
                        job['cleanup'].update(state='pending', next_run=0, message='正在恢复本季清理')
                    if job.get('origin') == 'history':
                        job.update(state='paused', next_run=0,
                                   message='全库历史扫描任务已停用；只处理电视剧订阅完成事件')
                    elif job['state'] in BUSY_STATES or job['state'] == 'simulated':
                        job.update(state='pending', message='正在恢复任务，检查完结条件后自动上传',
                                   next_run=0, current_source='')
            actions = {key: normalized.get(key) for key in ('onlyonce', 'retry_failed', 'manual_confirm')}
            normalized.update(onlyonce=False, retry_failed=False, manual_confirm=False)
            if any(actions.values()) or any(key in (config or {}) for key in ('dry_run', 'include_sidecar')):
                self.update_config(normalized)
            if not normalized['enabled']:
                return
            self._gateway.check_contracts()
            directories = self._gateway.directories()
            if not normalized['source_directories']:
                raise ValueError('请先选择订阅电视剧所在的本地媒体库')
            for key in normalized['source_directories']:
                self._gateway.source_directory(key, directories)
                self._gateway.target_directory(normalized.get(f'target_{key}') or normalized['target_directory'], directories)
            self._enabled = True
            if actions['onlyonce']:
                self._scan_requested = True
                self._scan_revision += 1
            if actions['retry_failed']:
                self._reset_failed()
            if actions['manual_confirm']:
                response = self._confirm(normalized['manual_job'], normalized['manual_total'])
                if not response['success']:
                    self._error = response['message']
            self._persist()
            self._schedule()
        except Exception as exc:
            self._enabled = False
            self._error = str(exc)
            logger.error(f'完结剧集转存115：初始化失败：{exc}')

    def get_state(self) -> bool:
        """Report whether this instance passed configuration and contract checks."""
        return self._enabled

    def stop_service(self) -> None:
        """Invalidate in-flight callbacks and cancel only this instance's queued tick."""
        with self._state_lock:
            self._enabled = False
            self._generation += 1
        try:
            from app.sdk.scheduler import remove_plugin_once_job
            remove_plugin_once_job(self.__class__.__name__, 'process')
        except Exception:
            pass

    def _active(self, token: int) -> bool:
        """Prevent an older generation from scheduling work or committing stale state."""
        return self._enabled and token == self._generation

    def _persist(self, token: int | None = None) -> None:
        """Atomically snapshot instance-owned jobs via plugin_data."""
        with self._state_lock:
            if token is not None and not self._active(token):
                raise Cancelled()
            self.save_data('state', {
                'schema_version': 1, 'jobs': copy.deepcopy(self._jobs),
                'events': copy.deepcopy(self._events), 'scan_requested': self._scan_requested,
                'scan_revision': self._scan_revision,
            })

    def _schedule(self) -> bool:
        """Use the host scheduler rather than keeping private upload threads alive."""
        if not self._enabled:
            return False
        try:
            from app.sdk.scheduler import add_plugin_once_job
            accepted = add_plugin_once_job(self.__class__.__name__, 'process', self.run_cycle,
                                           '完结剧集转存115：检查与转存', delay_seconds=3)
            if not accepted:
                self._error = 'MP调度器未就绪，任务已保留，后续定时服务会重试'
            return bool(accepted)
        except Exception as exc:
            self._error = f'任务已保留，但调度失败：{exc}'
            logger.warning(f'完结剧集转存115：{self._error}')
            return False

    def get_service(self) -> list[dict]:
        """Periodically discover opt-in history and advance all unfinished jobs."""
        if not self._enabled:
            return []
        from apscheduler.triggers.interval import IntervalTrigger
        return [{'id': f'{self.__class__.__name__}.Check', 'name': '完结剧集转存115：定时检查',
                 'trigger': IntervalTrigger(minutes=self._config['check_interval_minutes']),
                 'func': self.run_cycle, 'kwargs': {}}]

    @staticmethod
    def get_command() -> list[dict]:
        """The first version uses authenticated config/API actions only."""
        return []

    def get_api(self) -> list[dict]:
        """Expose authenticated reads and POST-only manual mutations.

        Every endpoint returns the strict {success, message, data} envelope, which
        the host's page-button client requires.
        """
        from app.schemas import Response
        return [{'path': path_, 'endpoint': endpoint, 'methods': [method], 'auth': 'bear', 'summary': summary,
                 'response_model': Response[dict]}
                for path_, endpoint, method, summary in (
                    ('/records', self.api_records, 'GET', '查看任务和文件清单'),
                    ('/scan', self.api_scan, 'POST', '检查已完成订阅'),
                    ('/confirm', self.api_confirm, 'POST', '手动确认一季完结'),
                    ('/retry', self.api_retry, 'POST', '重试失败任务'),
                )]

    @staticmethod
    def _response(success: bool, message: str, data: dict | None = None) -> dict:
        """Build the host envelope without extra top-level fields."""
        return {'success': success, 'message': message, 'data': data or {}}

    def api_records(self) -> dict:
        """Return a detached report that cannot mutate worker state."""
        with self._state_lock:
            return self._response(True, '', {'jobs': copy.deepcopy(list(self._jobs.values())),
                    'pending_subscriptions': copy.deepcopy(list(self._events.values())),
                    'enabled': self._enabled, 'error': self._error})

    def api_scan(self) -> dict:
        """Wake pending subscription candidates without scanning unrelated history."""
        if not self._enabled:
            return self._response(False, self._error or '请先启用插件并选择目录')
        with self._state_lock:
            self._scan_requested = True
            self._scan_revision += 1
            self._persist()
        scheduled = self._schedule()
        return self._response(True, '已保存订阅检查请求', {'scheduled': scheduled})

    def _confirm(self, job_id: str, total: int) -> dict:
        """Allow a human to waive admission delay, never the copy/verification rules."""
        with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                return self._response(False, '请选择已收到订阅完成事件的任务')
            if job.get('origin') != 'subscribe':
                return self._response(False, '此任务不是由电视剧订阅完成事件创建，不能确认或处理')
            if job['state'] in BUSY_STATES:
                return self._response(False, '任务正在处理，请结束后再操作')
            if job['state'] == 'completed':
                return self._response(False, '本季已经上传完成，无需再确认；清理失败请使用重试')
            if job['source_key'] not in self._config['source_directories']:
                return self._response(False, '此任务的本地库不在当前选择范围')
            job.update(manual=True, manual_total=total, state='pending', attempts=0, next_run=0,
                       message='用户已确认本季完结，准备按清单检查', updated_at=time.time())
            self._persist()
        return self._response(True, '已确认，文件检查通过后自动上传', {'job_id': job_id})

    def api_confirm(self, payload: dict) -> dict:
        """Require explicit confirmation and validate the optional human episode count."""
        if not self._enabled:
            return self._response(False, '插件未启用')
        if payload.get('confirm') is not True:
            return self._response(False, '需要显式传入confirm=true')
        try:
            raw = payload.get('total_episodes', 0)
            total = int(raw)
            if isinstance(raw, bool) or str(total) != str(raw) or not 0 <= total <= 1000:
                raise ValueError()
        except (TypeError, ValueError):
            return self._response(False, '总集数必须为0至1000的整数')
        response = self._confirm(str(payload.get('job_id') or ''), total)
        if response['success']:
            self._schedule()
        return response

    def _reset_failed(self, job_id: str | None = None) -> int:
        """Reset only failed/paused jobs; never overwrite a live worker's job."""
        reset_ids = set()
        with self._state_lock:
            for job in self._jobs.values():
                cms = job.get('cms_notify') or {}
                if (job.get('origin') == 'subscribe' and job['state'] == 'completed'
                        and cms.get('state') in ('failed', 'paused') and (not job_id or job['id'] == job_id)):
                    cms.update(state='pending', attempts=0, next_run=0, message='准备重新通知CMS')
                    reset_ids.add(job['id'])
                cleanup = job.get('cleanup') or {}
                if (job.get('origin') == 'subscribe' and job['state'] == 'completed'
                        and cleanup.get('state') in ('failed', 'paused') and (not job_id or job['id'] == job_id)):
                    cleanup.update(state='pending', attempts=0, next_run=0, message='准备重新尝试本季清理')
                    reset_ids.add(job['id'])
                if job.get('origin') == 'subscribe' and job['state'] in ('failed', 'paused') and (not job_id or job['id'] == job_id):
                    job.update(state='pending', attempts=0, next_run=0, message='用户请求重新检查', updated_at=time.time())
                    reset_ids.add(job['id'])
            self._persist()
        return len(reset_ids)

    def api_retry(self, payload: dict) -> dict:
        """Retry one failed job or all failed jobs without bypassing validation."""
        if not self._enabled:
            return self._response(False, '插件未启用')
        count = self._reset_failed(str(payload.get('job_id') or '') or None)
        self._schedule()
        return self._response(True, f'已重置{count}个失败任务', {'reset': count})

    @eventmanager.register(EventType.SubscribeComplete)
    def on_subscribe_complete(self, event: Event) -> None:
        """Snapshot completed subscription identity; defer all TMDB and file I/O."""
        if not self._enabled or not self._config['watch_subscriptions']:
            return
        data = event.event_data or {}
        info = value(data, 'subscribe_info', {}) or {}
        media = value(data, 'mediainfo', {}) or {}
        identity = self._gateway.identity(info) or self._gateway.identity(media)
        season = value(info, 'season')
        media_type = plain(value(info, 'type') or value(media, 'type'))
        if not identity or media_type not in ('电视剧', 'tv'):
            return
        if not isinstance(season, int) or isinstance(season, bool) or season <= 0:
            return
        event_id = f'{identity[0]}:{identity[1]}:{season}'
        token = self._generation
        with self._state_lock:
            if not self._active(token):
                return
            if event_id not in self._events:
                self._events[event_id] = {'media_id': identity[1], 'season': season,
                    'title': value(info, 'name') or value(media, 'title') or identity[1],
                    'subscribe_id': value(data, 'subscribe_id'), 'created_at': time.time(),
                    'cleanup_requested': self._config['cleanup_after_upload']}
            self._persist(token)
        self._schedule()

    @eventmanager.register(EventType.TransferComplete)
    def on_transfer_complete(self, event: Event) -> None:
        """Wake existing subscription candidates when late local sorting finishes."""
        if not self._enabled:
            return
        data = event.event_data or {}
        source = value(data, 'fileitem', {})
        transfer = value(data, 'transferinfo', {})
        destination = value(transfer, 'target_item', {})
        if value(destination, 'storage') != 'local' or value(source, 'storage') != 'local':
            return  # Ignore our own u115 uploads; don't create per-episode upload loops.
        identity = self._gateway.identity(value(data, 'mediainfo', {}))
        with self._state_lock:
            waiting = identity and any(e['media_id'] == identity[1] for e in self._events.values())
        if waiting:
            self._schedule()

    def _enqueue(self, media_id: str, season: int, source_key: str, title: str, origin: str, token: int,
                 cleanup_requested: bool = False) -> str:
        """Persist one idempotent task per standard TMDB season and source library."""
        key = job_key(media_id, season, source_key)
        with self._state_lock:
            if not self._active(token):
                raise Cancelled()
            if key not in self._jobs:
                self._jobs[key] = {'id': key, 'media_source': 'themoviedb', 'media_id': media_id,
                    'season': season, 'source_key': source_key, 'title': title or media_id, 'origin': origin,
                    'state': 'pending', 'message': '待检查', 'manual': False, 'manual_total': 0,
                    'attempts': 0, 'next_run': 0, 'created_at': time.time(), 'updated_at': time.time(),
                    'files': [], 'manifest': [], 'observation': {}, 'cleanup_requested': cleanup_requested}
                self._persist(token)
            elif origin == 'subscribe' and self._jobs[key].get('origin') != 'subscribe':
                # A real subscription event can safely re-admit an older task
                # that was originally discovered by a full-history scan.
                self._jobs[key].update(origin='subscribe', title=title or self._jobs[key]['title'],
                    state='pending', message='已由电视剧订阅完成事件重新加入检查', manual=False,
                    manual_total=0, attempts=0, next_run=0, files=[], manifest=[], observation={},
                    updated_at=time.time(), cleanup_requested=cleanup_requested)
                self._persist(token)
        return key

    def _discover(self, rows: list[dict], directories: list[dict], cfg: dict, token: int,
                  requested: dict | None = None) -> set[str]:
        """Find files for one queued subscription, never for an unscoped history scan."""
        if not requested:
            return set()
        groups: dict[tuple[str, int], list[dict]] = {}
        for row in rows:
            identity = self._gateway.identity(row)
            seasons = numbers(row.get('seasons'), 'S')
            if not identity or len(seasons) != 1 or (season := next(iter(seasons))) <= 0:
                continue
            if requested and (identity[1] != requested['media_id'] or season != requested['season']):
                continue
            groups.setdefault((identity[1], season), []).append(row)
        discovered = set()
        for (media_id, season), histories in groups.items():
            for source_key in cfg['source_directories']:
                source = self._gateway.source_directory(source_key, directories)
                try:
                    files = collect_files(histories, season, source['library_path'])
                except Deferred:
                    continue
                if files:
                    discovered.add(self._enqueue(media_id, season, source_key,
                        (requested or {}).get('title') or histories[-1].get('title') or media_id,
                        'subscribe' if requested else 'history', token, bool(requested.get('cleanup_requested', False))))
        return discovered

    def _update_job(self, job_id: str, token: int, **changes) -> dict:
        """Commit a worker transition without letting a stopped generation overwrite state."""
        with self._state_lock:
            if not self._active(token):
                raise Cancelled()
            current = self._jobs[job_id]
            timestamp = time.time()
            new_state = changes.get('state', current['state'])
            new_message = changes.get('message', current.get('message', ''))
            if new_state != current['state'] or new_message != current.get('message', ''):
                history = current.setdefault('transitions', [])
                history.append({'at': timestamp, 'state': new_state, 'message': new_message})
                current['transitions'] = history[-50:]
            current.update(changes, updated_at=timestamp)
            self._persist(token)
            return copy.deepcopy(self._jobs[job_id])

    def run_cycle(self) -> None:
        """Serialize discovery and native copying on a host scheduler worker."""
        if not self._enabled or not self._run_lock.acquire(blocking=False):
            return
        token = self._generation
        cfg = copy.deepcopy(self._config)
        try:
            directories = self._gateway.directories()
            history_cache: dict[str, list[dict]] = {}
            with self._state_lock:
                scan_requested = self._scan_requested
                scan_revision = self._scan_revision
                pending_events = copy.deepcopy(self._events)
            for event_id, event in pending_events.items():
                media_id = event['media_id']
                if media_id not in history_cache:
                    history_cache[media_id] = self._gateway.histories(media_id)
                discovered = self._discover(history_cache[media_id], directories, cfg, token, event)
                if discovered:
                    with self._state_lock:
                        if self._events.get(event_id) == event:
                            self._events.pop(event_id, None)
                            self._persist(token)
            # A manual scan is only a wake-up for queued subscription events.
            # Clear it after this pass, but retain a request that arrived while
            # a media-scoped history query was in progress.
            with self._state_lock:
                if scan_requested and self._scan_revision == scan_revision:
                    self._scan_requested = False
                    self._persist(token)
            with self._state_lock:
                keys = list(self._jobs)
            for key in keys:
                if not self._active(token):
                    raise Cancelled()
                with self._state_lock:
                    job = copy.deepcopy(self._jobs[key])
                if job.get('origin') != 'subscribe' or job['source_key'] not in cfg['source_directories'] or job['state'] == 'paused':
                    continue
                if job['state'] == 'completed':
                    self._process_cleanup(job, directories, cfg, token)
                    self._process_cms(job, cfg, token)
                    continue
                if job.get('next_run', 0) > time.time():
                    continue
                if job['media_id'] not in history_cache:
                    history_cache[job['media_id']] = self._gateway.histories(job['media_id'])
                self._process(job, history_cache[job['media_id']], directories, cfg, token)
                with self._state_lock:
                    finished = copy.deepcopy(self._jobs[key])
                if finished['state'] == 'completed':
                    self._process_cleanup(finished, directories, cfg, token)
                    self._process_cms(finished, cfg, token)
        except Cancelled:
            pass
        except Exception as exc:
            if self._active(token):
                self._error = f'检查任务失败：{exc}'
                logger.error(f'完结剧集转存115：{self._error}')
        finally:
            self._run_lock.release()

    @staticmethod
    def _today() -> Any:
        """Use the MP timezone for TMDB calendar dates and UTC for elapsed time."""
        try:
            from app.sdk.config import settings
            zone = ZoneInfo(str(getattr(settings, 'TZ', None) or 'Asia/Shanghai'))
        except (ImportError, ZoneInfoNotFoundError, TypeError):
            zone = timezone.utc
        return datetime.now(zone).date()

    def _process(self, job: dict, histories: list[dict], directories: list[dict], cfg: dict, token: int) -> None:
        """Admit a season, freeze its native video plan, then copy and verify each target."""
        key, now = job['id'], time.time()
        active = lambda: self._active(token)
        try:
            self._update_job(key, token, state='checking', message='正在判断本季是否完结及本地集数是否齐全',
                             current_source='')
            source = self._gateway.source_directory(job['source_key'], directories)
            target = self._gateway.target_directory(cfg.get(f"target_{job['source_key']}") or cfg['target_directory'], directories)
            relevant = [h for h in histories if self._gateway.identity(h) == ('themoviedb', job['media_id'])]
            files = collect_files(relevant, job['season'], source['library_path'])
            self._update_job(key, token, files=files)
            if job['manual'] and job.get('manual_total'):
                seasons, episodes = [], []
            else:
                seasons, episodes = self._gateway.season(job['media_id'], job['season'])
            snapshot = season_snapshot(seasons, episodes, job['season'],
                job.get('manual_total', 0) if job['manual'] else 0, job['manual'])
            check_coverage(files, set(snapshot['required']))
            for item in files:
                if now - item['signature']['mtime_ns'] / 1_000_000_000 < 60:
                    raise Deferred('waiting_complete', '视频刚被修改，等待文件稳定后再转存')
            if not job['manual']:
                observation, ready, message = observe(snapshot, job.get('observation'), now, self._today(), cfg['wait_days'])
                self._update_job(key, token, observation=observation, required_episodes=snapshot['required'])
                if not ready:
                    raise Deferred('waiting_stability', message)
            manifest, targets = [], set()
            for item in files:
                if not active():
                    raise Cancelled()
                self._assert_source(item, source['library_path'])
                preview = self._gateway.preview(item, job['media_id'], job['season'], target, active)
                destination = validate_preview(preview, item, job['season'], target['library_path'])
                if destination in targets:
                    raise RuntimeError(f'多个本地版本被MP命名为同一115目标，请调整命名规则：{destination}')
                targets.add(destination)
                manifest.append(dict(item, target=destination, size=item['signature']['size'], verified=False))
            self._update_job(key, token, manifest=manifest, target_key=directory_key(target),
                             target_config_fingerprint=fingerprint(target), required_episodes=snapshot['required'])
            self._update_job(key, token, state='transferring', message='本季已满足完结条件，开始自动上传',
                             current_total=len(manifest))
            logger.info(f"完结剧集转存115：{job['title']} 第{job['season']}季开始上传{len(manifest)}个视频（原生存储上传，不写整理历史）")
            for index, item in enumerate(manifest):
                if not active():
                    raise Cancelled()
                self._update_job(key, token, state='transferring',
                                 message=f'正在处理第{index + 1}/{len(manifest)}个视频',
                                 current_source=item['source'], current_index=index + 1)
                self._assert_source(item, source['library_path'])
                existing = self._gateway.remote_item(item['target'])
                if existing is not None:
                    if not self._gateway.matches(existing, item['target'], item['size']):
                        raise RuntimeError(f"115存在同名文件但大小不一致或未知，未覆盖：{item['target']}")
                    item['skipped_existing'] = True
                else:
                    self._gateway.copy(item, job['media_id'], job['season'], target, active)
                    if not active():
                        raise Cancelled()
                    self._assert_source(item, source['library_path'])
                self._update_job(key, token, state='verifying', message=f'正在确认第{index + 1}/{len(manifest)}个视频的上传结果')
                remote = self._gateway.remote_item(item['target'])
                if not self._gateway.matches(remote, item['target'], item['size']):
                    raise RuntimeError(f"115文件未完整确认：{item['target']}")
                item.update(verified=True, remote_file_id=value(remote, 'fileid'), verified_at=time.time())
                self._update_job(key, token, manifest=manifest, state='transferring',
                                 message=f'已完成{index + 1}/{len(manifest)}个视频', current_source='')
                logger.info(f"完结剧集转存115：视频{index + 1}/{len(manifest)}已确认上传：{item['target']}")
            self._update_job(key, token, state='completed', message=f'{len(manifest)}个视频已上传至115，本地文件保留',
                             completed_at=time.time(), next_run=0, current_source='',
                             cleanup={'state': 'pending' if job.get('cleanup_requested') else 'disabled',
                                      'message': '等待本季清理' if job.get('cleanup_requested') else '本任务不清理本地文件',
                                      'attempts': 0, 'next_run': 0})
            logger.info(f"完结剧集转存115：{job['title']} 第{job['season']}季{len(manifest)}个视频上传完成")
            if not job.get('cleanup_requested'):
                self._notify(job, cfg, f'转存完成：{len(manifest)}个视频，源文件及本地库均保留')
        except Cancelled:
            return
        except Deferred as exc:
            self._update_job(key, token, state=exc.state, message=str(exc), current_source='',
                             next_run=now + cfg['check_interval_minutes'] * 60)
        except Exception as exc:
            if not active():
                return
            attempts = job.get('attempts', 0) + 1
            paused = attempts > cfg['max_retries']
            self._update_job(key, token, state='paused' if paused else 'failed', attempts=attempts,
                message=str(exc), current_source='', next_run=now + cfg['retry_interval_minutes'] * 60)
            logger.error(f"完结剧集转存115：{job['title']} 第{job['season']}季失败：{exc}")
            if attempts == 1 or paused:
                self._notify(job, cfg, f'转存失败，本地文件保留：{exc}')

    def _process_cleanup(self, job: dict, directories: list[dict], cfg: dict, token: int) -> None:
        """Keep upload success immutable while a separate cleanup journal resumes."""
        if not job.get('cleanup_requested') or job.get('state') != 'completed':
            return
        cleanup = copy.deepcopy(job.get('cleanup') or {'state': 'pending', 'attempts': 0, 'next_run': 0})
        if cleanup['state'] in ('completed', 'paused') or cleanup.get('next_run', 0) > time.time():
            return
        key, active = job['id'], lambda: self._active(token)

        def checkpoint():
            self._update_job(key, token, cleanup=cleanup)

        if not cfg['cleanup_after_upload']:
            cleanup.update(state='pending', message='上传完成；本地清理开关已关闭，暂不清理')
            checkpoint()
            return

        def verify_remote():
            manifest = job.get('manifest') or []
            if not manifest or not all(x.get('verified') for x in manifest):
                raise ValueError('本季视频尚未全部确认，禁止清理')
            for item in manifest:
                if not active():
                    raise Cancelled()
                if not self._gateway.matches(self._gateway.remote_item(item['target']), item['target'], item['size']):
                    raise ValueError('115视频缺失、大小不一致或查询失败，未继续清理本地文件')

        try:
            cleanup.update(state='running', message='上传完成，正在检查本季文件和做种任务')
            checkpoint()
            if cfg['notify_cms']:
                self._gateway.check_cms(self.get_config('CMSNotify'))
            source = self._gateway.source_directory(job['source_key'], directories)
            target = self._gateway.target_directory(cfg.get(f"target_{job['source_key']}") or cfg['target_directory'], directories)
            if directory_key(target) != job.get('target_key') or fingerprint(target) != job.get('target_config_fingerprint'):
                raise ValueError('115目标配置已变化，已暂停本季清理')
            roots = {str(Path(source['library_path']))} | {
                str(Path(d['download_path'])) for d in directories
                if (d.get('storage') or 'local') == 'local' and d.get('download_path')}
            verify_remote()
            if not cleanup.get('plan'):
                histories = self._gateway.histories(job['media_id'])
                cleanup['plan'] = build_plan(job, histories, directories, self._gateway, active)
                checkpoint()
            plan = cleanup['plan']
            if any(item['root'] not in roots for item in plan['files']):
                raise ValueError('本地目录配置已变化，未继续清理')
            cleanup['message'] = '上传完成，正在移除本季做种任务并清理本地文件'
            checkpoint()
            if not plan.get('files_complete'):
                execute_plan(plan, self._gateway, verify_remote, checkpoint, active)
            prune_empty(plan, active)
            cleanup.update(state='completed', message='本季本地媒体、下载源、刮削文件及关联做种任务已清理',
                           completed_at=time.time(), next_run=0)
            checkpoint()
            logger.info(f"完结剧集转存115：{job['title']} 第{job['season']}季清理完成")
            self._notify(job, cfg, '本季上传及本地清理完成')
        except Cancelled:
            return
        except Exception as exc:
            if not active():
                return
            attempts = cleanup.get('attempts', 0) + 1
            cleanup.update(state='paused' if attempts > cfg['max_retries'] else 'failed', attempts=attempts,
                           message=str(exc), next_run=time.time() + cfg['retry_interval_minutes'] * 60)
            checkpoint()
            logger.error(f"完结剧集转存115：{job['title']} 第{job['season']}季上传成功，但清理未完成：{exc}")
            if attempts == 1 or cleanup['state'] == 'paused':
                self._notify(job, cfg, f'上传完成，但本地清理未完成：{exc}')

    def _process_cms(self, job: dict, cfg: dict, token: int) -> None:
        """Notify the existing CMS plugin once per verified season, with retries."""
        with self._state_lock:
            job = copy.deepcopy(self._jobs[job['id']])
        if not cfg['notify_cms'] or job['state'] != 'completed':
            return
        cms = copy.deepcopy(job.get('cms_notify') or {'state': 'pending', 'attempts': 0, 'next_run': 0})
        if cms['state'] in ('sent', 'paused') or cms.get('next_run', 0) > time.time():
            return
        try:
            if not self._active(token):
                raise Cancelled()
            cms_config = self.get_config('CMSNotify')
            self._gateway.check_cms(cms_config)
            if job.get('cleanup_requested') and (job.get('cleanup') or {}).get('state') != 'completed':
                cms.update(state='pending', next_run=0,
                           message='上传已完成；等待本季清理完成后通知CMS，避免云端整理改动核验路径')
                self._update_job(job['id'], token, cms_notify=cms)
                return
            self._gateway.notify_cms(job, cms_config)
            if not self._active(token):
                raise Cancelled()
            cms.update(state='sent', sent_at=time.time(), next_run=0,
                       message='整季上传完成已交给CMS通知V3；由其等待1–2分钟后按原配置通知CMS')
            self._update_job(job['id'], token, cms_notify=cms)
            logger.info(f"完结剧集转存115：{job['title']} 第{job['season']}季已交给CMS通知V3")
        except Cancelled:
            return
        except Exception as exc:
            if not self._active(token):
                return
            attempts = cms.get('attempts', 0) + 1
            cms.update(state='paused' if attempts > cfg['max_retries'] else 'failed', attempts=attempts,
                       next_run=time.time() + cfg['retry_interval_minutes'] * 60, message=str(exc))
            self._update_job(job['id'], token, cms_notify=cms)
            logger.error(f"完结剧集转存115：{job['title']} 上传成功，但CMS联动未完成：{exc}")
            if attempts == 1 or cms['state'] == 'paused':
                self._notify(job, cfg, f'上传完成，但CMS联动失败：{exc}')

    @staticmethod
    def _assert_source(item: dict, root: str) -> None:
        """Abort on path escape, removed files, replacements, or concurrent writes."""
        actual = local_file(item['source'], root)
        if str(actual) != item['resolved_source'] or file_signature(actual) != item['signature']:
            raise RuntimeError(f"源文件发生变化，已停止本次转存：{item['source']}")

    def _notify(self, job: dict, cfg: dict, message: str) -> None:
        """Route through MP notification settings without affecting transfer success."""
        if not cfg['notify']:
            return
        try:
            self.post_message(mtype=MessageType.Plugin,
                              title=f"完结剧集转存115：{job['title']} 第{job['season']}季", text=message)
        except Exception as exc:
            logger.warning(f'完结剧集转存115：通知发送失败：{exc}')

    def get_form(self) -> tuple[list[dict], dict]:
        """Render host directory selectors and manual admission controls."""
        try:
            directories = self._gateway.directories()
            error = self._error
        except Exception as exc:
            directories, error = [], f'读取MP目录管理失败：{exc}'
        with self._state_lock:
            jobs = copy.deepcopy(list(self._jobs.values()))
        return form(directories, jobs, error)

    def get_page(self) -> list[dict]:
        """Render a detached status and manifest report with state-scoped actions."""
        with self._state_lock:
            return page(copy.deepcopy(list(self._jobs.values())), self._error,
                        copy.deepcopy(list(self._events.values())),
                        plugin_id=self.__class__.__name__, enabled=self._enabled)
