"""Exact, journaled season cleanup; no recursive deletes or title searches."""
from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit

from .logic import Cancelled, VIDEO_EXTENSIONS, file_signature, numbers

SIDECARS = frozenset({'.nfo', '.jpg', '.jpeg', '.png', '.webp', '.tbn', '.bmp', '.gif',
    '.srt', '.ass', '.ssa', '.sub', '.idx', '.vtt', '.sup', '.txt', '.xml', '.bif',
    '.mka', '.aac', '.ac3', '.dts', '.flac', '.mp3', '.lrc', '.sfv'})


class StrmPending(ValueError):
    """Local STRM files for this season are not yet complete."""


def _strm_tmdb_from_name(name: str) -> str | None:
    match = re.search(r'[\{\[]\s*tmdb(?:id)?\s*[=:-]\s*([1-9]\d*)\s*[\}\]]', name, re.I)
    return match.group(1) if match else None


def _strm_tmdb_from_nfo(series_dir: Path) -> str | None:
    nfo = series_dir / 'tvshow.nfo'
    try:
        if nfo.is_symlink() or not nfo.is_file():
            return None
        st = nfo.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > 512 * 1024:
            return None
        text = nfo.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return None
    for pattern in (
        r'<tmdbid>\s*([1-9]\d*)\s*</tmdbid>',
        r'<uniqueid\b[^>]*\btype\s*=\s*["\']tmdb["\'][^>]*>\s*([1-9]\d*)\s*</uniqueid>',
    ):
        match = re.search(pattern, text, re.I)
        if match:
            return match.group(1)
    return None


def _strm_episodes(filename: str, season: int) -> set[int]:
    stem = Path(filename).stem
    result: set[int] = set()
    for match in re.finditer(
        r'(?:^|[^a-zA-Z0-9])S0*(\d{1,3})((?:[._ -]?E\d{1,4})+(?:(?:-E?|-)\d{1,4})?)(?=$|[^0-9])',
        stem, re.I,
    ):
        if int(match.group(1)) != season:
            continue
        block = match.group(2)
        range_match = re.fullmatch(r'[._ -]?E0*(\d{1,4})-E?0*(\d{1,4})', block, re.I)
        if range_match:
            start, end = int(range_match.group(1)), int(range_match.group(2))
            if 0 < start <= end <= 1000 and end - start <= 100:
                result.update(range(start, end + 1))
        else:
            nums = [int(v) for v in re.findall(r'E0*(\d{1,4})', block, re.I)]
            if nums and all(0 < n <= 1000 for n in nums):
                result.update(nums)
    return result


def _read_strm_url(path: Path) -> str | None:
    try:
        if path.is_symlink():
            return None
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > 8192:
            return None
        raw = path.read_text(encoding='utf-8', errors='strict').lstrip('\ufeff').strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not raw or any(ch.isspace() for ch in raw):
        return None
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc or not parsed.path:
        return None
    return raw


def _find_strm_series_dirs(root: Path, media_id: str, active) -> list[Path]:
    """Bounded local walk (depth <= 3) matching exact TMDB ID by folder tag or tvshow.nfo."""
    tagged: list[Path] = []
    candidates: list[Path] = []
    root_depth = len(root.parts)
    for base, dirs, _ in os.walk(root, followlinks=False):
        if not active():
            raise Cancelled()
        current = Path(base)
        depth = len(current.parts) - root_depth
        clean_dirs = []
        for name in sorted(dirs):
            if name.startswith('.') or name == '@eaDir':
                continue
            child = current / name
            if child.is_symlink() or getattr(child, 'is_junction', lambda: False)():
                continue
            clean_dirs.append(name)
            if _strm_tmdb_from_name(name) == media_id:
                tagged.append(child)
            elif depth + 1 <= 3:
                candidates.append(child)
        dirs[:] = clean_dirs if depth + 1 < 3 else []
    if tagged:
        return tagged
    found: list[Path] = []
    for candidate in candidates:
        if not active():
            raise Cancelled()
        if _strm_tmdb_from_nfo(candidate) == media_id:
            found.append(candidate)
    return found


