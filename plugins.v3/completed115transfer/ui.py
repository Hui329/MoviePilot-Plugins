"""Native Vuetify 3 configuration and task-report components."""
from __future__ import annotations

import re

from .logic import STATE_LABELS, directory_key

DEFAULTS = {
    'enabled': False, 'watch_subscriptions': True,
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

    def replace_list(match: re.Match) -> str:
        nums = [int(x) for x in re.findall(r'\d+', match.group(1))]
        if len(nums) <= 5:
            return match.group(0)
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
        'waiting_complete': 'warning',
        'waiting_metadata': 'warning',
        'waiting_stability': 'warning',
    }.get(job.get('state', 'pending'), 'primary')


def _cleanup_color(state: str | None) -> str:
    return {
        'completed': 'success',
        'running': 'info',
        'pending': 'warning',
        'failed': 'error',
        'paused': 'error',
    }.get(state or 'disabled', 'default')


def _cms_color(state: str | None) -> str:
    return {
        'sent': 'success',
        'pending': 'warning',
        'failed': 'error',
        'paused': 'error',
    }.get(state or 'pending', 'default')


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
                   'MP正常完成后继续等待完结。重试只重置仍在跟踪的失败任务；上传已完成时只重试清理或CMS联动，不重新上传。',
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


def _stat_card(title: str, value_text: str, color: str, icon: str, subtitle: str = '') -> dict:
    """Render one compact KPI overview card at the top of the report page."""
    body = [
        {'component': 'div', 'props': {'class': 'd-flex align-center justify-space-between mb-1'}, 'content': [
            {'component': 'span', 'props': {'class': 'text-caption text-medium-emphasis'}, 'text': title},
            {'component': 'VIcon', 'props': {'icon': icon, 'color': color, 'size': 'small'}},
        ]},
        {'component': 'div', 'props': {'class': f'text-h6 font-weight-bold text-{color}'}, 'text': value_text},
    ]
    if subtitle:
        body.append({'component': 'div', 'props': {'class': 'text-caption text-medium-emphasis mt-1'}, 'text': subtitle})
    return {'component': 'VCol', 'props': {'cols': 6, 'md': 3}, 'content': [
        {'component': 'VCard', 'props': {'variant': 'tonal', 'color': color, 'rounded': 'lg', 'class': 'pa-3 h-100'},
         'content': body},
    ]}


