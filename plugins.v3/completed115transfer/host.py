"""MoviePilot V3 adapter; plan native paths and upload exactly one video at a time."""
from __future__ import annotations

import inspect
from pathlib import Path, PurePosixPath
from typing import Any

from .logic import Cancelled, VIDEO_EXTENSIONS, directory_key, plain, remote_path, value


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
        from app.sdk.queries import list_transfer_history
        required = {'fileitem', 'target_directory', 'transfer_type', 'background', 'preview', 'force', 'scrape', 'continue_callback'}
        if not required.issubset(inspect.signature(TransferChain.do_transfer).parameters):
            raise RuntimeError('当前MP缺少所需V3整理接口，请更新MP后再启用')
        if not callable(list_transfer_history) or not hasattr(StorageChain, 'get_file_item_strict'):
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
