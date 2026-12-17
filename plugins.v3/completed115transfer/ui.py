"""Native Vuetify 3 configuration and task-report components."""
from __future__ import annotations

import re
from datetime import datetime

from .logic import STATE_LABELS, directory_key

DEFAULTS = {
    'enabled': False, 'watch_subscriptions': True, 'auto_archive_empty': True,
    'source_directories': [], 'target_directory': '', 'wait_days': 3, 'quiet_days': 14,
    'enable_fallback_metadata': True,
    'check_interval_minutes': 60, 'retry_interval_minutes': 60, 'max_retries': 3,
    'notify': True, 'onlyonce': False, 'retry_failed': False,
    'cleanup_after_upload': False,
    'notify_cms': True,
    'manual_job': '', 'manual_total': 0, 'manual_confirm': False, 'manual_push': False, 'manual_stop': False,
}
UPLOAD_STATES = frozenset({'transferring', 'verifying', 'completed', 'failed', 'paused'})


def field(component: str, model: str, label: str, **props) -> dict:
    """Build standard MP form fields without a remote Vue bundle."""
    return {'component': component, 'props': {'model': model, 'label': label, **props}}


def switch(model: str, label: str, color: str = 'primary', **props) -> dict:
    """Build a styled inset VSwitch for cleaner boolean toggles."""
    return field('VSwitch', model, label, color=color, inset=True, density='comfortable',
                 **{'hide-details': 'auto', **props})


def _compress_episodes(nums: list[int]) -> str:
    """Format a sorted list of episode numbers into compact ranges like E64、E170-E200."""
    if not nums:
        return ''
    sorted_nums = sorted(set(nums))
    ranges: list[str] = []
    start = end = sorted_nums[0]
    for n in sorted_nums[1:]:
        if n == end + 1:
            end = n
        else:
            ranges.append(f'E{start}' if start == end else f'E{start}-E{end}')
            start = end = n
    ranges.append(f'E{start}' if start == end else f'E{start}-E{end}')
    return '、'.join(ranges)


def _format_message(message: str) -> str:
    """Compact long bracketed episode lists in persisted status messages for readability."""
    if not message:
        return ''
    if message.startswith(('本地缺少目标集号：', '本地存在TMDB目标外集号：')):
        message = re.sub(r'\[(\d{1,4})\]', r'E\1', message)

    def replace_list(match: re.Match) -> str:
        nums = [int(x) for x in re.findall(r'\d+', match.group(1))]
        return f'{_compress_episodes(nums)}（共{len(set(nums))}集）'

    return re.sub(r'\[(\d+(?:,\s*\d+)+)\]', replace_list, message)


def section(title: str, content: list[dict], *, subtitle: str = '', icon: str = '',
            badge: dict | None = None) -> dict:
    """Group controls or task details in a refined outlined card."""
    left_children: list[dict] = []
    if icon:
        left_children.append({'component': 'VIcon', 'props': {'icon': icon, 'size': 'small', 'class': 'mr-2 text-primary'}})
    left_children.append({'component': 'span', 'text': title})
    title_children: list[dict] = [
        {'component': 'div', 'props': {'class': 'd-flex align-center'}, 'content': left_children},
    ]
    if badge:
        title_children.append(badge)
    card_content: list[dict] = [
        {'component': 'VCardTitle', 'props': {'class': 'd-flex align-center justify-space-between flex-wrap py-3'},
         'content': title_children},
    ]
    if subtitle:
        card_content.append({'component': 'VCardSubtitle', 'props': {'class': 'pb-3'}, 'text': subtitle})
    card_content.extend([
        {'component': 'VDivider'},
        {'component': 'VCardText', 'props': {'class': 'pt-4'}, 'content': content},
    ])
    return {'component': 'VCard', 'props': {'variant': 'outlined', 'rounded': 'lg', 'class': 'mb-4'},
            'content': card_content}


def _alert(text: str, alert_type: str = 'info', **props) -> dict:
    """Render a compact tonal callout with a subtle accent border."""
    return {'component': 'VAlert', 'props': {
        'type': alert_type, 'variant': 'tonal', 'density': 'compact', 'border': 'start',
        'rounded': 'lg', 'text': text, **props,
    }}


def _chip(text: str, color: str = 'primary', icon: str = '', **props) -> dict:
    """Render a compact tonal status badge."""
    chip_props = {'color': color, 'variant': 'tonal', 'size': 'small', 'class': 'mr-2 mb-1', **props}
    if icon:
        chip_props['prepend-icon'] = icon
    return {'component': 'VChip', 'props': chip_props, 'text': text}


