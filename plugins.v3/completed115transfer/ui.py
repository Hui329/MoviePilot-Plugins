"""Native Vuetify configuration and task-report components."""
from __future__ import annotations

from .logic import STATE_LABELS, directory_key

DEFAULTS = {
    'enabled': False, 'watch_subscriptions': True,
    'source_directories': [], 'target_directory': '', 'wait_days': 3,
    'check_interval_minutes': 60, 'retry_interval_minutes': 60, 'max_retries': 3,
    'notify': True, 'onlyonce': False, 'retry_failed': False,
    'cleanup_after_upload': False,
    'notify_cms': True,
    'manual_job': '', 'manual_total': 0, 'manual_confirm': False,
}
UPLOAD_STATES = frozenset({'transferring', 'verifying', 'completed', 'failed', 'paused'})


def field(component: str, model: str, label: str, **props) -> dict:
    """Build standard MP form fields without a remote Vue bundle."""
    return {'component': component, 'props': {'model': model, 'label': label, **props}}


def section(title: str, content: list[dict]) -> dict:
    """Group controls in a native outlined card."""
    return {'component': 'VCard', 'props': {'variant': 'outlined', 'class': 'mb-4'}, 'content': [
        {'component': 'VCardTitle', 'text': title}, {'component': 'VCardText', 'content': content},
    ]}


def form(directories: list[dict], jobs: list[dict], error: str) -> tuple[list[dict], dict]:
    """Offer existing MP local and u115 directories, plus per-library target overrides."""
    locals_ = [d for d in directories if (d.get('library_storage') or 'local') == 'local' and d.get('library_path')]
    targets = [{'title': f"{d.get('name') or '115目录'} · {d['library_path']}", 'value': directory_key(d)}
               for d in directories if d.get('library_storage') == 'u115' and d.get('library_path')]
    sources = [{'title': f"{d.get('name') or '本地库'} · {d['library_path']}", 'value': directory_key(d)} for d in locals_]
    select_props = {'item-title': 'title', 'item-value': 'value', 'variant': 'outlined', 'class': 'mb-3', 'clearable': True}
    controls = [
        section('运行方式', [field('VSwitch', 'enabled', '启用插件'),
            field('VSwitch', 'watch_subscriptions', '同步当前及新增电视剧订阅'),
            field('VSwitch', 'notify', '完成及失败通知'),
            field('VSwitch', 'notify_cms', '整季上传后联动已配置的CMS通知V3'),
            {'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal', 'text':
             '仅上传视频文件，不上传字幕、海报、NFO，也不刮削。CMS联动沿用CMS通知V3的配置及等待机制；全部视频确认完整后通知。若启用清理，则等本季清理完成后再通知，不额外填写密钥。'}}]),
        section('目录管理', [field('VSelect', 'source_directories', '订阅电视剧所在的本地媒体库', items=sources, multiple=True, chips=True, **select_props),
            field('VSelect', 'target_directory', '默认115整理目标目录', items=targets, **select_props),
            {'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal', 'text':
             '目录来自MP「目录管理」。沿用目标目录的路径和命名规则，仅上传视频；不刮削、不覆盖同名冲突文件。上传记录见本插件详情和插件日志，不写入MP整理历史。'}}]),
        section('按本地库指定115目标（可选）', [
            field('VSelect', f'target_{directory_key(d)}', f"{d.get('name') or d['library_path']} → 115（留空用默认）", items=targets, **select_props)
            for d in locals_]),
        section('上传后清理本季', [
            field('VSwitch', 'cleanup_after_upload', '整季上传确认完整后自动清理本季本地文件和做种任务'),
            {'component': 'VAlert', 'props': {'type': 'warning', 'variant': 'tonal', 'text':
             '默认关闭。仅对打开此开关后首次纳入跟踪的订阅生效，不追溯旧任务。清理本季媒体库视频、下载源、已关联硬链接和本季独立目录内的刮削文件，并移除对应做种任务。保留其他季及共用剧级资料；混合种子、未知路径、其他做种任务引用或文件变化时停止清理并显示原因。CMS自行接手STRM和Emby入库。'}}]),
        section('自动检查与重试', [
            {'component': 'VRow', 'props': {'class': 'mt-1'}, 'content': [
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6, 'class': 'py-3'}, 'content': [
                    field('VTextField', model, label, type='number', min=minimum, max=maximum,
                          variant='outlined', density='comfortable', **{'hide-details': 'auto', 'class': 'mb-2'})
                ]} for model, label, minimum, maximum in (
                    ('wait_days', '末集播出后等待天数', 0, 30),
                    ('check_interval_minutes', '检查间隔（分钟，至少5）', 5, 10080),
                    ('max_retries', '失败后的额外重试次数', 0, 20),
                    ('retry_interval_minutes', '失败重试间隔（分钟）', 5, 10080),
                )
            ]},
            {'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal', 'class': 'mt-3', 'text':
             '自动转存还要求两次一致的TMDB季集数据，复查间隔至少24小时。TMDB未明确日期、集数不一致、缺集或特别篇均等待处理。'}}]),
        section('修正插件中等待处理的任务（可选）', [
            field('VSelect', 'manual_job', '选择已进入插件且尚未上传完成的任务', items=[
                {'title': f"{j['title']} · 第{j['season']}季 · {state_label(j)}", 'value': j['id']}
                for j in jobs if j.get('origin') == 'subscribe' and not j.get('tracking_stopped')
                and j['state'] not in ('checking', 'transferring', 'verifying', 'completed', 'cancelled')], **select_props),
            field('VTextField', 'manual_total', '正确总集数（0使用TMDB；数据错误时填写）', type='number', min=0, max=1000,
                  variant='outlined', **{'class': 'mt-3 mb-3'}),
            field('VSwitch', 'manual_confirm', '保存后确认本季完结并立即处理所选任务'),
            {'component': 'VAlert', 'props': {'type': 'warning', 'variant': 'tonal', 'text':
             '可修正当前正在跟踪、尚未上传完成的订阅任务，包含MP中仍在追更的订阅。手动确认跳过播出日期、等待天数及24小时复查；仍检查本地集号和115文件。已删除的订阅不能确认。正常自动运行无需使用。'}}]),
        section('立即操作（保存后执行，开关自动复位）', [field('VSwitch', 'onlyonce', '立即同步订阅并检查完结'),
            field('VSwitch', 'retry_failed', '重新尝试上传、清理或CMS联动失败/暂停的任务'),
            {'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal', 'text':
             '立即同步MP当前电视剧订阅并检查已有任务，不扫描全部历史、不跳过等待条件。手动删除后停止跟踪，MP正常完成后继续等待完结。重试只重置仍在跟踪的失败任务；上传已完成时只重试清理或CMS联动，不重新上传。'}}]),
    ]
    if error:
        controls.insert(0, {'component': 'VAlert', 'props': {'type': 'error', 'text': error}})
    defaults = dict(DEFAULTS)
    defaults.update({f'target_{directory_key(d)}': '' for d in locals_})
    return [{'component': 'VForm', 'content': controls}], defaults


