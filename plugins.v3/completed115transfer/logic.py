"""Pure season-completion, manifest and path rules; no MoviePilot dependency."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

VIDEO_EXTENSIONS = frozenset({'.mkv', '.mp4', '.avi', '.ts', '.m2ts', '.mov', '.wmv', '.flv', '.mpg', '.mpeg', '.webm'})
BUSY_STATES = frozenset({'checking', 'transferring', 'verifying'})
STATE_LABELS = {
    'pending': '待检查', 'checking': '检查中', 'waiting_metadata': '等待TMDB数据',
    'waiting_complete': '等待本地集数齐全', 'waiting_stability': '等待完结复查',
    'simulated': '等待自动上传', 'transferring': '正在上传', 'verifying': '正在确认上传结果',
    'completed': '上传完成', 'failed': '失败待重试', 'paused': '已暂停', 'cancelled': '已停止跟踪', 'archived': '无本地视频',
}


class Deferred(Exception):
    """A missing prerequisite is waiting, rather than an upload failure."""

    def __init__(self, state: str, message: str):
        super().__init__(message)
        self.state = state


class Cancelled(Exception):
    """The owning plugin generation has stopped or reloaded."""


def value(obj: Any, key: str, default: Any = None) -> Any:
    """Read DTOs and dictionaries with one explicit field contract."""
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def plain(obj: Any) -> Any:
    """Convert host DTOs into serializable snapshots, never keep ORM objects."""
    if hasattr(obj, 'model_dump'):
        return obj.model_dump(mode='json')
    if isinstance(obj, dict):
        return {k: plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [plain(v) for v in obj]
    return getattr(obj, 'value', obj)


def fingerprint(data: Any) -> str:
    """Hash a canonical snapshot for persistent comparison and identity."""
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def continuous_total(job: dict) -> int:
    """Only suggest a correction for a complete sequence of distinct local episodes."""
    episodes = {e for item in job.get('files') or [] for e in item.get('episodes') or []}
    if not episodes or not all(type(e) is int and 1 <= e <= 1000 for e in episodes):
        return 0
    return len(episodes) if len(episodes) == max(episodes) else 0


def cleanup_choice(job: dict, cfg: dict) -> bool:
    """Resolve a season override or inherit the current default until upload completes."""
    override = job.get('cleanup_override')
    return override if isinstance(override, bool) else cfg.get('cleanup_after_upload') is True


def cleanup_allowed(job: dict, cfg: dict) -> bool:
    """Explicit one-time history requests and per-season opt-ins run independently."""
    return (job.get('cleanup') or {}).get('manual') is True or cleanup_choice(job, cfg)


def can_backfill(job: dict) -> bool:
    """Only a finished, untouched transfer with a complete cloud identity can be selected."""
    manifest = job.get('manifest') or []
    cleanup = job.get('cleanup') or {}
    return (job['state'] == 'completed' and not job.get('cleanup_requested')
            and cleanup.get('state') in (None, 'disabled') and not cleanup.get('plan')
            and bool(job.get('target_key') and job.get('target_config_fingerprint'))
            and bool(manifest) and len(manifest) == len(job.get('files') or [])
            and all(i.get('verified') and i.get('remote_file_id') and i.get('history_id')
                    and i.get('target') and i.get('source') and i.get('signature') for i in manifest)
            and len({str(i['remote_file_id']) for i in manifest}) == len(manifest)
            and {i['source'] for i in manifest} == {i.get('source') for i in job['files']})


def card_revision(job: dict, cfg: dict) -> str:
    """Invalidate open menus on a new enrollment, status, directory or cleanup change."""
    source = job['source_key']
    return fingerprint([job['id'], job.get('cleanup_override'), (job.get('cleanup') or {}).get('state'),
                        job.get('manifest') if job['state'] == 'completed' else None, job.get('created_at'), job.get('updated_at'), job['state'],
                        job.get('tracking_stopped'), job.get('cleanup_requested'), cfg.get('watch_subscriptions'),
                        job.get('manual'), job.get('manual_total'), job.get('manual_push'),
                        cfg.get('target_' + source) or cfg.get('target_directory'),
                        cfg.get('cleanup_after_upload'), cfg.get('notify_cms'), cfg.get('strm_directory')])


def card_actions(job: dict, cfg: dict) -> set[str]:
    """Use identical eligibility rules for rendering and dispatch."""
    if (job.get('origin') != 'subscribe' or not job.get('id') or job.get('tracking_stopped')
            or job.get('source_key') not in cfg.get('source_directories', [])
            or job['state'] in BUSY_STATES or job['state'] == 'cancelled'
            or (job.get('cleanup') or {}).get('state') == 'running'):
        return set()
    if not cfg.get('watch_subscriptions'):
        return {'stop'} if job['state'] not in ('completed', 'archived') else set()
    if job['state'] == 'archived':
        return {'check'}
    if job['state'] == 'completed':
        cleanup_state = (job.get('cleanup') or {}).get('state')
        cms_state = (job.get('cms_notify') or {}).get('state')
        if cleanup_state in ('paused', 'failed') or cms_state in ('paused', 'failed'):
            return {'retry', 'stop'}
        if cleanup_state == 'waiting_strm':
            return {'check', 'stop'}
        return {'cleanup_now'} if can_backfill(job) else set()
    options = {'cleanup_off' if cleanup_choice(job, cfg) else 'cleanup_on'}
    if isinstance(job.get('cleanup_override'), bool):
        options.add('cleanup_default')
    if job['state'] in ('failed', 'paused'):
        return options | {'retry', 'stop'}
    if job['state'] == 'pending' and job.get('manual'):
        return options
    actions = options | {'check', 'stop'}
    if job.get('files'):
        actions.update(('push', 'confirm'))
        if continuous_total(job):
            actions.add('correct')
    if job.get('manual'):
        actions.add('automatic')
    return actions


def directory_key(directory: dict) -> str:
    """Bind a selection to a named storage root, not to its list position."""
    return fingerprint([directory.get('name'), directory.get('library_storage') or 'local', directory.get('library_path')])[:20]


def job_key(media_id: str, season: int, source_key: str) -> str:
    """Deduplicate by media source, ID, season and selected local library."""
    return fingerprint(['themoviedb', str(media_id), season, source_key])[:24]


def numbers(raw: Any, prefix: str) -> set[int]:
    """Parse MP's S01 / E01-E03 syntax; reject unknown or ambiguous formats."""
    text = str(raw or '').strip().upper()
    if not text:
        return set()
    text = re.sub(r'\s+', '', text)
    token = rf'{prefix}?\d{{1,4}}(?:-{prefix}?\d{{1,4}})?'
    if not re.fullmatch(rf'{token}(?:[,/;+]{token})*', text):
        return set()
    result: set[int] = set()
    for segment in re.split(r'[,/;+]', text):
        parts = [int(v) for v in re.findall(r'\d+', segment)]
        start, end = parts[0], parts[-1]
        if end < start or end - start > 1000:
            return set()
        result.update(range(start, end + 1))
    return result


