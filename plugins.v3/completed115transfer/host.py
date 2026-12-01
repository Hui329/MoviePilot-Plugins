"""MoviePilot V3 public SDK adapter; all transfers go through the native chain."""
from __future__ import annotations

import inspect
from pathlib import Path, PurePosixPath
from typing import Any

from .logic import VIDEO_EXTENSIONS, directory_key, plain, validate_preview, value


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
        required = {'fileitem', 'target_directory', 'transfer_type', 'background', 'preview', 'force', 'continue_callback'}
        if not required.issubset(inspect.signature(TransferChain.do_transfer).parameters):
            raise RuntimeError('当前MP缺少所需V3整理接口，请更新MP后再启用')
        if not callable(list_transfer_history) or not hasattr(StorageChain, 'get_file_item_strict'):
            raise RuntimeError('当前MP缺少V3只读历史或严格存储查询接口，请更新MP')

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
    def _transfer(source: dict, media_id: str, season: int, target: dict, preview: bool,
                  include_sidecar: bool, active) -> tuple[bool, Any]:
        """Call the stable native chain synchronously from a host scheduler worker."""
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
            background=False, manual=False, force=True, preview=preview, reorganize=False,
            sync_extra_files=include_sidecar, continue_callback=active,
        )

    @classmethod
    def preview(cls, source: dict, media_id: str, season: int, target: dict, include_sidecar: bool, active) -> dict:
        """Return the native preview entry for this video; allow only sidecars beside it.

        For a single video MP also plans same-name subtitles/audio and, with extra-file
        sync on, standard cover images from the same folder, so the preview may hold
        several entries. Any other video, or any failed entry, still stops the task.
        """
        success, result = cls._transfer(source, media_id, season, target, True, include_sidecar, active)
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
        failed = [item for item in items if not item.get('success') and not item.get('overwrite_skipped')]
        if failed:
            raise RuntimeError('MP整理预览失败：' + '；'.join(
                f"{Path(str(item.get('source') or '')).name} {item.get('message') or '未知原因'}" for item in failed[:3]))
        if not success and not any(item.get('overwrite_skipped') for item in items):
            raise RuntimeError(f'MP整理预览失败：{result.get("message") or "未确认成功"}')
        return main[0], items

    @staticmethod
    def _names(items: list[dict]) -> str:
        """Short file-name list for logs; full paths stay in the task manifest."""
        names = [Path(str(item.get('source') or '?')).name for item in items[:5]]
        return '、'.join(names) + ('等' if len(items) > 5 else '') if names else '无'

    @classmethod
    def copy(cls, source: dict, media_id: str, season: int, target: dict, include_sidecar: bool, active) -> None:
        """Execute native copying; a submitted/queued task is never reported as done."""
        success, result = cls._transfer(source, media_id, season, target, False, include_sidecar, active)
        if not success:
            message = str(result.get('message') if isinstance(result, dict) else result) or 'MP原生整理未确认成功'
            # MP can copy the video successfully but report the entire batch as
            # failed when a shared cover already exists. Only reconcile complete
            # (untruncated) errors matching freshly confirmed non-video skips.
            # Other failures and unconfirmed/queued video uploads remain errors.
            if include_sidecar and active():
                preview_ok, preview = cls._transfer(source, media_id, season, target, True, include_sidecar, active)
                main, items = cls._checked_preview(source, preview_ok, preview)
                skipped = {f"{Path(str(item['source'])).name} {item['message']}" for item in items
                           if item is not main and item.get('overwrite_skipped') and item.get('message')}
                errors = message.split('、')
                if len(errors) <= 2 and all(error in skipped for error in errors) and main.get('overwrite_skipped'):
                    path = validate_preview(main, source, season, target['library_path'])
                    if (path == source.get('target')
                            and cls.matches(cls.remote_item(path), path, source.get('size')) and active()):
                        return
            raise RuntimeError(message)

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
