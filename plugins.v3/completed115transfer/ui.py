"""Native Vuetify configuration and task-report components."""
from __future__ import annotations

from .logic import BUSY_STATES, STATE_LABELS, directory_key

DEFAULTS = {
    'enabled': False, 'dry_run': True, 'watch_subscriptions': True,
    'source_directories': [], 'target_directory': '', 'wait_days': 3,
    'check_interval_minutes': 60, 'retry_interval_minutes': 60, 'max_retries': 3,
    'include_sidecar': True, 'notify': True, 'onlyonce': False, 'retry_failed': False,
    'manual_job': '', 'manual_total': 0, 'manual_confirm': False,
}


def field(component: str, model: str, label: str, **props) -> dict:
    """Build standard MP form fields without a remote Vue bundle."""
    return {'component': component, 'props': {'model': model, 'label': label, **props}}


def section(title: str, content: list[dict]) -> dict:
    """Group controls in a native outlined card."""
    return {'component': 'VCard', 'props': {'variant': 'outlined', 'class': 'mb-4'}, 'content': [
        {'component': 'VCardTitle', 'text': title}, {'component': 'VCardText', 'content': content},
    ]}


def button(text: str, plugin_id: str, path: str, params: dict | None = None,
           color: str = 'primary', icon: str = 'mdi-play') -> dict:
    """POST to this plugin's own API; the host refreshes the page after the call."""
    return {'component': 'VBtn', 'props': {'color': color, 'variant': 'tonal', 'size': 'small',
                                           'prepend-icon': icon, 'class': 'mr-2 mb-2'},
            'text': text, 'events': {'click': {'api': f'plugin/{plugin_id}/{path}', 'method': 'post',
                                               'params': params or {}}}}


def form(directories: list[dict], jobs: list[dict], error: str) -> tuple[list[dict], dict]:
    """Offer existing MP local and u115 directories, plus per-library target overrides."""
    locals_ = [d for d in directories if (d.get('library_storage') or 'local') == 'local' and d.get('library_path')]
    targets = [{'title': f"{d.get('name') or '115目录'} · {d['library_path']}", 'value': directory_key(d)}
               for d in directories if d.get('library_storage') == 'u115' and d.get('library_path')]
    sources = [{'title': f"{d.get('name') or '本地库'} · {d['library_path']}", 'value': directory_key(d)} for d in locals_]
    select_props = {'item-title': 'title', 'item-value': 'value', 'variant': 'outlined', 'class': 'mb-3', 'clearable': True}
    controls = [
        section('运行方式', [field('VSwitch', 'enabled', '启用插件'), field('VSwitch', 'dry_run', '试运行：只预览，不上传'),
            field('VSwitch', 'watch_subscriptions', '监听新完成的电视剧订阅'),
            field('VSwitch', 'include_sidecar', '由MP同步整理附属文件'), field('VSwitch', 'notify', '完成及失败通知')]),
        section('目录管理', [field('VSelect', 'source_directories', '扫描的本地媒体库', items=sources, multiple=True, chips=True, **select_props),
            field('VSelect', 'target_directory', '默认115整理目标目录', items=targets, **select_props),
            {'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal', 'text':
             '目录来自MP「目录管理」。沿用目标目录的分类、命名和刮削规则；首版强制复制，不删除本地文件，不覆盖同名冲突文件。'}}]),
        section('按本地库指定115目标（可选）', [
            field('VSelect', f'target_{directory_key(d)}', f"{d.get('name') or d['library_path']} → 115（留空用默认）", items=targets, **select_props)
            for d in locals_]),
        section('自动检查与重试', [
            field('VTextField', 'wait_days', '末集播出后等待天数', type='number', min=0, max=30),
            field('VTextField', 'check_interval_minutes', '检查间隔（分钟，至少5）', type='number', min=5),
            field('VTextField', 'max_retries', '失败后的额外重试次数', type='number', min=0, max=20),
            field('VTextField', 'retry_interval_minutes', '失败重试间隔（分钟）', type='number', min=5),
            {'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal', 'text':
             '自动转存还要求两次一致的TMDB季集数据，复查间隔至少24小时。TMDB未明确日期、集数不一致、缺集或特别篇均等待处理。'}}]),
        section('手动确认本季完结', [
            field('VSelect', 'manual_job', '选择订阅任务（等待本地整理记录后重新打开设置）', items=[
                {'title': f"{j['title']} · 第{j['season']}季 · {STATE_LABELS.get(j['state'], j['state'])}", 'value': j['id']}
                for j in jobs if j.get('origin') == 'subscribe' and j['state'] not in ('checking', 'transferring', 'verifying')], **select_props),
            field('VTextField', 'manual_total', '正确总集数（0使用TMDB；数据错误时填写）', type='number', min=0, max=1000),
            field('VSwitch', 'manual_confirm', '保存后确认本季完结并立即处理所选任务'),
            {'component': 'VAlert', 'props': {'type': 'warning', 'variant': 'tonal', 'text':
             '手动确认跳过播出日期、3天等待及24小时复查；仍校验本地集号和115文件。试运行开关仍然有效，想实际上传请先关闭试运行。'}}]),
        section('立即操作（保存后执行，开关自动复位）', [field('VSwitch', 'onlyonce', '立即检查已完成订阅的电视剧'),
            field('VSwitch', 'retry_failed', '重新尝试失败/暂停任务')]),
    ]
    if error:
        controls.insert(0, {'component': 'VAlert', 'props': {'type': 'error', 'text': error}})
    defaults = dict(DEFAULTS)
    defaults.update({f'target_{directory_key(d)}': '' for d in locals_})
    return [{'component': 'VForm', 'content': controls}], defaults