def poster_url(raw: Any) -> str:
    """Keep only public poster addresses. No local paths, credentials or signed queries."""
    from urllib.parse import urlsplit
    if not isinstance(raw, str) or len(raw) > 1024:
        return ''
    if re.fullmatch(r'/[a-zA-Z0-9_-]+\.(?:jpg|png|webp)', raw):
        return 'https://image.tmdb.org/t/p/w500' + raw
    try:
        url = urlsplit(raw)
        if (url.scheme == 'https' and url.hostname and url.netloc == url.hostname
                and not url.query and not url.fragment and re.fullmatch(r'[a-z0-9.-]+', url.hostname)
                and re.fullmatch(r'/[a-zA-Z0-9_./%-]+', url.path) and '..' not in url.path):
            return url.geturl()
    except ValueError:
        pass
    return ''


def transfer_season(data: Any) -> int | None:
    """Only unambiguous positive single-season events may bypass the timer."""
    meta = value(data, 'meta') or {}
    # MP MetaBase.season synthesizes S01 for TV when begin_season is None.
    # Trust explicit fields only. A bare end_season cannot identify the season.
    absent = object()
    begin = value(meta, 'begin_season', absent)
    explicit = value(meta, 'season') if begin is absent and isinstance(meta, dict) else begin
    fields = [explicit if explicit is not absent else None, value(data, 'season'),
              value(value(data, 'mediainfo'), 'season')]
    if not any(x not in (None, '') for x in fields):
        return None
    fields.append(value(meta, 'end_season'))
    seasons = set()
    for raw in fields:
        if raw in (None, ''):
            continue
        parsed = numbers(raw, 'S')
        if len(parsed) != 1 or 0 in parsed:
            return None
        seasons.update(parsed)
    return seasons.pop() if len(seasons) == 1 else None


