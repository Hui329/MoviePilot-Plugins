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
from .cleanup import StrmPending, build_plan, execute_plan, prune_empty, verify_strm_season
from .logic import (
    BUSY_STATES, Cancelled, Deferred, card_actions, card_revision, continuous_total, check_coverage, collect_files, directory_key,
    cleanup_choice, cleanup_allowed, file_signature, fingerprint, job_key, local_file, observe, plain,
    season_snapshot, validate_preview, value, transfer_season, library_empty_for_season, poster_url,
)
from .ui import DEFAULTS, form, page


class Completed115Transfer(_PluginBase):
    """Persistent per-season tasks, with conservative automatic admission and manual override."""

    plugin_name = '完结剧集转存115'
    plugin_desc = '同步当前及新增电视剧订阅，按季判断完结后仅上传视频至115；删除订阅停止跟踪，支持按季清理及CMS联动。'
    plugin_icon = 'https://raw.githubusercontent.com/jxxghp/MoviePilot-Frontend/v3/src/assets/images/misc/u115.png'
    plugin_version = '0.7.3'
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
        self._archives: list[dict] = []
        self._events: dict[str, dict] = {}
        self._subscriptions: dict[str, dict] = {}
        self._subscription_revision = 0
        self._config: dict = dict(DEFAULTS)
        self._scan_requested = False
        self._scan_revision = 0
        self._error = ''
        self._gateway = MoviePilotGateway()
        self._page_feedback = None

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
        operation = result.get('operation') or 'none'
        if operation not in ('none', 'onlyonce', 'retry_failed', 'manual_push', 'manual_confirm', 'manual_stop'):
            raise ValueError('无法识别所选的一次性操作，请重新选择')
        if operation != 'none':
            result[operation] = True
        result['operation'] = 'none'
        if not result.get('manual_confirm'):
            result['manual_total'] = 0
        for key in ('enabled', 'watch_subscriptions',
                    'notify', 'onlyonce', 'retry_failed', 'manual_confirm', 'manual_push', 'manual_stop',
                    'auto_archive_empty', 'enable_fallback_metadata', 'cleanup_after_upload', 'notify_cms'):
            if not isinstance(result[key], bool):
                raise ValueError(f'{key}必须为布尔值，请重新保存插件配置')
        for key, lower, upper in (
            ('wait_days', 0, 30), ('quiet_days', 0, 90), ('check_interval_minutes', 5, 10080),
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
        strm_raw = result.get('strm_directory', '')
        if not isinstance(strm_raw, str):
            raise ValueError('本地 STRM 目录必须为文本路径')
        strm_dir = strm_raw.strip()
        if strm_dir:
            strm_path = Path(strm_dir)
            if not strm_path.is_absolute() or '..' in strm_path.parts or strm_path == Path(strm_path.anchor):
                raise ValueError('本地 STRM 目录必须为有效的绝对路径')
            strm_dir = str(strm_path)
        result['strm_directory'] = strm_dir
        return result

    def init_plugin(self, config: dict | None = None) -> None:
        """Reload safely, recover unfinished tasks, and enqueue one host-managed tick."""
        self.stop_service()
        self._page_feedback = None
        self._error = ''
        try:
            normalized = self._normalize_config(config)
            state = self.get_data('state') or {'schema_version': 1}
            if not isinstance(state, dict) or state.get('schema_version', 1) != 1:
                raise ValueError('任务数据格式或版本不受支持，已停止运行并保留原数据')
            with self._state_lock:
                self._config = normalized
                self._jobs = copy.deepcopy(state.get('jobs', {}))
                self._archives = copy.deepcopy(state.get('archives', []))
                self._events = copy.deepcopy(state.get('events', {}))
                self._subscriptions = copy.deepcopy(state.get('subscriptions', {}))
                self._subscription_revision += 1
                if not isinstance(self._archives, list) or not all(isinstance(x, dict) for x in self._archives):
                    raise ValueError('订阅历史格式错误，已停止并保留原数据')
                if not all(isinstance(x, dict) for x in (self._jobs, self._events, self._subscriptions)):
                    raise ValueError('任务记录损坏，已停止并保留原数据')
                if 'subscriptions' not in state:
                    self._migrate_subscriptions()
                self._scan_requested = bool(state.get('scan_requested', False))
                self._scan_revision = int(state.get('scan_revision', 0))
                # v0.6 stored a snapshot at enrollment. It was never an explicit season choice.
                for record in self._subscriptions.values():
                    record.pop('cleanup_requested', None)
                for job in self._jobs.values():
                    if (job.get('origin') == 'subscribe' and not job.get('tracking_stopped')
                            and job['state'] not in ('completed', 'cancelled')):
                        job['cleanup_requested'] = cleanup_choice(job, normalized)
                    if job.get('cleanup', {}).get('state') == 'running':
                        job['cleanup'].update(state='pending', next_run=0, message='正在恢复本季清理')
                    if job.get('origin') == 'history':
                        job.update(state='paused', next_run=0,
                                   message='全库历史扫描任务已停用；仅跟踪电视剧订阅')
                    elif job['state'] in BUSY_STATES or job['state'] == 'simulated':
                        job.update(state='pending', message='正在恢复任务，检查完结条件后自动上传',
                                   next_run=0, current_source='')
            actions = {key: normalized.get(key) for key in ('onlyonce', 'retry_failed', 'manual_confirm', 'manual_push', 'manual_stop')}
            selected_job, selected_total = normalized['manual_job'], normalized['manual_total']
            normalized.update(manual_job='', manual_total=0, onlyonce=False, retry_failed=False, manual_confirm=False, manual_push=False, manual_stop=False)
            if (selected_job or any(actions.values())
                    or any(key in (config or {}) for key in ('dry_run', 'include_sidecar'))):
                saved = self.update_config(normalized)
                if any(actions.values()) and not saved:
                    raise ValueError('一次性操作未能复位，本次不执行，请检查配置保存状态')
            if not normalized['enabled']:
                return
            self._gateway.check_contracts()
            directories = self._gateway.directories()
            if not normalized['source_directories']:
                raise ValueError('请先选择订阅电视剧所在的本地媒体库')
            for key in normalized['source_directories']:
                self._gateway.source_directory(key, directories)
                self._gateway.target_directory(normalized.get(f'target_{key}') or normalized['target_directory'], directories)
            if normalized['strm_directory']:
                strm_path = Path(normalized['strm_directory'])
                if not strm_path.exists() or not strm_path.is_dir() or strm_path.is_symlink():
                    raise ValueError(f"本地 STRM 目录不存在或不可访问：{normalized['strm_directory']}")
            self._enabled = True
            if sum(actions.values()) > 1:
                self._error = '每次保存只能执行一项操作，请重新选择'
            elif any(actions.values()) and not normalized['watch_subscriptions'] and not actions['manual_stop']:
                self._error = '任务处理已暂停，本次操作未执行，请开启订阅同步后重试'
            elif actions['onlyonce']:
                self._scan_requested = True
                self._scan_revision += 1
            elif actions['retry_failed']:
                self._reset_failed()
            elif actions['manual_stop'] or actions['manual_push'] or actions['manual_confirm']:
                response = (self._stop_job(selected_job) if actions['manual_stop'] else
                            self._confirm(selected_job, selected_total, push_current=actions['manual_push']))
                if not response['success']:
                    self._error = response['message']
            self._persist()
            if not self._error and normalized['watch_subscriptions']:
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
                'schema_version': 1, 'jobs': copy.deepcopy(self._jobs), 'archives': copy.deepcopy(self._archives),
                'events': copy.deepcopy(self._events), 'scan_requested': self._scan_requested,
                'scan_revision': self._scan_revision,
                'subscriptions': copy.deepcopy(self._subscriptions),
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
        """Synchronize current subscriptions and advance their per-season jobs."""
        if not self._enabled or not self._config['watch_subscriptions']:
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
                    ('/quick', self.api_quick, 'POST', '订阅卡片快捷操作'),
                    ('/scan', self.api_scan, 'POST', '同步电视剧订阅并检查完结'),
                    ('/confirm', self.api_confirm, 'POST', '手动确认一季完结或直接推送当前本地视频'),
                    ('/stop', self.api_stop, 'POST', '手动停止跟踪任务'),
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
                    'archives': copy.deepcopy(self._archives),
                    'pending_subscriptions': copy.deepcopy(list(self._events.values())),
                    'subscriptions': copy.deepcopy(list(self._subscriptions.values())),
                    'enabled': self._enabled, 'error': self._error})

    def api_quick(self, payload: dict) -> dict:
        """Native PageRender sends static POST params and refetches the report on success."""
        response = self._dispatch_quick(payload)
        with self._state_lock:
            self._page_feedback = (None if payload.get('action') == 'refresh' else
                                   (time.time(), response['message'], response['success']))
        return response

    def _dispatch_quick(self, payload: dict) -> dict:
        if not self._enabled:
            return self._response(False, '插件未启用')
        action = payload.get('action')
        if action == 'refresh':
            return self._response(True, '已刷新')
        if action == 'sync':
            response = self.api_scan()
        else:
            if not self._run_lock.acquire(blocking=False):
                return self._response(False, '正在检查或转存，请稍后刷新再试')
            try:
                with self._state_lock:
                    key = payload.get('job_id')
                    job = self._jobs.get(key) if isinstance(key, str) else None
                    if (not self._enabled or not job or not isinstance(action, str)
                            or action not in card_actions(job, self._config) or not self._has_tracking(job)
                            or payload.get('revision') != card_revision(job, self._config)):
                        return self._response(False, '任务或配置已变化，请刷新后重试')
                    if action != 'check' and payload.get('confirm') is not True:
                        return self._response(False, '请确认本次操作')
                    if action in ('cleanup_on', 'cleanup_off', 'cleanup_default'):
                        override = {'cleanup_on': True, 'cleanup_off': False, 'cleanup_default': None}[action]
                        requested = cleanup_choice(dict(job, cleanup_override=override), self._config)
                        self._update_job(key, self._generation, cleanup_override=override, cleanup_requested=requested)
                        mode = '跟随全局' if override is None else '单独设置'
                        response = self._response(True, mode + ('，上传后清理' if requested else '，保留本地'))
                    elif action == 'cleanup_now':
                        msg = ('等待核验本地 STRM 和本季本地文件' if self._config.get('strm_directory')
                               else '等待重新核验 115 和本季本地文件')
                        self._update_job(key, self._generation, cleanup_requested=True,
                                         cleanup={'state': 'pending', 'manual': True, 'attempts': 0,
                                                  'next_run': 0, 'message': msg})
                        self._schedule()
                        response = self._response(True, '已安排补清理，核验通过后才会移除文件和做种任务')
                    elif action == 'stop':
                        response = self._stop_job(key)
                    elif action == 'retry':
                        response = self.api_retry({'job_id': key})
                    elif action in ('push', 'confirm', 'correct'):
                        total = continuous_total(job) if action == 'correct' else 0
                        if action == 'correct' and (not total or payload.get('total') != total):
                            return self._response(False, '本地集数已变化，请刷新后重试')
                        response = self.api_confirm({'job_id': key, 'confirm': True,
                                                     'push_current': action == 'push', 'total_episodes': total})
                    elif action == 'check' and job['state'] == 'completed':
                        cleanup = copy.deepcopy(job.get('cleanup') or {})
                        cleanup.update(next_run=0, message='等待重新检查本地 STRM')
                        self._update_job(key, self._generation, cleanup=cleanup)
                        self._schedule()
                        response = self._response(True, '已安排重新检查本地 STRM')
                    else:
                        changes = {}
                        if action == 'automatic':
                            changes.update(manual=False, manual_total=0, manual_push=False, observation={})
                        if job['state'] == 'archived':
                            changes.update(empty_since=None)
                        self._update_job(key, self._generation, state='pending', next_run=0,
                                         message='等待重新检查本季', **changes)
                        self._schedule()
                        response = self._response(True, '已安排本季检查' if action == 'check' else '已恢复自动判断')
                    if response['success']:
                        response['message'] = f"{job['title']} · 第{job['season']}季　{response['message']}"
            finally:
                self._run_lock.release()
        return response

    def api_scan(self) -> dict:
        """Wake pending subscription candidates without scanning unrelated history."""
        if not self._config['watch_subscriptions']:
            return self._response(False, '订阅同步与任务处理已暂停')
        if not self._enabled:
            return self._response(False, self._error or '请先启用插件并选择目录')
        with self._state_lock:
            self._scan_requested = True
            self._scan_revision += 1
            self._persist()
        scheduled = self._schedule()
        return self._response(True, '已保存订阅检查请求', {'scheduled': scheduled})

    def _confirm(self, job_id: str, total: int, push_current: bool = False) -> dict:
        """Allow a human to waive admission delay (or coverage when pushing current local files)."""
        if not self._config['watch_subscriptions']:
            return self._response(False, '订阅同步与任务处理已暂停')
        with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                return self._response(False, '请选择正在跟踪的电视剧订阅任务')
            if job.get('origin') != 'subscribe':
                return self._response(False, '此任务不属于电视剧订阅，不能确认或处理')
            if job.get('tracking_stopped'):
                return self._response(False, '订阅已移除，已停止跟踪，不能确认或重试')
            if job['state'] in BUSY_STATES:
                return self._response(False, '任务正在处理，请结束后再操作')
            if job['state'] == 'completed' and not push_current:
                return self._response(False, '本季已经上传完成，无需再确认；如需补传请使用“直接推送当前本地视频”，清理失败请使用重试')
            if job['source_key'] not in self._config['source_directories']:
                return self._response(False, '此任务的本地库不在当前选择范围')
            updates = dict(
                manual=True, manual_total=0 if push_current else total, manual_push=push_current,
                state='pending', attempts=0, next_run=0, updated_at=time.time(),
                message='用户已触发手动推送当前本地视频，准备检查并上传' if push_current
                else '用户已确认本季完结，准备按清单检查',
            )
            if push_current and job['state'] == 'completed':
                if (job.get('cleanup') or {}).get('state') not in (None, 'disabled', 'completed'):
                    return self._response(False, '请先处理本季未结束的清理任务')
                # Re-pushing an already retained season must not silently enroll old files.
                updates.update(cleanup_override=False, cleanup_requested=False)
                updates['cms_notify'] = {'state': 'pending', 'attempts': 0, 'next_run': 0,
                                         'message': '等待手动补传完成后通知CMS'}
            job.update(updates, empty_since=None)
            self._persist()
        return self._response(True, '已触发手动推送，检查当前本地视频后自动上传' if push_current
                              else '已确认，文件检查通过后自动上传', {'job_id': job_id})

    def api_confirm(self, payload: dict) -> dict:
        """Require explicit confirmation and validate the optional human episode count."""
        if not self._enabled:
            return self._response(False, '插件未启用')
        if payload.get('confirm') is not True:
            return self._response(False, '需要显式传入confirm=true')
        push_current = payload.get('push_current', False)
        if not isinstance(push_current, bool):
            return self._response(False, 'push_current必须为布尔值')
        total = 0
        if not push_current:
            try:
                raw = payload.get('total_episodes', 0)
                total = int(raw)
                if isinstance(raw, bool) or str(total) != str(raw) or not 0 <= total <= 1000:
                    raise ValueError()
            except (TypeError, ValueError):
                return self._response(False, '总集数必须为0至1000的整数')
        response = self._confirm(str(payload.get('job_id') or ''), total, push_current=push_current)
        if response['success']:
            self._schedule()
        return response

    def _stop_job(self, job_id: str) -> dict:
        """Stop tracking a season manually (useful for completed subscriptions handled outside the plugin)."""
        with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                return self._response(False, '请选择正在跟踪的电视剧订阅任务')
            if job.get('origin') != 'subscribe':
                return self._response(False, '此任务不属于电视剧订阅，无需停止跟踪')
            if job.get('tracking_stopped'):
                return self._response(False, '该任务已停止跟踪')
            if job['state'] in BUSY_STATES:
                return self._response(False, '任务正在处理，请结束后再操作')
            siblings = [other for other in self._jobs.values()
                        if other.get('origin') == 'subscribe' and not other.get('tracking_stopped')
                        and other['media_id'] == job['media_id'] and other['season'] == job['season']]
            if any(other['state'] in BUSY_STATES or (other.get('cleanup') or {}).get('state') == 'running'
                   for other in siblings):
                return self._response(False, '本季仍有任务正在处理，请稍后再试')
            self._subscription_revision += 1
            for record in self._subscriptions.values():
                if record.get('media_id') == job['media_id'] and record.get('season') == job['season']:
                    record['status'] = 'deleted'
            for key, event in list(self._events.items()):
                if event.get('media_id') == job['media_id'] and event.get('season') == job['season']:
                    self._events.pop(key, None)
            for other in siblings:
                other.update(tracking_stopped=True, tracking_message='用户手动停止跟踪',
                             current_source='', next_run=0, updated_at=time.time())
                if other['state'] != 'completed':
                    other.update(state='cancelled', message='用户手动停止跟踪')
            self._persist()
        return self._response(True, '已停止跟踪该任务', {'job_id': job_id})

    def api_stop(self, payload: dict) -> dict:
        """Manually stop tracking one subscription season."""
        if not self._enabled:
            return self._response(False, '插件未启用')
        if payload.get('confirm') is not True:
            return self._response(False, '需要显式传入confirm=true')
        return self._stop_job(str(payload.get('job_id') or ''))

    def _reset_failed(self, job_id: str | None = None) -> int:
        """Reset only failed/paused jobs; never overwrite a live worker's job."""
        reset_ids = set()
        with self._state_lock:
            for job in self._jobs.values():
                if job.get('tracking_stopped'):
                    continue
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
        if not self._config['watch_subscriptions']:
            return self._response(False, '订阅同步与任务处理已暂停')
        if not self._enabled:
            return self._response(False, '插件未启用')
        count = self._reset_failed(str(payload.get('job_id') or '') or None)
        self._schedule()
        return self._response(True, f'已重置{count}个失败任务', {'reset': count})

    @staticmethod
    def _subscription_record(info, subscribe_id=None) -> dict | None:
        """Retain only the fields required for scope, identity and UI reporting."""
        identity = MoviePilotGateway.identity(info)
        season = value(info, 'season')
        if (not identity or plain(value(info, 'type')) not in ('电视剧', 'tv')
                or not isinstance(season, int) or isinstance(season, bool) or season <= 0):
            return None
        sid = subscribe_id if subscribe_id is not None else value(info, 'id')
        if sid is not None and (isinstance(sid, bool) or not str(sid).isdigit() or int(sid) <= 0):
            return None
        return {'subscribe_id': int(sid) if sid is not None else None, 'media_id': identity[1],
                'season': season, 'poster': poster_url(value(info, 'poster')),
                'title': value(info, 'name') or identity[1], 'date': value(info, 'date')}

    @staticmethod
    def _same_subscription(left: dict, right: dict) -> bool:
        return (left.get('media_id') == right.get('media_id') and left.get('season') == right.get('season')
                and (not left.get('date') or not right.get('date') or left['date'] == right['date']))

    @staticmethod
    def _subscription_key(record: dict) -> str:
        sid = record.get('subscribe_id')
        return str(sid) if sid is not None else f"legacy:{record['media_id']}:{record['season']}"

    def _remember_subscription(self, record: dict, status: str) -> None:
        """Called under the state lock; keep cleanup policy on each source/season job."""
        key = self._subscription_key(record)
        old = self._subscriptions.get(key, {})
        same = self._same_subscription(old, record)
        # A delayed/replayed completion event must not undo an explicit deletion.
        if old.get('status') == 'deleted' and (same or not old.get('media_id')):
            return
        if same:
            record = dict(old, **record)
            record['poster'] = record.get('poster') or old.get('poster', '')
        else:
            record = dict(record, created_at=time.time())
        record['status'] = status
        self._subscriptions[key] = record
        if record.get('subscribe_id') is not None:
            self._subscriptions.pop(f"legacy:{record['media_id']}:{record['season']}", None)

    def _migrate_subscriptions(self) -> None:
        """Old subscription jobs came from completion events; preserve that evidence."""
        for event in self._events.values():
            record = dict(event, status='completed')
            self._subscriptions[self._subscription_key(record)] = record
        for job in self._jobs.values():
            if job.get('origin') != 'subscribe':
                continue
            if not any(self._same_subscription(x, job) for x in self._subscriptions.values()):
                record = {k: job.get(k) for k in ('media_id', 'season', 'title', 'created_at')}
                record.update(subscribe_id=None, status='completed')
                self._subscriptions[self._subscription_key(record)] = record

    def _has_tracking(self, job: dict) -> bool:
        """Any current or normally completed subscription admits this exact season."""
        return any(x.get('status') in ('active', 'completed') and x.get('media_id') == job['media_id']
                   and x.get('season') == job['season'] for x in self._subscriptions.values())

    def _job_active(self, job_id: str, token: int) -> bool:
        with self._state_lock:
            job = self._jobs[job_id]
            return self._active(token) and not job.get('tracking_stopped') and self._has_tracking(job)

    def _stop_untracked(self, token: int) -> None:
        """Stop future effects, preserving uploaded files and completed outcomes."""
        for job in self._jobs.values():
            if job.get('origin') != 'subscribe' or self._has_tracking(job) or job.get('tracking_stopped'):
                continue
            job.update(tracking_stopped=True, tracking_message='订阅已移除，已停止跟踪',
                       updated_at=time.time(), current_source='', next_run=0)
            if job['state'] != 'completed':
                job.update(state='cancelled', message='订阅已移除，已停止跟踪')
        for key, event in list(self._events.items()):
            if not self._has_tracking(event):
                self._events.pop(key, None)
        self._persist(token)

    def _sync_subscriptions(self, token: int) -> None:
        """Apply a complete authoritative snapshot; failed reads never imply deletion."""
        with self._state_lock:
            revision = self._subscription_revision
            previous = copy.deepcopy(self._subscriptions)
        current = {}
        for info in self._gateway.subscriptions():
            record = self._subscription_record(info)
            if record and record['subscribe_id'] is not None:
                current[self._subscription_key(record)] = record
        recovered = {}
        for key, old in previous.items():
            if old.get('status') != 'active' or key in current or old.get('subscribe_id') is None:
                continue
            history = self._gateway.completed_subscription(old['subscribe_id'])
            record = self._subscription_record(history, old['subscribe_id']) if history else None
            if record and self._same_subscription(record, old):
                recovered[key] = record
        with self._state_lock:
            if not self._active(token) or self._subscription_revision != revision:
                # An event arrived while reading: its newer cancellation/completion wins.
                raise Cancelled()
            for key, record in current.items():
                self._remember_subscription(record, 'active')
            for key, record in recovered.items():
                self._remember_subscription(record, 'completed')
            for key, record in self._subscriptions.items():
                if record.get('status') == 'active' and key not in current:
                    record['status'] = 'missing'
            self._stop_untracked(token)
            self._error = ''

    @eventmanager.register([EventType.SubscribeAdded, EventType.SubscribeModified])
    def on_subscribe_changed(self, event: Event) -> None:
        """Wake an authoritative resync; immediately invalidate a changed identity."""
        if not self._enabled or not self._config['watch_subscriptions']:
            return
        data = event.event_data or {}
        info = value(data, 'subscribe_info', {}) or {}
        record = self._subscription_record(info, value(data, 'subscribe_id'))
        with self._state_lock:
            self._subscription_revision += 1
            if record and str(record['subscribe_id']) in self._subscriptions:
                self._remember_subscription(record, 'active')
                self._stop_untracked(self._generation)
            elif info and str(value(data, 'subscribe_id')) in self._subscriptions:
                self._subscriptions[str(value(data, 'subscribe_id'))]['status'] = 'missing'
                self._stop_untracked(self._generation)
        self._schedule()

    @eventmanager.register(EventType.SubscribeDeleted)
    def on_subscribe_deleted(self, event: Event) -> None:
        """An explicit deletion cancels tracking even while a file is uploading."""
        if not self._enabled:
            return
        data = event.event_data or {}
        sid = value(data, 'subscribe_id')
        if isinstance(sid, bool) or not str(sid or '').isdigit():
            return
        key = str(int(sid))
        with self._state_lock:
            self._subscription_revision += 1
            old = self._subscriptions.get(key, {})
            record = self._subscription_record(value(data, 'subscribe_info', {}) or {}, sid) or old
            if old.get('media_id') and record.get('media_id') and not self._same_subscription(old, record):
                self._schedule()
                return
            # Keep a tombstone even when add/delete both occur between two polls.
            self._subscriptions[key] = {**old, **record, 'status': 'deleted'}
            if record.get('media_id'):
                self._subscriptions.pop(f"legacy:{record['media_id']}:{record['season']}", None)
            self._stop_untracked(self._generation)
        self._schedule()

    @eventmanager.register(EventType.SubscribeComplete)
    def on_subscribe_complete(self, event: Event) -> None:
        """Normal completion keeps the season admitted after MP removes its row."""
        if not self._enabled or not self._config['watch_subscriptions']:
            return
        data = event.event_data or {}
        info = value(data, 'subscribe_info', {}) or {}
        record = self._subscription_record(info, value(data, 'subscribe_id'))
        if not record:
            return
        with self._state_lock:
            self._subscription_revision += 1
            self._remember_subscription(record, 'completed')
            key = self._subscription_key(record)
            if self._subscriptions.get(key, {}).get('status') == 'completed':
                event_id = f"themoviedb:{record['media_id']}:{record['season']}"
                self._events.setdefault(event_id, copy.deepcopy(self._subscriptions[key]))
            self._persist(self._generation)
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
        if (not value(transfer, 'success') or value(destination, 'storage') != 'local'
                or value(source, 'storage') != 'local'):
            return  # Ignore our own u115 uploads; don't create per-episode upload loops.
        identity = self._gateway.identity(value(data, 'mediainfo', {}))
        season = transfer_season(data)
        if not identity or not season or not self._config['watch_subscriptions']:
            return
        with self._state_lock:
            if not self._has_tracking({'media_id': identity[1], 'season': season}):
                return
            for job in self._jobs.values():
                if (job.get('origin') != 'subscribe' or job['media_id'] != identity[1]
                        or job['season'] != season or job.get('tracking_stopped')):
                    continue
                if job['state'] in ('pending', 'waiting_metadata', 'waiting_complete', 'waiting_stability', 'archived'):
                    job.update(next_run=0, empty_since=None)
                    if job['state'] == 'archived':
                        job.update(state='pending', message='本季有新入库，重新检查')
            self._persist(self._generation)
        self._schedule()

    @staticmethod
    def _new_job(key: str, media_id: str, season: int, source_key: str, title: str, origin: str,
                 cleanup_requested: bool) -> dict:
        return {'id': key, 'media_source': 'themoviedb', 'media_id': media_id,
                'season': season, 'source_key': source_key, 'title': title or media_id, 'origin': origin,
                'state': 'pending', 'message': '待检查', 'manual': False, 'manual_total': 0, 'manual_push': False,
                'attempts': 0, 'next_run': 0, 'created_at': time.time(), 'updated_at': time.time(),
                'files': [], 'manifest': [], 'observation': {}, 'cleanup_requested': cleanup_requested}

    def _enqueue(self, media_id: str, season: int, source_key: str, title: str, origin: str, token: int,
                 cleanup_requested: bool = False) -> str:
        """Persist one idempotent task per standard TMDB season and source library."""
        key = job_key(media_id, season, source_key)
        with self._state_lock:
            if not self._active(token) or not self._has_tracking({'media_id': media_id, 'season': season}):
                raise Cancelled()
            if key not in self._jobs:
                self._jobs[key] = self._new_job(key, media_id, season, source_key, title, origin, cleanup_requested)
                self._persist(token)
            elif origin == 'subscribe' and (self._jobs[key].get('origin') != 'subscribe'
                                            or self._jobs[key].get('tracking_stopped')
                                            or self._jobs[key]['state'] == 'cancelled'):
                # Keep the terminated enrollment read-only. Never resume an old cleanup
                # plan, manual override or CMS notification on a new subscription.
                previous = self._jobs[key]
                if previous.get('origin') == 'subscribe':
                    self._archives.append(copy.deepcopy(previous))
                previous.clear()
                previous.update(self._new_job(key, media_id, season, source_key, title, origin, cleanup_requested))
                self._persist(token)
        return key

    def _update_job(self, job_id: str, token: int, **changes) -> dict:
        """Commit a worker transition without letting a stopped generation overwrite state."""
        with self._state_lock:
            if not self._active(token):
                raise Cancelled()
            current = self._jobs[job_id]
            if current.get('tracking_stopped'):
                raise Cancelled()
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

    def _sync_posters(self, token: int) -> None:
        """Use local MP data only. Artwork never admits, wakes or reorders an upload."""
        now = time.time()
        with self._state_lock:
            artwork = {}
            for sub in self._subscriptions.values():
                if sub.get('poster') and sub.get('status') in ('active', 'completed'):
                    key = (sub['media_id'], sub['season'])
                    if key not in artwork or sub['status'] == 'active':
                        artwork[key] = sub['poster']
            pending = []
            for job in list(self._jobs.values()) + self._archives:
                if job.get('origin') != 'subscribe' or not job.get('media_id') or not job.get('season'):
                    continue
                key = (job['media_id'], job['season'])
                if not job.get('tracking_stopped') and artwork.get(key):
                    job['poster'] = artwork[key]
                elif not job.get('poster') and job.get('poster_retry_at', 0) <= now:
                    pending.append((job, key))
        lookup = getattr(self._gateway, 'history_poster', None)
        if not lookup:
            return
        found = {}
        for job, key in pending:
            if not self._active(token):
                raise Cancelled()
            if key not in found:
                if len(found) >= 20:
                    break
                try:
                    found[key] = poster_url(lookup(*key))
                except Exception as exc:
                    logger.debug(f'订阅海报暂不可用：{type(exc).__name__}')
                    found[key] = ''
            with self._state_lock:
                if not job.get('poster') and self._active(token):
                    if found[key]:
                        job['poster'] = found[key]
                    else:
                        job['poster_retry_at'] = now + 86400

    def run_cycle(self) -> None:
        """Synchronize subscriptions before doing any scoped queries or effects."""
        if not self._enabled or not self._run_lock.acquire(blocking=False):
            return
        token = self._generation
        cfg = copy.deepcopy(self._config)
        try:
            if not cfg['watch_subscriptions']:
                return
            self._sync_subscriptions(token)
            directories = self._gateway.directories()
            history_cache: dict[str, list[dict]] = {}
            with self._state_lock:
                scan_requested = self._scan_requested
                scan_revision = self._scan_revision
                subscriptions = copy.deepcopy(list(self._subscriptions.values()))
                pending_events = copy.deepcopy(self._events)
            for subscription in subscriptions:
                if subscription.get('status') not in ('active', 'completed'):
                    continue
                for source_key in cfg['source_directories']:
                    self._enqueue(subscription['media_id'], subscription['season'], source_key,
                                  subscription['title'], 'subscribe', token,
                                  cfg['cleanup_after_upload'])
            self._sync_posters(token)
            with self._state_lock:
                for event_id, event in pending_events.items():
                    if self._events.get(event_id) == event:
                        self._events.pop(event_id, None)
                if scan_requested and self._scan_revision == scan_revision:
                    self._scan_requested = False
                self._persist(token)
            with self._state_lock:
                keys = list(self._jobs)
            active_seasons = {(x['media_id'], x['season']) for x in subscriptions if x.get('status') == 'active'}
            for key in keys:
                if not self._active(token):
                    raise Cancelled()
                with self._state_lock:
                    job = copy.deepcopy(self._jobs[key])
                if (job.get('origin') != 'subscribe' or job['source_key'] not in cfg['source_directories']
                        or job['state'] in ('paused', 'cancelled') or not self._job_active(key, token)):
                    continue
                if job['state'] == 'completed':
                    if cfg.get('strm_directory'):
                        self._process_cms(job, cfg, token)
                        self._process_cleanup(job, directories, cfg, token, force=scan_requested)
                    else:
                        self._process_cleanup(job, directories, cfg, token, force=scan_requested)
                        self._process_cms(job, cfg, token)
                    continue
                if job['state'] == 'archived':
                    if (cfg['auto_archive_empty'] and not scan_requested
                            and (job['media_id'], job['season']) not in active_seasons):
                        continue
                    job = self._update_job(key, token, state='pending', empty_since=None,
                                           message='重新检查本季本地视频', next_run=0)
                force_check = scan_requested and job['state'] in (
                    'waiting_metadata', 'waiting_stability', 'waiting_complete')
                if not force_check and job.get('next_run', 0) > time.time():
                    continue
                if job['media_id'] not in history_cache:
                    history_cache[job['media_id']] = self._gateway.histories(job['media_id'])
                self._process(job, history_cache[job['media_id']], directories, cfg, token)
                with self._state_lock:
                    finished = copy.deepcopy(self._jobs[key])
                if finished['state'] == 'completed':
                    if cfg.get('strm_directory'):
                        self._process_cms(finished, cfg, token)
                        self._process_cleanup(finished, directories, cfg, token, force=scan_requested)
                    else:
                        self._process_cleanup(finished, directories, cfg, token, force=scan_requested)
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
        active = lambda: self._job_active(key, token)
        try:
            self._update_job(key, token, state='checking', message='正在判断本季是否完结及本地集数是否齐全',
                             current_source='')
            source = self._gateway.source_directory(job['source_key'], directories)
            target = self._gateway.target_directory(cfg.get(f"target_{job['source_key']}") or cfg['target_directory'], directories)
            relevant = [h for h in histories if self._gateway.identity(h) == ('themoviedb', job['media_id'])]
            files = collect_files(relevant, job['season'], source['library_path'])
            self._update_job(key, token, files=files, required_episodes=[])
            if (not files and cfg['auto_archive_empty'] and not job.get('manual')
                    and not job.get('manifest') and not job.get('attempts')
                    and library_empty_for_season(relevant, job['season'], source['library_path'])):
                with self._state_lock:
                    statuses = {x['status'] for x in self._subscriptions.values()
                                if x.get('media_id') == job['media_id'] and x.get('season') == job['season']}
                    if 'completed' in statuses and 'active' not in statuses:
                        since = self._jobs[key].get('empty_since') or now
                        if now - since >= 86400:
                            self._update_job(key, token, state='archived', next_run=0, observation={},
                                             message='MP 订阅已完成，间隔至少 24 小时复查仍无本地视频，未核验 115')
                            return
                        self._update_job(key, token, empty_since=since, observation={})
                        raise Deferred('waiting_complete', '订阅已完成，等待本地整理，24 小时后复查是否归档')
            if job.get('empty_since'):
                self._update_job(key, token, empty_since=None)
            if job.get('manual_push'):
                if not files:
                    self._update_job(key, token, manual=False, manual_push=False, manual_total=0)
                    raise Deferred('waiting_complete', '当前无可推送视频，本次补推已取消，后续按正常完结条件检查')
                required_episodes = sorted({e for item in files for e in item['episodes']})
                snapshot = None
            else:
                if job['manual'] and job.get('manual_total'):
                    seasons, episodes = [], []
                    snapshot = season_snapshot(seasons, episodes, job['season'], job.get('manual_total', 0), True)
                else:
                    seasons, episodes = self._gateway.season(job['media_id'], job['season'])
                    try:
                        snapshot = season_snapshot(
                            seasons, episodes, job['season'], 0, job['manual'],
                            allow_missing_dates=bool(cfg.get('quiet_days', 0)),
                        )
                    except Deferred as exc:
                        if exc.state != 'waiting_metadata' or not cfg.get('enable_fallback_metadata', True):
                            raise
                        fallback = getattr(self._gateway, 'fallback_season', lambda *a: None)(
                            job['title'], job['season'], job['media_id']
                        )
                        if not fallback or not fallback.get('required'):
                            raise
                        if not fallback.get('dates') and not cfg.get('quiet_days', 0):
                            raise
                        snapshot = fallback
                self._update_job(key, token, required_episodes=snapshot['required'])
                check_coverage(files, set(snapshot['required']))
                required_episodes = snapshot['required']
            for item in files:
                if now - item['signature']['mtime_ns'] / 1_000_000_000 < 60:
                    raise Deferred('waiting_complete', '视频刚被修改，等待文件稳定后再转存')
            if not job['manual']:
                latest_mtime = max(item['signature']['mtime_ns'] / 1_000_000_000 for item in files)
                observation, ready, message = observe(
                    snapshot, job.get('observation'), now, self._today(), cfg['wait_days'],
                    quiet_days=cfg.get('quiet_days', 0), latest_local_mtime=latest_mtime,
                )
                self._update_job(key, token, observation=observation, required_episodes=required_episodes)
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
                             target_config_fingerprint=fingerprint(target), required_episodes=required_episodes)
            start_msg = '已按当前本地视频开始手动推送' if job.get('manual_push') else '本季已满足完结条件，开始自动上传'
            self._update_job(key, token, state='transferring', message=start_msg,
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
            requested = cleanup_choice(job, cfg)
            use_strm = bool(cfg.get('strm_directory'))
            if requested:
                result = '等待通知 CMS 及本地 STRM 齐全后清理' if use_strm and cfg.get('notify_cms') else (
                    '等待本地 STRM 齐全后清理' if use_strm else '等待本季清理')
            else:
                result = '本地文件保留'
            self._update_job(key, token, state='completed', message=f'{len(manifest)}个视频已上传至115，{result}',
                             cleanup_requested=requested,
                             completed_at=time.time(), next_run=0, current_source='',
                             cleanup={'state': 'pending' if requested else 'disabled',
                                      'message': result if requested else '本任务不清理本地文件',
                                      'attempts': 0, 'next_run': 0})
            logger.info(f"完结剧集转存115：{job['title']} 第{job['season']}季{len(manifest)}个视频上传完成")
            if not requested:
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

    def _process_cleanup(self, job: dict, directories: list[dict], cfg: dict, token: int,
                         *, force: bool = False) -> None:
        """Keep upload success immutable while a separate cleanup journal resumes."""
        with self._state_lock:
            job = copy.deepcopy(self._jobs[job['id']])
        if not job.get('cleanup_requested') or job.get('state') != 'completed':
            return
        cleanup = copy.deepcopy(job.get('cleanup') or {'state': 'pending', 'attempts': 0, 'next_run': 0})
        if cleanup['state'] in ('completed', 'paused'):
            return
        if not force and cleanup.get('next_run', 0) > time.time():
            return
        key, active = job['id'], lambda: self._job_active(job['id'], token)
        strm_dir = cfg.get('strm_directory') or ''
        use_strm = bool(strm_dir)

        def checkpoint():
            changes = {'cleanup': cleanup}
            if cleanup['state'] == 'completed':
                changes['message'] = '115 上传完成，本季本地文件已清理'
            self._update_job(key, token, **changes)

        if not cleanup_allowed(job, cfg):
            cleanup.update(state='pending', message='上传完成；本地清理开关已关闭，暂不清理')
            checkpoint()
            return

        if use_strm and cfg['notify_cms'] and not cleanup.get('manual'):
            if (job.get('cms_notify') or {}).get('state') != 'sent':
                cleanup.update(state='waiting_strm', next_run=0,
                               message='上传已完成，等待先通知 CMS 并生成本地 STRM 后再清理')
                checkpoint()
                return

        history_hashes = {}
        roots: set[str] = set()

        def verify_remote():
            manifest = job.get('manifest') or []
            if not manifest or not all(x.get('verified') for x in manifest):
                raise ValueError('本季视频尚未全部确认，禁止清理')
            if use_strm:
                verify_strm_season(job, strm_dir, active, forbidden_roots=list(roots))
                return
            if cleanup.get('manual'):
                hashes = self._gateway.verify_history_batch(manifest, active)
                if (not hashes or set(hashes) != {v['source'] for v in manifest}
                        or (history_hashes and history_hashes != hashes)
                        or (cleanup.get('hashes') and cleanup['hashes'] != hashes)):
                    raise ValueError('115 文件在核验期间发生变化，已停止补清理')
                history_hashes.update(hashes)
                cleanup['hashes'] = hashes
                return
            for item in manifest:
                if not active():
                    raise Cancelled()
                current = self._gateway.remote_item(item['target'])
                if (not self._gateway.matches(current, item['target'], item['size'])
                        or (item.get('remote_file_id') and str(value(current, 'fileid')) != str(item['remote_file_id']))):
                    raise ValueError('115视频缺失、文件标识或大小不一致，未继续清理本地文件')

        try:
            cleanup.update(state='running',
                           message='上传完成，正在核验本地 STRM 及本季文件' if use_strm
                           else '上传完成，正在检查本季文件和做种任务')
            checkpoint()
            if not use_strm and cfg['notify_cms'] and (job.get('cms_notify') or {}).get('state') != 'sent':
                self._gateway.check_cms(self.get_config('CMSNotify'))
            source = self._gateway.source_directory(job['source_key'], directories)
            target = self._gateway.target_directory(cfg.get(f"target_{job['source_key']}") or cfg['target_directory'], directories)
            if directory_key(target) != job.get('target_key') or fingerprint(target) != job.get('target_config_fingerprint'):
                raise ValueError('115目标配置已变化，已暂停本季清理')
            roots = {str(Path(source['library_path']))} | {
                str(Path(d['download_path'])) for d in directories
                if (d.get('storage') or 'local') == 'local' and d.get('download_path')}
            if not cleanup.get('plan'):
                verify_remote()
                if use_strm:
                    cleanup['message'] = '本地 STRM 核验通过，正在校验本地文件及下载任务引用'
                    checkpoint()
                elif cleanup.get('manual'):
                    cleanup['message'] = '115 核验通过，正在校验本地内容及下载任务引用'
                    checkpoint()
                histories = self._gateway.histories(job['media_id'])
                cleanup['plan'] = build_plan(job, histories, directories, self._gateway, active,
                                             history_hashes=history_hashes, strm_verified=use_strm)
                checkpoint()
            plan = cleanup['plan']
            # Old journals may include the trailing slash stored by MP.
            if any(str(Path(item['root'])) not in roots for item in plan['files']):
                raise ValueError('本地目录配置已变化，未继续清理')
            cleanup['message'] = '核验通过，正在移除本季做种任务并清理本地文件' if use_strm else '上传完成，正在移除本季做种任务并清理本地文件'
            checkpoint()
            if not plan.get('files_complete'):
                execute_plan(plan, self._gateway, verify_remote, checkpoint, active)
            else:
                verify_remote()
            prune_empty(plan, active)
            cleanup.update(state='completed', message='本季本地媒体、下载源、刮削文件及关联做种任务已清理',
                           completed_at=time.time(), next_run=0)
            checkpoint()
            logger.info(f"完结剧集转存115：{job['title']} 第{job['season']}季清理完成")
            self._notify(job, cfg, '本季上传及本地清理完成')
        except Cancelled:
            return
        except StrmPending as exc:
            if not active():
                return
            if cleanup.get('manual'):
                cleanup.update(state='paused', attempts=cleanup.get('attempts', 0) + 1,
                               message=str(exc), next_run=time.time() + cfg['retry_interval_minutes'] * 60)
                checkpoint()
                logger.error(f"完结剧集转存115：{job['title']} 第{job['season']}季本地 STRM 未通过，补清理已暂停：{exc}")
                self._notify(job, cfg, f'本地 STRM 未通过，补清理已暂停：{exc}')
                return
            wait_minutes = min(cfg['check_interval_minutes'], 10)
            cleanup.update(state='waiting_strm', message=str(exc),
                           next_run=time.time() + wait_minutes * 60)
            checkpoint()
            logger.info(f"完结剧集转存115：{job['title']} 第{job['season']}季等待本地 STRM：{exc}")
        except Exception as exc:
            if not active():
                return
            attempts = cleanup.get('attempts', 0) + 1
            # A manual deletion that failed validation must not silently run later.
            paused = cleanup.get('manual') or attempts > cfg['max_retries']
            cleanup.update(state='paused' if paused else 'failed', attempts=attempts,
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
            if not self._job_active(job['id'], token):
                raise Cancelled()
            cms_config = self.get_config('CMSNotify')
            self._gateway.check_cms(cms_config)
            if (not cfg.get('strm_directory') and job.get('cleanup_requested')
                    and (job.get('cleanup') or {}).get('state') != 'completed'):
                cms.update(state='pending', next_run=0,
                           message='上传已完成；等待本季清理完成后通知CMS，避免云端整理改动核验路径')
                self._update_job(job['id'], token, cms_notify=cms)
                return
            self._gateway.notify_cms(job, cms_config, lambda: self._job_active(job['id'], token))
            if not self._job_active(job['id'], token):
                raise Cancelled()
            cms.update(state='sent', sent_at=time.time(), next_run=0,
                       message='整季上传完成已交给CMS通知V3；由其等待1–2分钟后按原配置通知CMS')
            self._update_job(job['id'], token, cms_notify=cms)
            logger.info(f"完结剧集转存115：{job['title']} 第{job['season']}季已交给CMS通知V3")
        except Cancelled:
            return
        except Exception as exc:
            if not self._job_active(job['id'], token):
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
        try:
            directories = {directory_key(d): d.get('library_path') for d in self._gateway.directories()}
        except Exception:
            directories = {}
        with self._state_lock:
            feedback = self._page_feedback
            cfg = copy.deepcopy(self._config)
            jobs = copy.deepcopy(list(self._jobs.values()) + self._archives)
            events = copy.deepcopy(list(self._events.values()))
            subs = copy.deepcopy(list(self._subscriptions.values()))
            enabled, error = self._enabled, self._error
        return page(jobs, error, events, plugin_id=self.__class__.__name__, enabled=enabled,
                    watching=cfg['watch_subscriptions'], subscriptions=subs, cfg=cfg, directories=directories,
                    feedback=feedback[1:] if feedback and time.time() - feedback[0] < 90 else None)