def job_actions(job: dict, plugin_id: str) -> list[dict]:
    """Offer only the actions the API would accept for this job's current state."""
    if job.get('origin') != 'subscribe' or job['state'] in BUSY_STATES or job['state'] == 'completed':
        return []
    actions = []
    if job['state'] in ('failed', 'paused'):
        actions.append({'component': 'div', 'props': {'class': 'mt-2'}, 'content': [
            button('重试此任务', plugin_id, 'retry', {'job_id': job['id']}, icon='mdi-restart')]})
    # Manual confirmation skips the waiting rules, so keep it behind an expandable
    # block instead of a one-click button next to retry.
    actions.append({'component': 'details', 'props': {'class': 'mt-2'}, 'content': [
        {'component': 'summary', 'text': '手动确认本季完结'},
        {'component': 'div', 'props': {'class': 'text-caption my-2'}, 'text':
         '按TMDB本季单集列表确认完结，跳过播出日期、等待天数和24小时复查；仍校验本地集号和115文件，试运行开关仍然有效。'
         'TMDB集数错误时，请在插件设置中填写正确总集数再确认。'},
        button('确认完结（按TMDB集数）', plugin_id, 'confirm',
               {'job_id': job['id'], 'confirm': True, 'total_episodes': 0}, color='warning', icon='mdi-check'),
    ]})
    return actions


def page(jobs: list[dict], error: str, pending_subscriptions: list[dict] | None = None,
         plugin_id: str = 'Completed115Transfer', enabled: bool = False) -> list[dict]:
    """Display task status, exact local-to-cloud video manifests and state-scoped actions."""
    content = [{'component': 'VAlert', 'props': {'type': 'info', 'variant': 'tonal', 'text':
                '只检查已完成订阅的电视剧，不扫描整个本地媒体库。首版只转存115并保留本地文件。'
                '可在下方直接检查、重试或确认完结；需要修正总集数时请在插件设置中操作。重新打开详情可查看最新进度。'}}]
    if error:
        content.append({'component': 'VAlert', 'props': {'type': 'error', 'text': error}})
    if enabled:
        toolbar = [button('立即检查', plugin_id, 'scan', icon='mdi-magnify')]
        if any(j.get('origin') == 'subscribe' and j['state'] in ('failed', 'paused') for j in jobs):
            toolbar.append(button('重试全部失败任务', plugin_id, 'retry', icon='mdi-restart'))
        content.append({'component': 'div', 'props': {'class': 'mb-2'}, 'content': toolbar})
    if pending_subscriptions:
        content.append(section('订阅已完成，等待所选本地库的整理历史', [
            {'component': 'div', 'text': f"{item['title']} · 第{item['season']}季 · TMDB {item['media_id']}"}
            for item in pending_subscriptions]))
    if not jobs:
        content.append({'component': 'VAlert', 'props': {'type': 'info', 'text': '暂无任务。插件只会检查启用后收到的电视剧订阅完成事件。'}})
    for job in sorted(jobs, key=lambda j: j.get('updated_at', 0), reverse=True):
        manifest = job.get('manifest', [])
        summary = f"{STATE_LABELS.get(job['state'], job['state'])} · 已核验{sum(bool(f.get('verified')) for f in manifest)}/{len(manifest)}个视频 · {job.get('message', '')}"
        rows = [{'component': 'tr', 'content': [
            {'component': 'td', 'text': item.get('source', ''), 'props': {'class': 'text-break'}},
            {'component': 'td', 'text': ','.join(map(str, item.get('episodes', [])))},
            {'component': 'td', 'text': item.get('target', '等待预览'), 'props': {'class': 'text-break'}},
            {'component': 'td', 'text': '通过' if item.get('verified') else '待核验'},
        ]} for item in (manifest or job.get('files', []))]
        content.append(section(f"{job['title']} · 第{job['season']}季", [
            {'component': 'div', 'text': summary, 'props': {'class': 'mb-2'}},
            {'component': 'div', 'text': f"任务ID：{job['id']} · TMDB：{job['media_id']} · 失败次数：{job.get('attempts', 0)}", 'props': {'class': 'text-caption mb-2'}},
            {'component': 'VTable', 'props': {'density': 'compact'}, 'content': [
                {'component': 'thead', 'content': [{'component': 'tr', 'content': [
                    {'component': 'th', 'text': label} for label in ('本地文件', '集号', '115目标', '核验')]}]},
                {'component': 'tbody', 'content': rows},
            ]},
            {'component': 'details', 'props': {'class': 'mt-2'}, 'content': [
                {'component': 'summary', 'text': '最近处理记录'},
                *[{'component': 'div', 'text': f"{STATE_LABELS.get(t['state'], t['state'])}：{t['message']}",
                   'props': {'class': 'text-caption mt-1'}} for t in job.get('transitions', [])[-10:]],
            ]},
            *(job_actions(job, plugin_id) if enabled else []),
        ]))
    return content