def local_file(path: str, root: str) -> Path:
    """Require a real, nonempty video inside the selected resolved library."""
    candidate, boundary = Path(path), Path(root)
    if not candidate.is_absolute() or not boundary.is_absolute():
        raise ValueError('本地目录和文件必须使用绝对路径')
    resolved, resolved_root = candidate.resolve(strict=True), boundary.resolve(strict=True)
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise ValueError(f'文件超出所选本地库：{path}')
    if not resolved.is_file() or resolved.suffix.lower() not in VIDEO_EXTENSIONS or resolved.stat().st_size <= 0:
        raise ValueError(f'不是有效的本地视频：{path}')
    return resolved


def file_signature(path: Path) -> dict:
    """Detect replacements or continued writes before and after copying."""
    stat = path.stat()
    return {'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns, 'dev': stat.st_dev, 'ino': stat.st_ino}


def remote_path(path: str, root: str) -> str:
    """Keep a native preview target within its selected 115 storage root."""
    text, boundary = str(path or ''), str(root or '')
    if not text.startswith('/') or not boundary.startswith('/'):
        raise ValueError('115路径必须为绝对路径')
    target, base = PurePosixPath(text), PurePosixPath(boundary)
    if '..' in target.parts or '..' in base.parts or target == base or not target.is_relative_to(base):
        raise ValueError(f'原生整理目标超出所选115目录：{path}')
    return target.as_posix()


def local_destination(row: dict) -> str | None:
    """Share the exact same local destination rules for discovery and absence checks."""
    item = row.get('dest_fileitem') or {}
    if isinstance(item, str):
        try:
            item = json.loads(item)
        except ValueError:
            item = {}
    if not isinstance(item, dict):
        item = {}
    if (row.get('dest_storage') or item.get('storage')) == 'local':
        return item.get('path') or row.get('dest')
    return None


def library_empty_for_season(rows: list[dict], season: int, root: str) -> bool:
    """An unreadable or empty mount or an unusable existing video is not proof of absence."""
    try:
        base = Path(root).resolve(strict=True)
        if not any(base.iterdir()):
            return False
        for row in rows:
            if not row.get('status') or season not in numbers(row.get('seasons'), 'S'):
                continue
            path = local_destination(row)
            if not path:
                if row.get('dest_storage') != 'u115':
                    return False
                continue
            dest = Path(path)
            if not dest.is_absolute() or '..' in dest.parts:
                return False
            if not dest.resolve().is_relative_to(base):
                continue
            try:
                dest.lstat()
            except FileNotFoundError:
                continue
            return False
        return True
    except (ValueError, RuntimeError, OSError):
        return False


def collect_files(rows: list[dict], season: int, root: str) -> list[dict]:
    """Use successful local transfer destinations, never title-only matching."""
    found: dict[str, dict] = {}
    for row in rows:
        if not row.get('status') or numbers(row.get('seasons'), 'S') != {season}:
            continue
        episodes = numbers(row.get('episodes'), 'E')
        if not episodes or 0 in episodes:
            continue
        path = local_destination(row)
        if not path:
            continue
        try:
            actual = local_file(path, root)
        except (ValueError, OSError):
            continue
        if row.get('episode_group'):
            raise Deferred('waiting_metadata', '首版不自动处理自定义剧集组，请使用TMDB标准季集编号')
        key = str(actual)
        if key in found and set(found[key]['episodes']) != episodes:
            raise Deferred('waiting_complete', f'同一文件的整理历史集号冲突：{path}')
        found[key] = {
            'source': str(Path(path)), 'resolved_source': key, 'episodes': sorted(episodes),
            'signature': file_signature(actual), 'history_id': row.get('id'),
        }
    return sorted(found.values(), key=lambda item: (item['episodes'], item['source']))


def season_snapshot(seasons: list[Any], episodes: list[Any], season: int, manual_total: int = 0,
                    manual: bool = False, allow_missing_dates: bool = False) -> dict:
    """Require explicit season counts and episode identities; manual or quiet-period can handle missing dates."""
    if season <= 0:
        raise Deferred('waiting_metadata', '首版不处理第0季和特别篇')
    if manual_total:
        return {'required': list(range(1, manual_total + 1)), 'dates': [], 'manual_total': manual_total, 'source': 'manual'}
    current = [s for s in seasons if value(s, 'season_number') == season]
    count = value(current[0], 'episode_count') if len(current) == 1 else None
    relevant = [e for e in episodes if value(e, 'season_number') == season]
    ids = [value(e, 'episode_number') for e in relevant]
    if not isinstance(count, int) or isinstance(count, bool) or not 0 < count <= 1000:
        raise Deferred('waiting_metadata', 'TMDB本季总集数不明确；手动转存时可填写正确总集数')
    if len(ids) != count or len(set(ids)) != count or any(not isinstance(e, int) or isinstance(e, bool) or e <= 0 for e in ids):
        raise Deferred('waiting_metadata', 'TMDB季总集数和单集列表不一致；可手动指定正确总集数')
    dates = []
    missing_date = False
    if not manual:
        for episode in sorted(relevant, key=lambda e: value(e, 'episode_number')):
            try:
                air = date.fromisoformat(value(episode, 'air_date') or '')
            except (ValueError, TypeError):
                if allow_missing_dates:
                    missing_date = True
                    continue
                raise Deferred('waiting_metadata', 'TMDB存在播出日期不明确的单集') from None
            dates.append([value(episode, 'episode_number'), air.isoformat()])
    return {'required': sorted(ids), 'dates': [] if missing_date else dates, 'source': 'tmdb'}


def check_coverage(files: list[dict], required: set[int]) -> None:
    """Compare episode sets, accounting for multi-episode files and duplicates."""
    local = {e for item in files for e in item['episodes']}
    if missing := required - local:
        raise Deferred('waiting_complete', f'本地缺少目标集号：{sorted(missing)}')
    if extra := local - required:
        raise Deferred('waiting_metadata', f'本地存在TMDB目标外集号：{sorted(extra)}；请检查或手动指定总集数')
    if not files:
        raise Deferred('waiting_complete', '所选本地库中没有可用的已整理视频')


def observe(snapshot: dict, previous: dict | None, now: float, today: date,
            wait_days: int = 3, interval_hours: int = 24,
            quiet_days: int = 0, latest_local_mtime: float | None = None) -> tuple[dict, bool, str]:
    """Require two equal observations at least 24h apart and finale + wait_days (or local quiet period)."""
    signature = fingerprint(snapshot)
    previous = previous or {}
    if previous.get('fingerprint') != signature:
        observation = {'fingerprint': signature, 'first_seen': now, 'last_seen': now, 'checks': 1}
    else:
        observation = dict(previous, last_seen=now)
        if now - observation['first_seen'] >= interval_hours * 3600:
            observation['checks'] = max(2, observation.get('checks', 1))
    source_labels = {'tmdb': 'TMDB', 'bangumi': 'Bangumi', 'douban': '豆瓣'}
    source_label = source_labels.get(snapshot.get('source', 'tmdb'), 'TMDB')
    if snapshot.get('dates'):
        latest = max(date.fromisoformat(item[1]) for item in snapshot['dates'])
        if latest > today:
            return observation, False, f'{source_label}仍有未播出的单集，最晚播出日期为{latest}'
        if today < latest + timedelta(days=wait_days):
            return observation, False, f'等待至{latest + timedelta(days=wait_days)}，末集播出后{wait_days}天'
        if observation['checks'] < 2:
            return observation, False, f'等待相同季集数据的第二次复查，间隔至少{interval_hours}小时'
        return observation, True, f'{source_label}季集数据稳定且本地齐全'
    if quiet_days <= 0 or latest_local_mtime is None:
        return observation, False, f'{source_label}缺少单集播出日期，且未开启本地静默期兜底'
    elapsed = now - latest_local_mtime
    required_seconds = quiet_days * 86400
    if elapsed < required_seconds:
        remaining_days = max(1, int((required_seconds - elapsed + 86399) // 86400))
        return observation, False, f'缺少播出日期；已通过{source_label}确认本地集数齐全，等待本地静默{quiet_days}天（还需约{remaining_days}天）'
    if observation['checks'] < 2:
        return observation, False, f'本地已静默满{quiet_days}天，等待相同季集数据的第二次复查，间隔至少{interval_hours}小时'
    return observation, True, f'已通过{source_label}与本地静默{quiet_days}天确认稳定且本地齐全'


def validate_preview(preview: dict, source: dict, season: int, target_root: str) -> str:
    """Accept exactly the requested file and season from the native preview."""
    if not (preview.get('success') or preview.get('overwrite_skipped')) or preview.get('source_storage') != 'local':
        raise ValueError(preview.get('message') or 'MP未生成成功的本地整理预览')
    if Path(preview.get('source') or '').resolve() != Path(source['resolved_source']):
        raise ValueError('MP预览源文件与本次清单不一致')
    if preview.get('season') != season:
        raise ValueError('MP预览季号与本次任务不一致')
    begin, end = preview.get('episode'), preview.get('episode_end') or preview.get('episode')
    if not isinstance(begin, int) or not isinstance(end, int) or end < begin or end - begin > 1000:
        raise ValueError('MP预览未给出有效集号')
    if set(range(begin, end + 1)) != set(source['episodes']):
        raise ValueError('MP预览集号与整理历史不一致，请先修正识别结果')
    return remote_path(preview.get('target'), target_root)