def verify_strm_season(job: dict, strm_root: str, active, *, forbidden_roots: list[str] | None = None) -> list[str]:
    """Verify every manifest episode has a valid, unique local STRM under strm_root (0 115 API calls)."""
    if not active():
        raise Cancelled()
    manifest = job.get('manifest') or []
    if not manifest or not all(x.get('verified') for x in manifest):
        raise ValueError('本季视频尚未全部确认上传，禁止清理')
    required = {e for item in manifest for e in (item.get('episodes') or [])}
    if not required or any(not isinstance(e, int) or isinstance(e, bool) or e <= 0 for e in required):
        raise ValueError('上传清单缺少有效集号，禁止清理')
    root = Path(strm_root)
    if (not root.is_absolute() or '..' in root.parts or root == Path(root.anchor)
            or not root.exists() or not root.is_dir()):
        raise ValueError(f'本地 STRM 目录不存在或无效：{strm_root}')
    for part in [*reversed(root.parents), root]:
        if part.is_symlink() or getattr(part, 'is_junction', lambda: False)():
            raise ValueError(f'本地 STRM 目录包含符号链接或跳转，已停止：{part}')
    resolved_root = root.resolve(strict=True)
    if not any(resolved_root.iterdir()):
        raise ValueError(f'本地 STRM 目录为空或未挂载：{strm_root}')
    for raw in forbidden_roots or []:
        fb = Path(raw).resolve()
        if resolved_root == fb or resolved_root.is_relative_to(fb) or fb.is_relative_to(resolved_root):
            raise ValueError('本地 STRM 目录不能与本地媒体库或下载目录重叠')
    media_id = str(job.get('media_id') or '')
    season = int(job.get('season') or 0)
    if not media_id.isdigit() or season <= 0:
        raise ValueError('任务缺少有效的 TMDB ID 或季号，无法核验本地 STRM')
    series_dirs = _find_strm_series_dirs(resolved_root, media_id, active)
    if not series_dirs:
        raise StrmPending(f'本地 STRM 目录尚未找到本剧（TMDB {media_id}），等待 CMS 同步生成')
    season_re = re.compile(r'^(?:season[ ._-]*|s)0*' + str(season) + r'(?:$|[^\d])', re.I)
    season_dirs: list[Path] = []
    for sdir in series_dirs:
        for child in sorted(sdir.iterdir()):
            if (child.is_dir() and not child.is_symlink()
                    and not getattr(child, 'is_junction', lambda: False)()
                    and season_re.match(child.name)):
                season_dirs.append(child)
    if not season_dirs:
        raise StrmPending(f'本地 STRM 尚未生成第 {season} 季目录，等待 CMS 同步')
    best_missing: list[int] | None = None
    duplicate_error = False
    bad_count = 0
    for sdir in season_dirs:
        if not active():
            raise Cancelled()
        covered: dict[int, tuple[str, str]] = {}
        invalid_here = 0
        for entry in sorted(sdir.iterdir()):
            if entry.suffix.lower() != '.strm':
                continue
            eps = _strm_episodes(entry.name, season)
            if not eps:
                continue
            url = _read_strm_url(entry)
            if not url:
                invalid_here += 1
                continue
            for ep in eps:
                covered.setdefault(ep, (str(entry), url))
        missing = sorted(required - set(covered))
        if not missing:
            used = {covered[ep][0]: covered[ep][1] for ep in required}
            if len(set(used.values())) == len(used):
                return sorted(used)
            duplicate_error = True
        else:
            bad_count = max(bad_count, invalid_here)
            if best_missing is None or len(missing) < len(best_missing):
                best_missing = missing
    if duplicate_error:
        raise ValueError(f'本地第 {season} 季 STRM 存在重复播放地址，未继续清理')
    if bad_count and best_missing:
        raise StrmPending(f'本地 STRM 存在无效链接且缺少第 {season} 季集号：{best_missing}')
    raise StrmPending(f'本地 STRM 尚未齐全，缺少第 {season} 季集号：{best_missing}')