def _state_color(job: dict) -> str:
    if job.get('origin') == 'history' or job.get('tracking_stopped') or job.get('state') == 'cancelled':
        return 'default'
    return {
        'completed': 'success',
        'transferring': 'info',
        'verifying': 'info',
        'failed': 'error',
        'paused': 'error',
        'waiting_complete': 'primary',
        'waiting_metadata': 'warning',
        'waiting_stability': 'warning',
    }.get(job.get('state', 'pending'), 'primary')


def _job_local_count(job: dict) -> int:
    files = job.get('files') or []
    return len(files)


def form(directories: list[dict], jobs: list[dict], error: str) -> tuple[list[dict], dict]:
    """Offer existing MP local and u115 directories, per-library targets, and manual push controls."""
    locals_ = [d for d in directories if (d.get('library_storage') or 'local') == 'local' and d.get('library_path')]
    targets = [{'title': f"{d.get('name') or '115目录'} · {d['library_path']}", 'value': directory_key(d)}
               for d in directories if d.get('library_storage') == 'u115' and d.get('library_path')]
    sources = [{'title': f"{d.get('name') or '本地库'} · {d['library_path']}", 'value': directory_key(d)} for d in locals_]
    select_props = {'item-title': 'title', 'item-value': 'value', 'variant': 'outlined',
                    'density': 'comfortable', 'hide-details': 'auto', 'class': 'mb-3', 'clearable': True}

    manual_items = [
        {
            'title': f"{j['title']} · 第{j['season']}季 · 本地{_job_local_count(j)}个视频 · {state_label(j)}",
            'value': j['id'],
        }
        for j in sorted(jobs, key=lambda x: x.get('updated_at', 0), reverse=True)
        if j.get('origin') == 'subscribe' and not j.get('tracking_stopped')
        and j['state'] not in ('checking', 'transferring', 'verifying', 'cancelled')
    ]

    directory_content = [
        {'component': 'VRow', 'content': [
            {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                field('VSelect', 'source_directories', '订阅电视剧所在的本地媒体库',
                      items=sources, multiple=True, chips=True, **{'closable-chips': True, **select_props}),
            ]},
            {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                field('VSelect', 'target_directory', '默认115整理目标目录', items=targets, **select_props),
            ]},
        ]},
        _alert('目录来自MP「目录管理」。沿用目标目录的路径和命名规则，仅上传视频；不刮削、不覆盖同名冲突文件。'
               '上传记录见本插件详情和插件日志，不写入MP整理历史。'),
    ]
    if locals_:
        directory_content.extend([
            {'component': 'VDivider', 'props': {'class': 'my-4'}},
            {'component': 'div', 'props': {'class': 'text-subtitle-2 text-medium-emphasis mb-3'},
             'text': '按本地库单独指定115目标（可选，留空则使用默认115目录）'},
            {'component': 'VRow', 'content': [
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    field('VSelect', f'target_{directory_key(d)}',
                          f"{d.get('name') or d['library_path']} → 115", items=targets, **select_props),
                ]} for d in locals_
            ]},
        ])

    controls = [
        section('运行方式与联动', [
            {'component': 'VRow', 'content': [
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    switch('enabled', '启用插件', color='success'),
                ]},
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    switch('watch_subscriptions', '同步当前及新增电视剧订阅'),
                ]},
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    switch('notify', '完成及失败通知'),
                ]},
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    switch('notify_cms', '整季上传后联动已配置的CMS通知V3'),
                ]},
            ]},
            switch('auto_archive_empty', '自动归档已完成订阅中没有本地视频的任务'),
            {'component': 'div', 'props': {'class': 'text-caption text-medium-emphasis'},
             'text': '间隔至少 24 小时复查仍为空才归档。该季有新入库时自动恢复，不计为 115 上传成功。'},
            _alert('仅上传视频文件，不上传字幕、海报、NFO，也不刮削。CMS联动沿用CMS通知V3的配置及等待机制；'
                   '全部视频确认完整后通知。若启用清理，则等本季清理完成后再通知，不额外填写密钥。',
                   **{'class': 'mt-3'}),
        ], subtitle='控制插件启停、订阅跟踪及 CMS 增量同步通知', icon='mdi-tune-variant'),

        section('目录管理', directory_content,
                subtitle='选择需要监控的本地媒体库与对应的 115 目标目录', icon='mdi-folder-swap-outline'),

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
            {'component': 'VDivider', 'props': {'class': 'my-3'}},
            {'component': 'VRow', 'content': [
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    switch('enable_fallback_metadata', 'TMDB 信息缺失时自动通过 Bangumi / 豆瓣补充完结信息'),
                ]},
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    field('VTextField', 'quiet_days', '缺少播出日期时的本地静默兜底天数（0关闭）',
                          type='number', min=0, max=90, variant='outlined', density='comfortable',
                          **{'hide-details': 'auto', 'class': 'mb-2'}),
                ]},
            ]},
            _alert('自动转存还要求两次一致的TMDB季集数据，复查间隔至少24小时。TMDB缺少播出日期或集数不明时，'
                   '可自动向 Bangumi / 豆瓣补充信息，并在本地集数齐全且静默满设定天数后进入复查；特别篇和缺集仍等待处理。',
                   **{'class': 'mt-3'}),
        ], subtitle='控制完结等待期、多源补充、静默兜底与失败重试策略', icon='mdi-clock-check-outline'),

        section('上传后清理本季（可选）', [
            switch('cleanup_after_upload', '整季上传确认完整后自动清理本季本地文件和做种任务', color='warning'),
            _alert('默认关闭。仅对打开此开关后首次纳入跟踪的订阅生效，不追溯旧任务。清理本季媒体库视频、下载源、'
                   '已关联硬链接和本季独立目录内的刮削文件，并移除对应做种任务。保留其他季及共用剧级资料；'
                   '混合种子、未知路径、其他做种任务引用或文件变化时停止清理并显示原因。CMS自行接手STRM和Emby入库。',
                   'warning', **{'class': 'mt-3'}),
        ], subtitle='高安全校验清理，默认关闭且不追溯旧任务', icon='mdi-broom'),

        section('手动推送与任务修正（可选）', [
            field('VSelect', 'manual_job', '选择已进入插件且正在跟踪的订阅任务',
                  items=manual_items, **select_props),
            {'component': 'VRow', 'props': {'class': 'mt-1'}, 'content': [
                {'component': 'VCol', 'props': {'cols': 12, 'md': 4}, 'content': [
                    {'component': 'VCard', 'props': {'variant': 'tonal', 'rounded': 'lg', 'class': 'pa-3 h-100'},
                     'content': [
                         {'component': 'div', 'props': {'class': 'text-subtitle-2 font-weight-medium mb-2'},
                          'text': '方式一：直接推送本地已有视频'},
                         switch('manual_push', '保存后直接推送（不检查缺集）', color='primary'),
                         {'component': 'div', 'props': {'class': 'text-caption text-medium-emphasis mt-2'},
                          'text': '跳过TMDB集数与缺集校验，直接按当前本地视频上传；支持已完成任务的漏集补传，115同名同大小自动跳过。'},
                     ]},
                ]},
                {'component': 'VCol', 'props': {'cols': 12, 'md': 4}, 'content': [
                    {'component': 'VCard', 'props': {'variant': 'tonal', 'rounded': 'lg', 'class': 'pa-3 h-100'},
                     'content': [
                         {'component': 'div', 'props': {'class': 'text-subtitle-2 font-weight-medium mb-2'},
                          'text': '方式二：修正总集数并确认完结'},
                         field('VTextField', 'manual_total', '正确总集数（0用TMDB）',
                               type='number', min=0, max=1000, variant='outlined', density='comfortable',
                               **{'hide-details': 'auto', 'class': 'mb-3'}),
                         switch('manual_confirm', '保存后确认完结并立即处理', color='warning'),
                         {'component': 'div', 'props': {'class': 'text-caption text-medium-emphasis mt-2'},
                          'text': '跳过播出日期、等待天数及24小时复查，仍要求本地集号齐全。'},
                     ]},
                ]},
                {'component': 'VCol', 'props': {'cols': 12, 'md': 4}, 'content': [
                    {'component': 'VCard', 'props': {'variant': 'tonal', 'rounded': 'lg', 'class': 'pa-3 h-100'},
                     'content': [
                         {'component': 'div', 'props': {'class': 'text-subtitle-2 font-weight-medium mb-2'},
                          'text': '方式三：停止跟踪该任务'},
                         switch('manual_stop', '保存后停止跟踪所选任务', color='error'),
                         {'component': 'div', 'props': {'class': 'text-caption text-medium-emphasis mt-2'},
                          'text': '适合订阅已完成且已手动处理过115、本地文件已删除的旧任务；停止后不再检查或上传。'},
                     ]},
                ]},
            ]},
            _alert('可处理当前正在跟踪的订阅任务，包含MP中仍在追更的订阅；已删除的订阅不能确认或推送。'
                   '上述三种方式请每次仅勾选一种，保存后开关会自动复位。正常自动运行无需使用。',
                   'warning', **{'class': 'mt-3'}),
        ], subtitle='漏传补推或修正 TMDB 异常季集，保存后立即执行并自动复位', icon='mdi-cloud-upload-outline'),

        section('立即操作', [
            {'component': 'VRow', 'content': [
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    switch('onlyonce', '立即同步订阅并检查完结', color='primary'),
                ]},
                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [
                    switch('retry_failed', '重新尝试上传、清理或CMS联动失败/暂停的任务', color='warning'),
                ]},
            ]},
            _alert('立即同步MP当前电视剧订阅并检查已有任务，不扫描全部历史、不跳过等待条件。手动删除后停止跟踪，'
                   '自动归档的空季可通过立即同步重新检查。重试只重置仍在跟踪的失败任务；上传已完成时只重试清理或CMS联动，不重新上传。',
                   **{'class': 'mt-3'}),
        ], subtitle='保存后立即触发，开关自动复位', icon='mdi-lightning-bolt-outline'),
    ]
    if error:
        controls.insert(0, _alert(error, 'error', **{'class': 'mb-4'}))
    defaults = dict(DEFAULTS)
    defaults.update({f'target_{directory_key(d)}': '' for d in locals_})
    return [{'component': 'VForm', 'content': controls}], defaults