def state_label(job: dict) -> str:
    """Present upload outcomes without exposing internal preparation phases."""
    if job.get('origin') == 'history':
        return '已停用'
    if job.get('tracking_stopped') and job.get('state') != 'completed':
        return '已停止跟踪'
    labels = {'pending': '等待自动检查', 'checking': '检查完结条件',
              'simulated': '等待自动处理', 'transferring': '上传中', 'verifying': '上传中',
              'completed': '上传完成', 'failed': '上传失败，等待重试', 'paused': '已暂停，重试次数已用完',
              'cancelled': '已停止跟踪'}
    state = job.get('state', 'pending')
    return labels.get(state, STATE_LABELS.get(state, state))


def file_result(job: dict, item: dict) -> str:
    """Use persisted file progress; never imply that every queued file is uploading."""
    if job.get('origin') == 'history':
        return '已停用'
    if job.get('tracking_stopped'):
        return '已上传' if item.get('verified') else '已停止跟踪'
    state = job.get('state', 'pending')
    if state in UPLOAD_STATES and item.get('verified'):
        return '115已存在' if item.get('skipped_existing') else '已上传'
    if state in ('transferring', 'verifying'):
        if job.get('current_source') and item.get('source') == job['current_source']:
            return '确认上传结果' if state == 'verifying' else '上传中'
        return '等待上传'
    if state in ('failed', 'paused', 'completed'):
        return '未完成'
    return '检查中' if state == 'checking' else '等待自动处理'