def guard(raw: str, boundary: str, *, missing: bool = False) -> Path:
    """Reject traversal, symlinks/junctions and filesystem-wide boundaries."""
    path, root = Path(raw), Path(boundary)
    if (not path.is_absolute() or not root.is_absolute() or '..' in path.parts
            or '..' in root.parts or root == Path(root.anchor)
            or path == root or not path.is_relative_to(root)):
        raise ValueError(f'清理路径不在已确认目录内：{raw}')
    for part in [*reversed(path.parents), path]:
        try:
            st = part.lstat()
        except FileNotFoundError as exc:
            if missing and part == path:
                continue
            raise FileNotFoundError(f'清理路径已不存在：{part}') from exc
        if stat.S_ISLNK(st.st_mode) or getattr(part, 'is_junction', lambda: False)():
            raise ValueError(f'清理路径包含符号链接或目录跳转，已保留：{part}')
    if path.resolve() != path or root.resolve() != root:
        raise ValueError(f'清理路径身份不明确：{raw}')
    return path


def root_for(path: str, roots: list[str]) -> str:
    """Select the narrowest configured local root, never guess by filename."""
    matches = [r for r in roots if Path(path).is_relative_to(Path(r)) and Path(path) != Path(r)]
    if not matches:
        raise ValueError(f'源文件不在MP已配置的本地下载目录内：{path}')
    return str(max(map(Path, matches), key=lambda p: len(p.parts)))


def digest(path: Path, active, *, cloud_sha1: bool = False) -> str:
    """Compare copied sources by content; hardlinks need no full-file reads."""
    result = hashlib.sha1(usedforsecurity=False) if cloud_sha1 else hashlib.sha256()
    with path.open('rb') as handle:
        while block := handle.read(8 * 1024 * 1024):
            if not active():
                raise Cancelled()
            result.update(block)
    return result.hexdigest()


def tree_files(path: Path, root: str) -> set[str]:
    """Inventory a proven season/package directory without following links."""
    guard(str(path), root)
    found = set()
    def fail(error):
        raise error
    for base, dirs, files in os.walk(path, followlinks=False, onerror=fail):
        for name in dirs + files:
            child = guard(str(Path(base) / name), root)
            if name in files:
                if not stat.S_ISREG(child.lstat().st_mode):
                    raise ValueError(f'目录中存在非普通文件：{child}')
                found.add(str(child))
    return found