def state_label(job: dict) -> str:
    """Present upload outcomes without exposing internal preparation phases."""
    if job.get('origin') == 'history':
        return '已停用'
    if job.get('tracking_stopped'):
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


# PageRender has no shared v-model. Use native radio groups and disclosures,
# scoped to the report. No scripts, remote assets, or interpolated HTML.
_REPORT_CSS = """
.c115 { container-type:inline-size; padding-bottom:4rem; line-height:1.55 }
.c115 .topline,.c115 .heading,.c115 .info {display:flex;align-items:center;flex-wrap:wrap;gap:6px 12px}
.c115 .topline {font-size:.875rem;margin-bottom:10px}
.c115 .heading {justify-content:space-between}
.c115 .title {font-size:1.04rem;font-weight:600;overflow-wrap:anywhere;flex:1 1 130px}
.c115 .tabs {display:flex;border-bottom:1px solid rgba(var(--v-theme-on-surface),.15);margin-bottom:16px}
.c115 .tabs label {display:flex;position:relative;align-items:center;justify-content:center;gap:8px;min-height:46px;
  padding:0 16px;cursor:pointer;font-weight:600;font-size:.94rem;border-bottom:3px solid transparent}
.c115 .tabs input {position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}
.c115 .tabs label:has(:checked) {border-color:rgb(var(--v-theme-primary))}
.c115 .tabs label:has(:focus-visible),.c115 summary:focus-visible {outline:2px solid currentColor;outline-offset:1px}
.c115 .tabs label:hover,.c115 summary:hover {background:rgba(var(--v-theme-on-surface),.045)}
.c115 .v-chip .v-chip__content {color:rgb(var(--v-theme-on-surface));font-weight:500}
.c115 .count {border-radius:6px;background:rgba(var(--v-theme-on-surface),.08);padding:0 7px;font-size:.8rem}
.c115 .past,.c115:has(.past-choice:checked) .current {display:none}
.c115:has(.past-choice:checked) .past {display:block}
.c115 .grid {display:grid;gap:14px;grid-template-columns:repeat(auto-fill,minmax(min(325px,100%),1fr));align-items:stretch}
.c115 .grid:has(details[open]) {align-items:start}
.c115 .season {border:1px solid rgba(var(--v-theme-on-surface),.15);border-radius:14px;min-width:0;overflow:hidden;
  background:rgba(var(--v-theme-on-surface),.022)}
.c115 .info {font-size:.875rem;justify-content:space-between;margin-top:10px}
.c115 .note {font-size:.86rem;overflow-wrap:anywhere;margin-top:8px;opacity:.85}
.c115 summary {cursor:pointer;list-style:none;padding:14px 16px;min-height:48px}
.c115 summary::-webkit-details-marker {display:none}
.c115 .more {font-size:.8rem;white-space:nowrap;opacity:.84}
.c115 .more::after {content:"⌄";display:inline-block;margin-left:6px}
.c115 details[open] .more::after {transform:rotate(180deg)}
.c115 .body {border-top:1px solid rgba(var(--v-theme-on-surface),.12);padding:12px 16px;font-size:.86rem;overflow-wrap:anywhere}
.c115 .season {container-type:inline-size}
.c115 .body table {table-layout:fixed;width:100%}
.c115 .body tr>:nth-child(2) {width:18%}
.c115 .body tr>:last-child {width:31%}
.c115 .body tr>* {padding:6px!important;white-space:normal!important;overflow-wrap:anywhere;font-size:.8rem}
@container (max-width:460px) {
 .c115 .body thead {display:none}
 .c115 .body tr {display:grid;grid-template-columns:1fr 2fr;border-bottom:1px solid rgba(var(--v-theme-on-surface),.15)}
 .c115 .body tr>td:nth-child(n) {border:0!important;width:auto;height:auto!important;padding:3px!important}
 .c115 .body tr>td:first-child {grid-column:1/-1;word-break:break-all}
 .c115 .body tr>td:nth-child(2)::before {content:"集号 "}
 .c115 .body tr>td:last-child {text-align:right;opacity:.85}
}
@container (max-width:420px) {.c115 .tabs label {flex:1;padding:0 3px}.c115 summary {padding:12px}}
"""