def page(jobs: list[dict], error: str, pending_subscriptions: list[dict] | None = None,
         plugin_id: str = 'Completed115Transfer', enabled: bool = False,
         subscriptions: list[dict] | None = None) -> list[dict]:
    """Display automatic upload progress and outcomes without interactive task steps."""
    content = [{'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal', 'text':
                '同步MP当前及新增电视剧订阅；手动删除后停止跟踪，正常完成后继续等待完结。'
                '本季确认完结且本地视频齐全后仅上传视频至115，不刮削。'
                '上传记录在本插件及插件日志中，不写入MP整理历史。清理仅对已启用清理的新任务执行，重新打开详情可查看进度。'}}]
    if error:
        content.append({'component': 'VAlert', 'props': {'type': 'error', 'text': error}})
    if not enabled:
        content.append({'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal',
                        'text': '插件当前未启用，启用后会自动处理符合条件的订阅任务。'}})
    if subscriptions:
        active = sum(x.get('status') == 'active' for x in subscriptions)
        finished = sum(x.get('status') == 'completed' for x in subscriptions)
        content.append({'component': 'div', 'props': {'class': 'mb-3'},
                        'text': f'正在订阅：{active}项 · 正常完成后继续处理：{finished}项'})
    if pending_subscriptions:
        content.append(section('订阅已完成，等待本地整理完成', [
            {'component': 'div', 'text': f"{item['title']} · 第{item['season']}季"}
            for item in pending_subscriptions]))
    if not jobs:
        content.append({'component': 'VAlert', 'props': {'type': 'info', 'text': '暂无任务。启用后会同步MP当前电视剧订阅，新增订阅自动加入。'}})
    for job in sorted(jobs, key=lambda j: j.get('updated_at', 0), reverse=True):
        uploading = job['state'] in UPLOAD_STATES
        # A prior attempt's manifest is retained for history, but it does not
        # describe the current local files until a new upload attempt is ready.
        items = (job.get('manifest') or job.get('files') or []) if uploading else (job.get('files') or [])
        completed = sum(bool(item.get('verified')) for item in items) if uploading else 0
        summary = state_label(job)
        if items:
            if job.get('origin') != 'history' and uploading:
                summary += f' · 已完成{completed}/{len(items)}个视频'
            else:
                summary += f' · 本地{len(items)}个视频'
        elif job.get('origin') != 'history':
            summary += ' · 尚未发现本地视频'
        rows = [{'component': 'tr', 'content': [
            {'component': 'td', 'text': str(item.get('source', '')).replace('\\', '/').rsplit('/', 1)[-1] or '未命名视频',
             'props': {'class': 'text-break'}},
            {'component': 'td', 'text': ','.join(map(str, item.get('episodes', [])))},
            {'component': 'td', 'text': file_result(job, item)},
        ]} for item in items]
        details = [{'component': 'div', 'text': summary, 'props': {'class': 'mb-2'}}]
        if job.get('tracking_stopped'):
            details.append({'component': 'div', 'text': '订阅已移除，已停止跟踪；已上传的文件和记录保留。',
                            'props': {'class': 'text-caption mb-2'}})
        cleanup = job.get('cleanup') or {}
        if job['state'] == 'completed':
            cms = job.get('cms_notify') or {}
            if cms:
                details.append({'component': 'div', 'text': cms.get('message') or '等待CMS联动',
                                'props': {'class': 'text-caption mb-2'}})
            labels = {'pending': '等待本地清理', 'running': '本地清理中', 'completed': '本地清理完成',
                      'failed': '上传完成，清理失败待重试', 'paused': '上传完成，清理已暂停', 'disabled': '本地文件保留'}
            label = labels.get(cleanup.get('state'), '本地文件保留')
            plan = cleanup.get('plan') or {}
            files = plan.get('files') or []
            progress = f" · 已清理{sum(x.get('state') == 'deleted' for x in files)}/{len(files)}个本地文件" if files else ''
            details.append({'component': 'div', 'text': label + progress, 'props': {'class': 'mb-2'}})
            if cleanup.get('message') and cleanup.get('state') != 'disabled':
                details.append({'component': 'div', 'text': cleanup['message'], 'props': {'class': 'text-caption mb-2'}})
        if job.get('origin') == 'history':
            details.append({'component': 'div', 'text': '旧版全库扫描任务已停用，仅跟踪当前及正常完成的电视剧订阅。',
                            'props': {'class': 'text-caption mb-2'}})
        elif job['state'] in ('waiting_metadata', 'waiting_complete', 'waiting_stability', 'failed', 'paused') and job.get('message'):
            details.append({'component': 'div', 'text': job['message'], 'props': {'class': 'text-caption mb-2'}})
        if rows:
            details.append({'component': 'VTable', 'props': {'density': 'compact'}, 'content': [
                {'component': 'thead', 'content': [{'component': 'tr', 'content': [
                    {'component': 'th', 'text': label} for label in ('文件', '集号', '上传状态')]}]},
                {'component': 'tbody', 'content': rows},
            ]})
        content.append(section(f"{job['title']} · 第{job['season']}季", details))
    return content