def build_plan(job: dict, histories: list[dict], directories: list[dict], gateway, active,
               *, history_hashes: dict | None = None, strm_verified: bool = False) -> dict:
    """Freeze all affected local files before touching a task or a hardlink."""
    manifest = job.get('manifest') or []
    if not manifest or not all(x.get('verified') for x in manifest):
        raise ValueError('本季视频尚未全部确认上传，不能清理')
    library = str(Path(gateway.source_directory(job['source_key'], directories)['library_path']))
    downloads = list({str(Path(d['download_path'])) for d in directories
                      if (d.get('storage') or 'local') == 'local' and d.get('download_path')})
    rows = {h['id']: h for h in histories if h.get('id') is not None}
    items, groups, trees = {}, {}, {}

    def add(raw, root, kind):
        p = guard(str(raw), root)
        if not stat.S_ISREG(p.lstat().st_mode):
            raise ValueError(f'不是可清理的普通文件：{p}')
        items.setdefault(str(p), {'path': str(p), 'root': root, 'kind': kind,
                                 'signature': file_signature(p), 'state': 'pending'})
        return p

    for video in manifest:
        if not active():
            raise Cancelled()
        dest = add(video['source'], library, 'library_video')
        expected = video['signature']
        current = file_signature(dest)
        if str(dest) != video['resolved_source'] or items[str(dest)]['signature'] != current:
            raise ValueError(f'上传后本地视频路径或身份已变化：{dest}')
        if history_hashes:
            # Device numbers may change on NAS remount. Still require the exact same inode,
            # timestamp and size, plus a byte-content check against the live 115 object.
            if (not (job.get('cleanup') or {}).get('manual')
                    or dict(expected, dev=current['dev']) != current
                    or not history_hashes.get(str(dest))
                    or digest(dest, active, cloud_sha1=True) != history_hashes[str(dest)]
                    or file_signature(dest) != current):
                raise ValueError(f'本地视频身份或内容与上传记录不一致，已停止补清理：{dest.name}')
        elif strm_verified:
            # Local STRM confirmed every episode; allow NAS remount device-id changes while
            # still requiring the exact same inode, nanosecond timestamp and byte size.
            if dict(expected, dev=current['dev']) != current or file_signature(dest) != current:
                raise ValueError(f'上传后本地视频已变化：{dest}')
        elif current != expected:
            raise ValueError(f'上传后本地视频已变化：{dest}')
        row = rows.get(video.get('history_id'))
        if (not row or not row.get('status') or gateway.identity(row) != ('themoviedb', job['media_id'])
                or numbers(row.get('seasons'), 'S') != {job['season']}
                or numbers(row.get('episodes'), 'E') != set(video['episodes'])
                or row.get('dest') != str(dest) or row.get('src_storage') != 'local'):
            raise ValueError(f'缺少准确的本季下载源整理记录，已保留：{dest.name}')
        src = str(row.get('src') or '')
        source = add(src, root_for(src, downloads), 'download_video')
        before = file_signature(source)
        if before['size'] != video['size'] or (not os.path.samefile(source, dest)
                and digest(source, active) != digest(dest, active)):
            raise ValueError(f'下载源与已上传视频内容不一致：{source}')
        if before != file_signature(source) or file_signature(dest) != current:
            raise ValueError('文件校验期间发生变化，已停止清理')
        name, torrent_hash = row.get('downloader'), str(row.get('download_hash') or '').lower()
        if not name or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', torrent_hash):
            raise ValueError('整理历史缺少准确的下载器名称或种子哈希，已保留本地文件')
        group = groups.setdefault((name, torrent_hash), {'name': name, 'hash': torrent_hash, 'sources': set()})
        group['sources'].add(str(source))
        season_dir = next((p for p in dest.parents if p != Path(library) and p.is_relative_to(library)
                           and re.fullmatch(r'(?:season[ ._-]*|s)0*' + str(job['season']), p.name, re.I)), None)
        if season_dir:
            trees[str(season_dir)] = library
        else:
            for p in dest.parent.iterdir():
                if p.name.startswith(dest.stem + '.') and p.suffix.lower() in SIDECARS:
                    add(p, library, 'sidecar')

    # A season pack may reference files also present in single-episode tasks.
    # Admit only exact sources already bound to this uploader, downloader and season.
    approved = {}
    for group in groups.values():
        approved.setdefault(group['name'], set()).update(group['sources'])
    torrents = []
    for group in groups.values():
        snapshot = gateway.torrent_snapshot(group['name'], group['hash'])
        if not snapshot.get('exists'):
            raise ValueError('关联下载任务不存在，首次清理无法确认其完整文件范围')
        files = snapshot['files']
        videos = {f['path'] for f in files if Path(f['path']).suffix.lower() in VIDEO_EXTENSIONS}
        if not group['sources'] <= videos <= approved[group['name']]:
            raise ValueError('下载任务包含未上传的视频或其他季，已保留整个任务及本地文件')
        for entry in files:
            p = Path(entry['path'])
            if p.suffix.lower() not in VIDEO_EXTENSIONS | SIDECARS:
                raise ValueError(f'下载任务包含无法归属的文件，已保留：{p.name}')
            root = root_for(str(p), downloads)
            add(p, root, 'download_video' if str(p) in videos else 'sidecar')
            if not isinstance(entry.get('size'), int) or p.stat().st_size != entry['size']:
                raise ValueError(f'下载任务文件大小未确认：{p.name}')
        common = Path(os.path.commonpath([str(Path(f['path']).parent) for f in files]))
        base = root_for(str(next(iter(group['sources']))), downloads)
        save = Path(snapshot['save_path'])
        if common != save and common.is_relative_to(save) and common != Path(base):
            package = save / common.relative_to(save).parts[0]
            trees[str(package)] = base
        torrents.append({'name': group['name'], 'hash': group['hash'], 'snapshot': snapshot, 'state': 'pending'})

    # Series-level scraped files become exclusive only if this is the last
    # local season and every sibling is a known sidecar or a claimed season.
    season_trees = {raw for raw, root in trees.items() if root == library}
    for raw in list(season_trees):
        parent = Path(raw).parent
        if parent == Path(library) or not parent.is_relative_to(library):
            continue
        children = list(parent.iterdir())
        if all(str(p) in season_trees or (p.is_file() and p.suffix.lower() in SIDECARS) for p in children):
            trees[str(parent)] = library

    watched = []
    for tree, root in trees.items():
        members = tree_files(Path(tree), root)
        for raw in members:
            if raw not in items:
                if Path(raw).suffix.lower() not in SIDECARS:
                    raise ValueError(f'本季目录包含未上传或不明文件，已保留：{raw}')
                add(raw, root, 'sidecar')
        watched.append({'path': tree, 'root': root, 'members': sorted(members)})
    dirs = {}
    for item in items.values():
        p, root = Path(item['path']).parent, Path(item['root'])
        while p.is_relative_to(root):
            st = p.stat()
            dirs[str(p)] = {'dev': st.st_dev, 'ino': st.st_ino}
            if p == root:
                break
            p = p.parent
    plan = {'version': 1, 'files': list(items.values()), 'torrents': torrents,
            'trees': watched, 'directories': dirs}
    validate_plan(plan)
    gateway.ensure_cleanup_exclusive(plan)
    return plan