def _el(tag, text='', children=None, cls='', **props):
    if cls:
        props['class'] = cls
    node = {'component': tag, 'props': props}
    if text:
        node['text'] = text
    if children:
        node['content'] = children
    return node


def _history(job: dict) -> bool:
    if job.get('tracking_stopped') or job.get('origin') == 'history' or job['state'] in ('cancelled', 'archived'):
        return True
    if job['state'] != 'completed':
        return False
    # Keep actionable cleanup and CMS errors visible even after upload.
    return all((job.get(k) or {}).get('state') in (None, 'sent', 'completed', 'disabled')
               for k in ('cleanup', 'cms_notify'))


def _card(job: dict) -> dict:
    state = job['state']
    stopped = job.get('tracking_stopped') or state == 'cancelled'
    uploading = state in UPLOAD_STATES or (stopped and bool(job.get('manifest')))
    files = job.get('files') or []
    items = (job.get('manifest') or files) if uploading else files
    done = sum(bool(i.get('verified')) for i in items)
    label = state_label(job)
    color = _state_color(job)
    if state == 'archived':
        color = 'default'
    if state == 'waiting_complete' and job.get('empty_since'):
        label = '等待本地入库'
    summary = '尚未发现本地视频'
    progress = None
    if uploading and items and job.get('origin') != 'history':
        summary = f'已完成{done}/{len(items)}个视频'
        progress = done / len(items)
    elif items or (state == 'waiting_complete' and job.get('required_episodes')):
        summary = f'本地{len(items)}个视频'
        required = set(job.get('required_episodes') or [])
        if required:
            have = {e for item in items for e in item.get('episodes', [])} & required
            summary = f'已入库 {len(have)} / {len(required)} 集'
            progress = len(have) / len(required)
    if state == 'archived':
        summary = '自动归档'
    title = f"{job['title']} · 第{job['season']}季"
    header = [_el('div', children=[_el('span', title, cls='title'), _chip(label, color, **{'class': 'ma-0'})],
                  cls='heading'),
              _el('div', children=[_el('span', summary), _el('span', '明细', cls='more')], cls='info')]
    if progress is not None:
        header.append(_el('VProgressLinear', cls='mt-2', color=color, height=5, rounded=True,
                          **{'model-value': round(progress * 100), 'aria-label': summary}))
    message = ''
    if stopped:
        message = job.get('tracking_message') or '已停止跟踪，保留原有记录'
    elif job.get('origin') == 'history':
        message = '旧版全库扫描任务已停用'
    elif state in ('waiting_metadata', 'waiting_complete', 'waiting_stability', 'failed', 'paused', 'archived'):
        message = _format_message(job.get('message', ''))
    if message.startswith('本地缺少目标集号：'):
        message = message.replace('本地缺少目标集号：', '缺集  ')
    if message:
        header.append(_el('div', message, cls='note' + (' text-error' if state in ('failed', 'paused') else '')))
    body = []
    if job.get('updated_at'):
        stamp = datetime.fromtimestamp(job['updated_at']).strftime('%Y-%m-%d %H:%M')
        body.append(_el('div', f'更新于 {stamp}', cls='text-medium-emphasis'))
    if job.get('manual_push'):
        body.append(_chip('手动推送'))
    if state == 'completed':
        cleanup, cms = job.get('cleanup') or {}, job.get('cms_notify') or {}
        labels = {'pending': '等待本地清理', 'running': '本地清理中', 'completed': '本地清理完成',
                  'failed': '清理失败待重试', 'paused': '清理已暂停', 'disabled': '本地文件保留'}
        status = labels.get(cleanup.get('state'), '本地文件保留')
        plan = (cleanup.get('plan') or {}).get('files') or []
        if plan:
            status += f" · 已清理{sum(x.get('state') == 'deleted' for x in plan)}/{len(plan)}个本地文件"
        if cms:
            status += ' · ' + {'sent': '已通知 CMS', 'failed': 'CMS 通知失败', 'paused': 'CMS 通知暂停'}.get(
                cms.get('state'), '等待通知 CMS')
        header.append(_el('div', status, cls='note' if _history(job) else 'note text-warning'))
        for data in (cleanup, cms):
            if data.get('message') and data.get('state') != 'disabled':
                body.append(_el('div', data['message'], cls='mb-2'))
    if items:
        rows = [_el('tr', children=[
            _el('td', str(i.get('source') or '').replace(chr(92), '/').rsplit('/', 1)[-1] or '未命名视频'),
            _el('td', ','.join(map(str, i.get('episodes', [])))), _el('td', file_result(job, i))
        ]) for i in items]
        table = {'fixed-header': True, 'height': '300px'} if len(items) > 6 else {}
        body.append(_el('VTable', density='compact', hover=True, **table, children=[
            _el('thead', children=[_el('tr', children=[_el('th', x) for x in ('文件', '集号', '上传状态')])]),
            _el('tbody', children=rows)]))
    elif not body:
        body.append(_el('div', '暂无视频明细'))
    return _el('details', cls='season', children=[
        _el('summary', children=header), _el('div', cls='body', children=body)])