def page(jobs: list[dict], error: str, pending_subscriptions: list[dict] | None = None,
         plugin_id: str = 'Completed115Transfer', enabled: bool = False,
         subscriptions: list[dict] | None = None) -> list[dict]:
    """Display automatic upload progress and outcomes in a clean read-only dashboard."""
    completed_jobs = sum(1 for j in jobs if j.get('state') == 'completed')
    active_jobs = sum(1 for j in jobs if j.get('origin') == 'subscribe' and not j.get('tracking_stopped')
                      and j.get('state') not in ('completed', 'cancelled'))
    failed_jobs = sum(1 for j in jobs if j.get('origin') == 'subscribe' and not j.get('tracking_stopped')
                      and j.get('state') in ('failed', 'paused'))
    active_subs = sum(x.get('status') == 'active' for x in (subscriptions or []))
    finished_subs = sum(x.get('status') == 'completed' for x in (subscriptions or []))

    content: list[dict] = [
        {'component': 'VRow', 'props': {'class': 'mb-3'}, 'content': [
            _stat_card('插件状态', '运行中' if enabled else '未启用',
                       'success' if enabled else 'warning',
                       'mdi-check-circle-outline' if enabled else 'mdi-pause-circle-outline'),
            _stat_card('订阅跟踪', f'{active_subs + finished_subs} 项', 'primary', 'mdi-television-classic',
                       f'正在订阅：{active_subs}项 · 正常完成后继续处理：{finished_subs}项'
                       if subscriptions else '同步当前及新增电视剧订阅'),
            _stat_card('待处理 / 进行中', f'{active_jobs} 季',
                       'error' if failed_jobs else 'info', 'mdi-cloud-sync-outline',
                       f'其中 {failed_jobs} 季待重试/已暂停' if failed_jobs else '自动完结判断或上传中'),
            _stat_card('累计转存', f'{completed_jobs} 季', 'success', 'mdi-cloud-check-outline',
                       '仅上传视频，不刮削'),
        ]},
        _alert('同步MP当前及新增电视剧订阅；手动删除后停止跟踪，正常完成后继续等待完结。'
               '本季确认完结且本地视频齐全后仅上传视频至115，不刮削；也可在插件设置中手动推送当前本地视频。'
               '上传记录在本插件及插件日志中，不写入MP整理历史。清理仅对已启用清理的新任务执行，重新打开详情可查看进度。',
               **{'class': 'mb-4'}),
    ]
    if error:
        content.append(_alert(error, 'error', **{'class': 'mb-4'}))
    if not enabled:
        content.append(_alert('插件当前未启用，启用后会自动处理符合条件的订阅任务。', 'warning', **{'class': 'mb-4'}))
    if pending_subscriptions:
        content.append(section('订阅已完成，等待本地整理完成', [
            {'component': 'div', 'props': {'class': 'd-flex flex-wrap'}, 'content': [
                _chip(f"{item['title']} · 第{item['season']}季", color='info', icon='mdi-clock-outline')
                for item in pending_subscriptions
            ]},
        ], icon='mdi-hourglass-empty'))
    if not jobs:
        content.append(_alert('暂无任务。启用后会同步MP当前电视剧订阅，新增订阅自动加入。', 'info'))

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

        color = _state_color(job)
        header_badges: list[dict] = []
        if job.get('manual_push'):
            header_badges.append(_chip('手动推送', color='primary', icon='mdi-hand-pointing-right'))
        header_badges.append(_chip(state_label(job), color=color, **{'class': 'mb-0'}))
        badge_group = {'component': 'div', 'props': {'class': 'd-flex align-center flex-wrap'}, 'content': header_badges}

        details: list[dict] = [
            {'component': 'div', 'props': {'class': 'text-body-2 font-weight-medium mb-2'}, 'text': summary},
        ]

        if job.get('origin') != 'history' and uploading and items:
            percent = round(completed * 100 / len(items))
            details.append({'component': 'VProgressLinear', 'props': {
                'model-value': percent, 'color': color, 'height': 8, 'rounded': True, 'class': 'mb-3',
            }})

        if job.get('tracking_stopped'):
            details.append(_alert('订阅已移除，已停止跟踪；已上传的文件和记录保留。', 'warning', **{'class': 'mb-3'}))

        cleanup = job.get('cleanup') or {}
        if job['state'] == 'completed':
            cms = job.get('cms_notify') or {}
            labels = {'pending': '等待本地清理', 'running': '本地清理中', 'completed': '本地清理完成',
                      'failed': '上传完成，清理失败待重试', 'paused': '上传完成，清理已暂停', 'disabled': '本地文件保留'}
            label = labels.get(cleanup.get('state'), '本地文件保留')
            plan = cleanup.get('plan') or {}
            files = plan.get('files') or []
            progress = f" · 已清理{sum(x.get('state') == 'deleted' for x in files)}/{len(files)}个本地文件" if files else ''
            post_chips = [_chip(label + progress, color=_cleanup_color(cleanup.get('state')), icon='mdi-broom')]
            if cms:
                post_chips.append(_chip(cms.get('message') or '等待CMS联动',
                                        color=_cms_color(cms.get('state')), icon='mdi-bell-ring-outline'))
            details.append({'component': 'div', 'props': {'class': 'd-flex flex-wrap mb-2'}, 'content': post_chips})
            if cleanup.get('message') and cleanup.get('state') != 'disabled':
                details.append({'component': 'div', 'props': {'class': 'text-caption text-medium-emphasis mb-2'},
                                'text': cleanup['message']})

        if job.get('origin') == 'history':
            details.append(_alert('旧版全库扫描任务已停用，仅跟踪当前及正常完成的电视剧订阅。', 'info', **{'class': 'mb-3'}))
        elif job['state'] in ('waiting_metadata', 'waiting_complete', 'waiting_stability', 'failed', 'paused') and job.get('message'):
            alert_type = 'error' if job['state'] in ('failed', 'paused') else 'warning'
            details.append(_alert(_format_message(job['message']), alert_type, **{'class': 'mb-3'}))

        if rows:
            table_props: dict = {'density': 'compact', 'hover': True, 'class': 'rounded-lg'}
            if len(rows) > 6:
                table_props.update({'fixed-header': True, 'height': '320px'})
            panel_title = (
                f'展开视频明细（已确认 {completed}/{len(rows)} 个视频）'
                if job.get('origin') != 'history' and uploading
                else f'展开视频明细（共 {len(rows)} 个视频）'
            )
            details.append({
                'component': 'VExpansionPanels',
                'props': {'variant': 'accordion', 'class': 'mt-2'},
                'content': [{
                    'component': 'VExpansionPanel',
                    'props': {'rounded': 'lg'},
                    'content': [
                        {'component': 'VExpansionPanelTitle', 'props': {'class': 'text-body-2 font-weight-medium'},
                         'text': panel_title},
                        {'component': 'VExpansionPanelText', 'content': [
                            {'component': 'VTable', 'props': table_props, 'content': [
                                {'component': 'thead', 'content': [{'component': 'tr', 'content': [
                                    {'component': 'th', 'text': label} for label in ('文件', '集号', '上传状态')]}]},
                                {'component': 'tbody', 'content': rows},
                            ]},
                        ]},
                    ],
                }],
            })
        content.append(section(f"{job['title']} · 第{job['season']}季", details,
                               icon='mdi-movie-open-outline', badge=badge_group))
    return content