def _reconcile_links(plan: dict) -> None:
    """Accept only already-gone peers of journaled unlinks and their scoped sidecars."""
    if not all(task['state'] == 'removed' for task in plan['torrents']):
        return
    videos = [i for i in plan['files'] if i['kind'] in ('library_video', 'download_video')]
    removed = [i['signature'] for i in videos if i['state'] in ('deleting', 'deleted')
               and not os.path.lexists(i['path'])]
    if not removed:
        return
    # A paired hardlink shares the full signature. Another episode must never be inferred.
    affected = set()
    for item in videos:
        path = Path(item['path'])
        if item['signature'] in removed and not os.path.lexists(path):
            item['state'] = 'deleted'
            affected.add(path.parent)
            if item['kind'] == 'library_video' and str(path.parent.parent) != item['root']:
                affected.add(path.parent.parent)
    for item in plan['files']:
        if (item['kind'] == 'sidecar' and Path(item['path']).parent in affected
                and not os.path.lexists(item['path'])):
            item['state'] = 'deleted'


def _directory_present(plan: dict, raw: str, roots: set[str]) -> bool:
    """Only accept a vanished non-root whose entire subtree is accounted for."""
    p = Path(raw)
    try:
        st = p.lstat()
    except FileNotFoundError:
        if raw in roots or not all(t['state'] == 'removed' for t in plan['torrents']):
            raise
        members = [i for i in plan['files'] if p in Path(i['path']).parents]
        if not members or any(i['state'] != 'deleted' or os.path.lexists(i['path']) for i in members):
            raise
        return False
    if not stat.S_ISDIR(st.st_mode) or getattr(p, 'is_junction', lambda: False)():
        raise ValueError(f'清理目录已变成链接或非目录：{raw}')
    if {'dev': st.st_dev, 'ino': st.st_ino} != plan['directories'][raw]:
        raise ValueError(f'清理目录已被替换：{raw}')
    return True


