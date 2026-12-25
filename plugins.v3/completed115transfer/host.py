"""MoviePilot V3 adapter; plan native paths and upload exactly one video at a time."""
from __future__ import annotations

import inspect
import re
from pathlib import Path, PurePosixPath
from typing import Any

from .logic import Cancelled, VIDEO_EXTENSIONS, directory_key, fingerprint, plain, remote_path, value


class MoviePilotGateway:
    """Create short-lived host facades; never retain sessions or ORM models."""

    @staticmethod
    def directories() -> list[dict]:
        """Read existing directory settings via the public typed configuration Oper."""
        from app.db.oper.systemconfig import SystemConfigOper
        from app.schemas.types import SystemConfigKey
        raw = SystemConfigOper().get(SystemConfigKey.Directories) or []
        return [plain(item) for item in raw if isinstance(plain(item), dict)]

    @staticmethod
    def check_contracts() -> None:
        """Fail visibly on hosts missing required V3 capabilities, before uploading."""
        from app.chain.storage import StorageChain
        from app.chain.transfer import TransferChain
        from app.sdk.queries import list_transfer_history, list_subscriptions, get_subscription_history
        required = {'fileitem', 'target_directory', 'transfer_type', 'background', 'preview', 'force', 'scrape', 'continue_callback'}
        if not required.issubset(inspect.signature(TransferChain.do_transfer).parameters):
            raise RuntimeError('当前MP缺少所需V3整理接口，请更新MP后再启用')
        if (not all(callable(x) for x in (list_transfer_history, list_subscriptions, get_subscription_history))
                or not hasattr(StorageChain, 'get_file_item_strict')):
            raise RuntimeError('当前MP缺少V3只读历史或严格存储查询接口，请更新MP')
        for name, parameters in (('upload_file', {'fileitem', 'path', 'new_name'}),
                                 ('get_folder', {'storage', 'path'})):
            method = getattr(StorageChain, name, None)
            if not callable(method) or not parameters.issubset(inspect.signature(method).parameters):
                raise RuntimeError('当前MP缺少原生115单文件上传接口，请更新MP')

    @staticmethod
    def identity(obj: Any) -> tuple[str, str] | None:
        """Normalize explicit V3 TMDB identity; don't mistake other sources for TMDB."""
        source = plain(value(obj, 'media_source'))
        if source not in (None, '', 'tmdb', 'themoviedb'):
            return None
        media_id = value(obj, 'media_id') or value(obj, 'tmdbid')
        if str(media_id or '').isdigit() and int(media_id) > 0:
            return 'themoviedb', str(int(media_id))
        return None

    @staticmethod
    def histories(media_id: str | None = None) -> list[dict]:
        """Read successful TV history using stable ID-sorted SDK pages."""
        from app.schemas.types import MediaSource, MediaType
        from app.sdk.queries import list_transfer_history
        filters = {'status': True, 'media_types': [MediaType.TV], 'require_media_identity': True}
        if media_id:
            filters.update(media_source=MediaSource.TMDB, media_id=str(media_id))
        else:
            filters['media_sources'] = [MediaSource.TMDB]
        result, page = [], 1
        while True:
            batch = list_transfer_history(filters=filters, page={
                'page': page, 'count': 200, 'sort': {'field': 'id', 'direction': 'asc'},
            })
            result.extend(plain(item) for item in batch.items)
            if not batch.has_next:
                return result
            page += 1

    @staticmethod
    def subscriptions() -> list[dict]:
        """Read all current TV subscriptions, including paused ones, with stable pages."""
        from app.schemas.types import MediaType
        from app.sdk.queries import list_subscriptions
        result, page = [], 1
        while True:
            batch = list_subscriptions(filters={'media_types': [MediaType.TV]}, page={
                'page': page, 'count': 200, 'sort': {'field': 'id', 'direction': 'asc'},
            })
            result.extend(plain(item) for item in batch.items)
            if not batch.has_next:
                return result
            page += 1

    @staticmethod
    def completed_subscription(subscribe_id: int) -> dict | None:
        """Recover only a previously tracked ID; never enumerate completion history."""
        from app.sdk.queries import get_subscription_history
        item = get_subscription_history(subscribe_id)
        return plain(item) if item is not None else None

    @classmethod
    def history_poster(cls, media_id: str, season: int) -> str:
        """Backfill older records using a bounded query for this exact TV season."""
        from app.schemas.types import MediaSource, MediaType
        from app.sdk.queries import list_subscription_history
        from .logic import poster_url
        batch = list_subscription_history(
            filters={'media_source': MediaSource.TMDB, 'media_id': media_id,
                     'media_types': [MediaType.TV], 'season': season},
            page={'page': 1, 'count': 5, 'sort': {'field': 'id', 'direction': 'desc'}})
        for item in batch.items:
            if cls.identity(item) == ('themoviedb', media_id) and value(item, 'season') == season:
                if poster := poster_url(value(item, 'poster')):
                    return poster
        return ''

    @staticmethod
    def season(media_id: str, season: int) -> tuple[list, list]:
        """Reuse the host's TMDB provider, credentials and proxy settings."""
        from app.chain.tmdb import TmdbChain
        chain = TmdbChain()
        return chain.tmdb_seasons(tmdbid=int(media_id)), chain.tmdb_episodes(tmdbid=int(media_id), season=season)

    @classmethod
    def source_directory(cls, key: str, directories: list[dict]) -> dict:
        """Resolve a configured local library selection; deleted selections fail closed."""
        matches = [item for item in directories if directory_key(item) == key
                   and (item.get('library_storage') or 'local') == 'local' and item.get('library_path')]
        if len(matches) != 1:
            raise ValueError('所选本地库配置已删除、更名或存在重复，请重新选择目录')
        return matches[0]

    @classmethod
    def target_directory(cls, key: str, directories: list[dict]) -> dict:
        """Reuse native directory rules but guarantee copy and reject overwriting conflicts."""
        matches = [item for item in directories if directory_key(item) == key
                   and item.get('library_storage') == 'u115' and item.get('library_path')]
        if len(matches) != 1:
            raise ValueError('所选115整理目标配置已删除、更名或存在重复，请重新选择')
        return dict(matches[0], transfer_type='copy', overwrite_mode='never')

    @staticmethod
    def _native_preview(source: dict, media_id: str, season: int, target: dict, active) -> tuple[bool, Any]:
        """Use the sorting chain only for read-only naming, never for real uploads."""
        from app.chain.transfer import TransferChain
        from app.schemas.file import FileItem
        from app.schemas.system import TransferDirectoryConf
        from app.schemas.types import MediaSource, MediaType
        file_path = Path(source['source'])
        stat = file_path.stat()
        item = FileItem(storage='local', type='file', path=str(file_path), name=file_path.name,
                        basename=file_path.stem, extension=file_path.suffix.lstrip('.'), size=stat.st_size,
                        modify_time=stat.st_mtime, modify_time_ns=stat.st_mtime_ns)
        return TransferChain().do_transfer(
            fileitem=item, mtype=MediaType.TV, media_source=MediaSource.TMDB, media_id=str(media_id),
            season=season, target_directory=TransferDirectoryConf.model_validate(target),
            target_storage='u115', target_path=Path(target['library_path']), transfer_type='copy',
            background=False, manual=False, force=True, preview=True, reorganize=False,
            scrape=False, sync_extra_files=False, continue_callback=active,
        )

    @classmethod
    def preview(cls, source: dict, media_id: str, season: int, target: dict, active) -> dict:
        """Return the native preview entry for this video; allow only sidecars beside it.

        MP can still plan same-name subtitles/audio with extra-file sync disabled.
        These read-only entries are ignored and never uploaded. Other videos or
        a failed requested video still stop the task before accepting a destination.
        """
        success, result = cls._native_preview(source, media_id, season, target, active)
        return cls._checked_preview(source, success, result)[0]

    @classmethod
    def _checked_preview(cls, source: dict, success: bool, result: Any) -> tuple[dict, list[dict]]:
        """Validate the complete native preview before using any of its entries."""
        if not isinstance(result, dict):
            raise RuntimeError(f'MP整理预览失败：{result or "未返回预览结果"}')
        items = [item for item in result.get('items') or [] if isinstance(item, dict)]
        expected = Path(source['source'])
        main = [item for item in items if Path(str(item.get('source') or '')) == expected]
        others = [item for item in items if not any(item is m for m in main)]
        if len(main) != 1:
            raise RuntimeError(f'MP整理预览未包含本次视频（共{len(items)}条：{cls._names(items)}）'
                               + (f'：{result["message"]}' if result.get('message') else ''))
        videos = [item for item in others if Path(str(item.get('source') or '')).suffix.lower() in VIDEO_EXTENSIONS]
        if videos:
            raise RuntimeError(f'MP整理预览包含其他视频，已停止：{cls._names(videos)}')
        failed = [item for item in main if not item.get('success') and not item.get('overwrite_skipped')]
        if failed:
            raise RuntimeError('MP整理预览失败：' + '；'.join(
                f"{Path(str(item.get('source') or '')).name} {item.get('message') or '未知原因'}" for item in failed[:3]))
        sidecar_failure = any(not item.get('success') and item.get('message') for item in others)
        if not success and not sidecar_failure and not any(item.get('overwrite_skipped') for item in items):
            raise RuntimeError(f'MP整理预览失败：{result.get("message") or "未确认成功"}')
        return main[0], items

    @staticmethod
    def _names(items: list[dict]) -> str:
        """Short file-name list for logs; full paths stay in the task manifest."""
        names = [Path(str(item.get('source') or '?')).name for item in items[:5]]
        return '、'.join(names) + ('等' if len(items) > 5 else '') if names else '无'

    @classmethod
    def copy(cls, source: dict, media_id: str, season: int, target: dict, active) -> None:
        """Upload only this video via native storage, without sorting or scraping."""
        from app.chain.storage import StorageChain
        if not active():
            raise Cancelled()
        local = Path(source['source'])
        destination = remote_path(source.get('target'), target['library_path'])
        path = PurePosixPath(destination)
        size = source.get('size')
        if (not local.is_file() or local.suffix.lower() not in VIDEO_EXTENSIONS
                or path.suffix.lower() not in VIDEO_EXTENSIONS
                or not isinstance(size, int) or isinstance(size, bool) or size <= 0 or local.stat().st_size != size):
            raise RuntimeError('只允许上传清单中大小一致的有效视频文件')
        chain = StorageChain()
        folder = chain.get_folder(storage='u115', path=Path(str(path.parent)))
        folder_info = plain(folder) if folder else {}
        if (folder_info.get('storage') != 'u115' or folder_info.get('type') != 'dir'
                or PurePosixPath(folder_info.get('path') or '') != path.parent):
            raise RuntimeError('MP未确认正确的115上传目录，已停止')
        # Recheck immediately before upload. A query failure is never absence.
        existing = cls.remote_item(destination)
        if existing is not None:
            if not cls.matches(existing, destination, size):
                raise RuntimeError(f'115存在同名文件但大小不一致或未知，未覆盖：{destination}')
            return
        if not active():
            raise Cancelled()
        uploaded = chain.upload_file(fileitem=folder, path=local, new_name=path.name)
        if not active():
            raise Cancelled()
        if not uploaded or not cls.matches(cls.remote_item(destination), destination, size):
            raise RuntimeError(f'MP原生115单文件上传未完整确认：{destination}')

    @staticmethod
    def remote_item(path: str) -> dict | None:
        """Distinguish confirmed absence from authentication/network/query failure."""
        from app.chain.storage import StorageChain
        item = StorageChain().get_file_item_strict(storage='u115', path=Path(path))
        return plain(item) if item else None

    @staticmethod
    def matches(item: dict | None, target_path: str, size: int) -> bool:
        """Match the exact native target video and a known nonzero size."""
        if not item or item.get('type') != 'file':
            return False
        actual = item.get('path') or ''
        return (PurePosixPath(actual) == PurePosixPath(target_path)
                and PurePosixPath(actual).name == PurePosixPath(target_path).name
                and isinstance(item.get('size'), int) and item['size'] == size and size > 0)

    @staticmethod
    def _history_info(file_id: str) -> dict:
        """Use the same authenticated, rate-limited MP 115 client for a read-only ID lookup."""
        from app.modules.filemanager.storages.u115 import U115Pan
        pan = U115Pan()
        response = pan._request_api('POST', '/open/folder/get_info',
                                    data={'file_id': file_id}, no_error_log=True)
        if response is None and getattr(pan, '_risk_cooldown_active', lambda: False)():
            raise RuntimeError('115 接口处于访问冷却期，请等待冷却结束后再重试')
        return (response.get('data') or {}) if isinstance(response, dict) else {}

    @classmethod
    def _history_location(cls, video: dict) -> tuple[PurePosixPath, str, str]:
        """Resolve immutable upload identity after CMS moves. No title searches."""
        file_id = str(video.get('remote_file_id') or '')
        if not re.fullmatch(r'[1-9][0-9]{0,24}', file_id):
            raise ValueError('上传清单缺少有效的 115 文件 ID，无法补清理')
        data = cls._history_info(file_id)
        parents = data.get('paths') or []
        checksum = str(data.get('sha1') or '').lower()
        if (str(data.get('file_id')) != file_id or data.get('file_category') != '1'
                or data.get('size_byte') != video['size'] or not re.fullmatch('[a-f0-9]{40}', checksum)
                or not parents or str(parents[0].get('file_id')) != '0'):
            raise ValueError('115 文件 ID、大小、校验值或目录无法确认，未继续补清理')
        parts = [p.get('file_name') for p in parents[1:]] + [data.get('file_name')]
        if any(not isinstance(p, str) or p in ('', '.', '..') or '/' in p or chr(92) in p for p in parts):
            raise ValueError('115 最新路径不明确，已停止补清理')
        return PurePosixPath('/', *parts), str(parents[-1].get('file_id')), checksum

    @classmethod
    def verify_history_video(cls, video: dict) -> str:
        """Strict live path check for single-file or root-level targets."""
        path, _, checksum = cls._history_location(video)
        file_id = str(video['remote_file_id'])
        current = cls.remote_item(str(path))
        if (path.suffix.lower() not in VIDEO_EXTENSIONS or not cls.matches(current, str(path), video['size'])
                or str(current.get('fileid')) != file_id):
            raise ValueError('115 现有路径与原文件 ID 或大小不符，已停止补清理')
        return checksum

    @staticmethod
    def _history_entries(folder_id: str, active):
        """Use MP's rate-limited directory endpoint. Never infer absence from failed requests."""
        from app.modules.filemanager.storages.u115 import U115Pan
        pan = U115Pan()
        for offset in range(0, 100000, 1000):
            if not active():
                raise Cancelled()
            entries = pan._request_api('GET', '/open/ufile/files', 'data', params={
                'cid': int(folder_id), 'limit': 1000, 'offset': offset, 'cur': True, 'show_dir': 1})
            if not isinstance(entries, list):
                raise RuntimeError('115 目录查询失败或接口处于冷却期，已暂停补清理')
            yield from entries
            if len(entries) < 1000:
                return
        raise ValueError('115 目录过大，无法确认完整清单')

    @classmethod
    def verify_history_batch(cls, manifest: list[dict], active) -> dict:
        """Re-read live folders each pass and match every video by ID, byte size and SHA-1."""
        remaining = {str(v.get('remote_file_id')): v for v in manifest}
        if len(remaining) != len(manifest) or not all(re.fullmatch(r'[1-9][0-9]{0,24}', k) for k in remaining):
            raise ValueError('115 上传记录中的文件 ID 重复或不完整')
        results = {}
        while remaining:
            if not active():
                raise Cancelled()
            key = next(iter(remaining))
            anchor = remaining[key]
            path, folder_id, checksum = cls._history_location(anchor)
            if folder_id == '0':
                results[anchor['source']] = cls.verify_history_video(anchor)
                del remaining[key]
                continue
            if not re.fullmatch(r'[1-9][0-9]{0,24}', folder_id):
                raise ValueError('无法确认 115 文件夹 ID')
            folder = cls.remote_item(str(path.parent))
            if (not folder or folder.get('type') != 'dir' or str(folder.get('fileid')) != folder_id
                    or PurePosixPath(folder.get('path') or '') != path.parent):
                raise ValueError('115 目录路径与文件夹 ID 不一致')
            found = {}
            for entry in cls._history_entries(folder_id, active):
                fid = str(entry.get('fid'))
                if fid not in remaining:
                    continue
                video = remaining[fid]
                name = entry.get('fn')
                if (fid in found or entry.get('fc') != '1' or str(entry.get('pid', folder_id)) != folder_id
                        or not isinstance(name, str) or '/' in name or chr(92) in name
                        or PurePosixPath(name).suffix.lower() not in VIDEO_EXTENSIONS
                        or not str(entry.get('fs')).isdigit() or int(entry['fs']) != video['size']
                        or video['size'] <= 0):
                    raise ValueError('115 文件的目录、类型、大小或标识不一致')
                digest = str(entry.get('sha1') or entry.get('sha') or '').lower()
                if fid == key:
                    if name != path.name or (digest and digest != checksum):
                        raise ValueError('115 目录清单与文件详情不一致')
                    digest = checksum
                elif not digest:
                    if not active():
                        raise Cancelled()
                    current, parent_id, digest = cls._history_location(video)
                    if current != path.parent / name or parent_id != folder_id:
                        raise ValueError('115 文件路径在核验期间变化')
                if not re.fullmatch('[a-f0-9]{40}', digest):
                    raise ValueError('115 文件校验值缺失或无效')
                found[fid] = digest
            if key not in found:
                raise ValueError('115 目录未找到原文件 ID，已暂停补清理')
            for fid, digest in found.items():
                results[remaining.pop(fid)['source']] = digest
        return results

    @staticmethod
    def _download_service(name: str):
        """Resolve only an explicitly named enabled qB/Transmission instance."""
        from app.sdk.services import DownloaderHelper
        service = DownloaderHelper().get_service(name=name)
        if (not service or service.name != name or service.type not in ('qbittorrent', 'transmission')
                or not service.instance or not service.config):
            raise RuntimeError(f'下载器不存在、未启用或不支持安全清理：{name}')
        for method in ('get_torrents', 'get_files', 'delete_torrents'):
            if not callable(getattr(service.instance, method, None)):
                raise RuntimeError(f'下载器缺少安全清理接口：{name}')
        if not callable(getattr(service.module, 'normalize_return_path', None)):
            raise RuntimeError('下载器缺少路径映射接口，已停止清理')
        return service

    @staticmethod
    def _torrent_id(torrent) -> str:
        return str(value(torrent, 'hash') or value(torrent, 'hashString')
                   or value(torrent, 'hash_string') or '').lower()

    @classmethod
    def torrent_snapshot(cls, name: str, torrent_hash: str) -> dict:
        """Read exact torrent identity and map every member into MP local paths."""
        if not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', torrent_hash):
            raise ValueError('拒绝不明确的下载任务标识')
        service = cls._download_service(name)
        binding = fingerprint([name, service.type, plain(service.config)])
        torrents, error = service.instance.get_torrents(ids=torrent_hash)
        if error or torrents is None:
            raise RuntimeError(f'下载器查询失败，不能视为任务不存在：{name}')
        if not torrents:
            return {'exists': False, 'binding': binding}
        if len(torrents) != 1 or cls._torrent_id(torrents[0]) != torrent_hash:
            raise RuntimeError('下载器未返回唯一匹配的种子任务')
        torrent = torrents[0]
        save = str(value(torrent, 'save_path') or value(torrent, 'download_dir') or '')
        if not Path(save).is_absolute() or '..' in Path(save).parts:
            raise ValueError('下载器未返回绝对保存路径')

        def mapped(path):
            result = service.module.normalize_return_path(Path(path), downloader=name)
            p = Path(result)
            if not p.is_absolute() or '..' in p.parts:
                raise ValueError('下载器路径映射不是明确的本地路径')
            return str(p)

        local_save = mapped(save)
        members = service.instance.get_files(tid=torrent_hash)
        if not members:
            raise RuntimeError('下载器文件清单查询失败或为空，已停止清理')
        files = []
        for member in members:
            filename, size = value(member, 'name'), value(member, 'size')
            relative = Path(str(filename or ''))
            if (not filename or relative.is_absolute() or '..' in relative.parts
                    or chr(92) in str(filename) or not isinstance(size, int) or isinstance(size, bool) or size < 0):
                raise ValueError('下载任务包含不明确的相对文件名或文件大小')
            path = mapped(Path(save) / relative)
            if Path(path) == Path(local_save) or not Path(path).is_relative_to(local_save):
                raise ValueError('下载器文件映射逃出其保存目录，已停止')
            files.append({'path': path, 'size': size})
        if len({x['path'] for x in files}) != len(files):
            raise ValueError('下载器文件映射产生重复路径，已停止')
        return {'exists': True, 'binding': binding,
                'save_path': local_save, 'files': sorted(files, key=lambda x: x['path'])}

    @classmethod
    def detach_torrent(cls, name: str, torrent_hash: str) -> None:
        """Remove only the exact task, never delegate data deletion to a client."""
        service = cls._download_service(name)
        if not service.instance.delete_torrents(delete_file=False, ids=torrent_hash):
            raise RuntimeError(f'下载器未接受移除任务请求：{name}')

    @classmethod
    def ensure_cleanup_exclusive(cls, plan: dict) -> None:
        """Protect data referenced by another torrent, including cross-seed hardlinks."""
        from app.sdk.services import DownloaderHelper
        services = DownloaderHelper().get_services()
        planned = {(t['name'], t['hash']) for t in plan['torrents'] if t['state'] != 'removed'}
        paths = {x['path'] for x in plan['files']}
        inodes = {(p.stat().st_dev, p.stat().st_ino) for raw in paths if (p := Path(raw)).exists()}
        for name in services:
            service = cls._download_service(name)
            torrents, error = service.instance.get_torrents()
            if error or torrents is None:
                raise RuntimeError('无法确认其他做种任务的文件引用，已停止清理')
            for torrent in torrents:
                tid = cls._torrent_id(torrent)
                if (name, tid) in planned:
                    continue
                snapshot = cls.torrent_snapshot(name, tid)
                if not snapshot.get('exists'):
                    continue
                for member in snapshot['files']:
                    p = Path(member['path'])
                    if str(p) in paths or (p.exists() and (p.stat().st_dev, p.stat().st_ino) in inodes):
                        raise ValueError('存在其他下载/做种任务引用本季文件，已保留，需先处理关联任务')

    @staticmethod
    def check_cms(config: dict) -> str:
        """Check the existing plugin and directed event capability without sending."""
        from app.sdk.events import eventmanager
        from app.schemas.types import EventType
        if not (config and config.get('enabled') is True and config.get('cms_domain') and config.get('cms_api_token')):
            raise RuntimeError('CMS通知V3未启用或配置不完整，请检查该插件配置')
        handler = 'app.plugins.cmsnotify.CMSNotify.monitor'
        if (not callable(getattr(eventmanager, 'broadcast_handler_ids', None))
                or not callable(getattr(eventmanager, 'send_event_strict', None))):
            raise RuntimeError('MP缺少定向事件通知接口，未通知CMS')
        if handler not in eventmanager.broadcast_handler_ids(EventType.TransferComplete):
            raise RuntimeError('CMS通知V3事件监听未就绪，稍后重试')
        return handler

    @classmethod
    def notify_cms(cls, job: dict, config: dict, active=lambda: True) -> None:
        """Deliver one verified-season copy result only to the existing CMS plugin.

        This is a completion notification for real storage copies, not a request
        to scrape/transfer and not a fabricated native transfer-history record.
        The CMS plugin retains its own credentials, batching and notification mode.
        """
        from app.sdk.events import TransferResultContractData, eventmanager
        from app.schemas.file import FileItem
        from app.schemas.transfer import TransferInfo
        from app.schemas.types import EventType
        handler = cls.check_cms(config)
        manifest = job.get('manifest') or []
        if not manifest or not all(x.get('verified') for x in manifest):
            raise ValueError('本季视频尚未全部上传确认，不能通知CMS')
        remote_items = []
        for item in manifest:
            if not active():
                raise Cancelled()
            remote = cls.remote_item(item['target'])
            if not cls.matches(remote, item['target'], item['size']):
                raise ValueError('115视频未全部确认完整，不能通知CMS')
            remote_items.append(FileItem.model_validate(remote))
        last = remote_items[-1]
        parent = PurePosixPath(last.path).parent
        folder = FileItem(storage='u115', type='dir', path=str(parent), name=parent.name)
        result = TransferInfo(success=True, target_diritem=folder, target_item=last,
            transfer_type='copy', file_count=len(manifest), total_size=sum(x['size'] for x in manifest),
            file_list=[x['source'] for x in manifest], file_list_new=[x['target'] for x in manifest],
            need_scrape=False, need_notify=False, message='完结剧集转存115：整季视频存储上传已确认完整')
        payload = TransferResultContractData(transferinfo=result,
            idempotency_key='completed115transfer:' + fingerprint([job['id'], [x['target'] for x in manifest]]))
        if not active():
            raise Cancelled()
        eventmanager.send_event_strict(EventType.TransferComplete, payload, handler_id=handler)

    @classmethod
    def fallback_season(cls, title: str, season: int, media_id: str) -> dict | None:
        """Query Bangumi public API then host DoubanChain when TMDB metadata is incomplete.

        Always degrades to None on network/API errors so the primary TMDB path stays resilient.
        """
        if not title or season <= 0:
            return None
        result = cls._bangumi_season(title, season)
        if result:
            return result
        return cls._douban_season(title, season)

    @staticmethod
    def _bangumi_season(title: str, season: int) -> dict | None:
        """Best-effort exact-title lookup on Bangumi v0 public API (standard library only)."""
        import json
        import re
        from datetime import date
        from urllib.parse import urlencode
        from urllib.request import Request, urlopen

        headers = {'User-Agent': 'MoviePilot-Completed115Transfer/0.3.2', 'Content-Type': 'application/json'}
        keyword = title if season == 1 else f'{title} 第{season}季'
        try:
            body = json.dumps({'keyword': keyword, 'filter': {'type': [2, 6]}}).encode('utf-8')
            req = Request('https://api.bgm.tv/v0/search/subjects?limit=8', data=body, headers=headers, method='POST')
            with urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except Exception:
            return None

        def norm(text: str) -> str:
            return re.sub(r'[\s:：·\-—_!！?？,，.。/\\()（）\[\]【】]+', '', str(text or '')).lower()

        target_norms = {norm(keyword)}
        if season == 1:
            target_norms.add(norm(title))
            target_norms.add(norm(f'{title}第一季'))
        else:
            target_norms.add(norm(f'{title}{season}'))
            target_norms.add(norm(f'{title}Season{season}'))

        subject = None
        for item in data.get('data') or []:
            names = {norm(item.get('name')), norm(item.get('name_cn'))}
            if names & target_norms:
                subject = item
                break
        if not subject:
            return None
        subject_id = subject.get('id')
        total = subject.get('total_episodes') or subject.get('eps') or 0
        if not isinstance(total, int) or not 0 < total <= 1000 or not subject_id:
            return None

        dates: list[list] = []
        try:
            offset, episodes = 0, []
            while offset < total:
                qs = urlencode({'subject_id': subject_id, 'type': 0, 'limit': 100, 'offset': offset})
                req = Request(f'https://api.bgm.tv/v0/episodes?{qs}', headers=headers)
                with urlopen(req, timeout=8) as resp:
                    page = json.loads(resp.read().decode('utf-8'))
                batch = page.get('data') or []
                if not batch:
                    break
                episodes.extend(batch)
                offset += len(batch)
                if len(batch) < 100:
                    break
            ep_map = {}
            for ep in episodes:
                num = ep.get('ep') or ep.get('sort')
                if isinstance(num, (int, float)) and int(num) == num and 0 < int(num) <= total:
                    ep_map[int(num)] = ep.get('airdate') or ''
            if len(ep_map) == total:
                parsed = []
                for num in sorted(ep_map):
                    air = date.fromisoformat(ep_map[num])
                    parsed.append([num, air.isoformat()])
                dates = parsed
        except Exception:
            dates = []
        return {'required': list(range(1, total + 1)), 'dates': dates, 'source': 'bangumi'}

    @staticmethod
    def _douban_season(title: str, season: int) -> dict | None:
        """Best-effort episode count lookup via host DoubanChain."""
        try:
            from app.chain.douban import DoubanChain
            info = DoubanChain().match_doubaninfo(name=title, mtype='电视剧', season=season)
            if not info:
                return None
            count = value(info, 'episodes_count') or value(info, 'total_episodes')
            if isinstance(count, str) and count.isdigit():
                count = int(count)
            if isinstance(count, int) and not isinstance(count, bool) and 0 < count <= 1000:
                return {'required': list(range(1, count + 1)), 'dates': [], 'source': 'douban'}
        except Exception:
            return None
        return None