def page(jobs: list[dict], error: str, pending_subscriptions: list[dict] | None = None,
         plugin_id: str = 'Completed115Transfer', enabled: bool = False,
         subscriptions: list[dict] | None = None) -> list[dict]:
    """Render the current queue and independently browsable, read-only season history."""
    current, past = [], []
    for job in sorted(jobs, key=lambda j: j.get('updated_at', 0), reverse=True):
        (past if _history(job) else current).append(job)
    known = {(j.get('media_id'), j['season']) for j in jobs}
    for event in pending_subscriptions or []:
        if (event.get('media_id'), event['season']) not in known:
            current.append(dict(event, state='waiting_complete', message='等待本地整理完成'))
    active = sum(x.get('status') == 'active' for x in subscriptions or [])
    completed = sum(j['state'] == 'completed' for j in jobs)
    content = [_el('div', cls='topline', children=[
        _chip('运行中' if enabled else '未启用', 'success' if enabled else 'warning'),
        _el('span', f'MP 在订 {active} 项'), _el('span', f'累计转存 {completed} 季')])]
    if error:
        content.append(_alert(error, 'error', **{'class': 'mb-3'}))
    tabs = []
    for title, items, key in [('当前订阅', current, 'current'), ('订阅历史', past, 'past')]:
        tabs.append(_el('label', children=[
            _el('input', type='radio', name=f'{plugin_id}-view', value=key, checked=key == 'current',
                cls=key+'-choice', **{'aria-label': title}),
            _el('span', title), _el('span', str(len(items)), cls='count')]))
    content.append(_el('div', cls='tabs', children=tabs, role='radiogroup', **{'aria-label': '订阅视图'}))
    for items, key, empty in [(current, 'current', '暂无待处理订阅'), (past, 'past', '暂无订阅历史')]:
        content.append(_el('div', cls=key, children=[
            _el('div', cls='grid', children=[_card(j) for j in items]) if items else
            _el('div', empty, cls='text-center text-medium-emphasis py-8')]))
    return [_el('style', _REPORT_CSS), _el('div', cls='c115', children=content)]