def validate_plan(plan: dict) -> None:
    """Retry only the read-only checks if a monitor removes a path mid-pass."""
    if plan.get('version') != 1 or not plan.get('files') or not plan.get('torrents'):
        raise ValueError('清理清单不完整，已停止')
    try:
        _validate_snapshot(plan)
    except FileNotFoundError:
        if not all(t['state'] == 'removed' for t in plan['torrents']):
            raise
        _validate_snapshot(plan)


def _validate_snapshot(plan: dict) -> None:
    """Fail closed on replaced files, new members, unknown links or moved directories."""
    _reconcile_links(plan)
    roots = {str(Path(item['root'])) for item in plan['files']}
    missing_dirs = {raw for raw in plan['directories'] if not _directory_present(plan, raw, roots)}
    live, inodes = set(), {}
    for item in plan['files']:
        parent = str(Path(item['path']).parent)
        if parent in missing_dirs and item['state'] == 'deleted':
            continue
        try:
            p = guard(item['path'], item['root'], missing=True)
        except FileNotFoundError:
            # More than one folder can disappear in a single pass. Check each subtree.
            _reconcile_links(plan)
            if parent not in plan['directories'] or _directory_present(plan, parent, roots):
                raise
            missing_dirs.add(parent)
            continue
        if not p.exists():
            if item['state'] not in ('deleting', 'deleted'):
                # A concurrent hardlink monitor (e.g. RemoveLink) may unlink the paired
                # source or sidecar between the initial reconciliation and this stat.
                _reconcile_links(plan)
            if item['state'] not in ('deleting', 'deleted'):
                raise ValueError(f'清单文件意外消失，已停止：{p}')
            continue
        if item['state'] == 'deleted' or file_signature(p) != item['signature']:
            raise ValueError(f'清单文件被替换或重新出现：{p}')
        live.add(str(p))
        key = (p.stat().st_dev, p.stat().st_ino)
        inodes.setdefault(key, []).append(p)
    by_path = {i['path']: i for i in plan['files']}
    for paths in inodes.values():
        present = [p for p in paths if os.path.lexists(p)]
        if len(present) != len(paths):
            _reconcile_links(plan)
            for p in paths:
                if not os.path.lexists(p):
                    if by_path[str(p)]['state'] not in ('deleting', 'deleted'):
                        raise ValueError(f'清单文件意外消失，已停止：{p}')
                    live.discard(str(p))
            if not present:
                continue
        try:
            nlink = present[0].stat().st_nlink
        except FileNotFoundError:
            _reconcile_links(plan)
            for p in present:
                if not os.path.lexists(p):
                    if by_path[str(p)]['state'] not in ('deleting', 'deleted'):
                        raise ValueError(f'清单文件意外消失，已停止：{p}')
                    live.discard(str(p))
            present = [p for p in present if os.path.lexists(p)]
            if not present:
                continue
            nlink = present[0].stat().st_nlink
        if nlink > len(present):
            raise ValueError(f'存在清单外的硬链接，已保留文件：{present[0].name}')
    for tree in plan['trees']:
        if tree['path'] in missing_dirs and not os.path.lexists(tree['path']):
            continue
        try:
            current = tree_files(Path(tree['path']), tree['root'])
        except FileNotFoundError:
            if not all(task['state'] == 'removed' for task in plan['torrents']):
                raise
            _reconcile_links(plan)
            if not _directory_present(plan, tree['path'], roots):
                continue
            current = tree_files(Path(tree['path']), tree['root'])
            live = {i['path'] for i in plan['files'] if i['state'] != 'deleted' and os.path.lexists(i['path'])}
        expected = set(tree['members']) & live
        if current != expected and current < expected:
            _reconcile_links(plan)
            live = {i['path'] for i in plan['files'] if i['state'] != 'deleted' and os.path.lexists(i['path'])}
            expected = set(tree['members']) & live
        if current != expected:
            raise ValueError(f'本季目录内容发生变化，已停止：{tree["path"]}')
    if missing_dirs:
        for root in roots:
            _directory_present(plan, root, roots)


def execute_plan(plan: dict, gateway, verify_remote, checkpoint, active) -> None:
    """Persist intent before each effect; recheck remote videos on every resume."""
    if not active():
        raise Cancelled()
    verify_remote()
    validate_plan(plan)
    gateway.ensure_cleanup_exclusive(plan)
    for task in plan['torrents']:
        current = gateway.torrent_snapshot(task['name'], task['hash'])
        if current.get('binding') != task['snapshot'].get('binding'):
            raise ValueError('下载器配置已变化，已停止清理')
        if current.get('exists'):
            if task['state'] == 'removed' or current != task['snapshot']:
                raise ValueError('下载任务已被重新添加或改动，已停止清理')
        elif task['state'] not in ('removing', 'removed'):
            raise ValueError('下载任务意外消失，已停止清理')
    for task in plan['torrents']:
        if not active():
            raise Cancelled()
        if task['state'] == 'removed':
            continue
        current = gateway.torrent_snapshot(task['name'], task['hash'])
        if current.get('binding') != task['snapshot'].get('binding'):
            raise ValueError('下载器配置已变化，已停止清理')
        if current.get('exists'):
            if current != task['snapshot']:
                raise ValueError('下载任务在清理前发生变化')
            task['state'] = 'removing'
            checkpoint()
            if not active():
                raise Cancelled()
            gateway.detach_torrent(task['name'], task['hash'])
        elif task['state'] != 'removing':
            raise ValueError('下载任务状态不明，已停止清理')
        confirmation = gateway.torrent_snapshot(task['name'], task['hash'])
        if confirmation.get('binding') != task['snapshot'].get('binding'):
            raise ValueError('下载器配置在移除任务时变化，未删除本地文件')
        if confirmation.get('exists'):
            raise ValueError('下载器尚未确认移除任务，未删除本地文件，稍后重试')
        task['state'] = 'removed'
        checkpoint()
    verify_remote()
    gateway.ensure_cleanup_exclusive(plan)
    for item in plan['files']:
        if not active():
            raise Cancelled()
        validate_plan(plan)
        if item['state'] == 'deleted':
            continue
        try:
            p = guard(item['path'], item['root'])
        except FileNotFoundError:
            # A pending path still needs proof of a paired unlink before recording success.
            validate_plan(plan)
            if item['state'] != 'deleted':
                raise
            checkpoint()
            continue
        item['state'] = 'deleting'
        checkpoint()
        if not active():
            raise Cancelled()
        try:
            guard(item['path'], item['root'])
            if file_signature(p) != item['signature']:
                raise ValueError(f'删除前文件已变化：{p}')
            p.unlink()
        except FileNotFoundError:
            if os.path.lexists(p):
                raise
        item['state'] = 'deleted'
        checkpoint()
    validate_plan(plan)
    plan['files_complete'] = True
    checkpoint()


def prune_empty(plan: dict, active) -> None:
    """Remove only empty confirmed directories, keeping configured roots intact."""
    if (not plan.get('files_complete') or not all(i['state'] == 'deleted' for i in plan['files'])
            or not all(t['state'] == 'removed' for t in plan['torrents'])):
        raise ValueError('文件清理尚未确认完成，已保留目录')
    roots = {str(Path(x['root'])) for x in plan['files']}
    for root in roots:
        _directory_present(plan, root, roots)
    for item in plan['files']:
        if os.path.lexists(item['path']):
            raise ValueError(f'清单文件重新出现，已保留：{item["path"]}')
    for raw in sorted(plan['directories'], key=lambda p: len(Path(p).parts), reverse=True):
        if not active():
            raise Cancelled()
        if raw in roots:
            continue
        try:
            p = guard(raw, root_for(raw, list(roots)))
            if _directory_present(plan, raw, roots):
                p.rmdir()
        except FileNotFoundError:
            if _directory_present(plan, raw, roots):
                raise
        except OSError as exc:
            # Shared series directories, new CMS STRM and other seasons stay.
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise
    for root in roots:
        _directory_present(plan, root, roots)
