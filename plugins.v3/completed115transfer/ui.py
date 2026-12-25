"""Native Vuetify 3 configuration and task-report components."""
from __future__ import annotations

import re
from datetime import datetime

from urllib.parse import quote

from .logic import (STATE_LABELS, card_actions, card_revision, cleanup_allowed, cleanup_choice,
                    continuous_total, directory_key, local_file, poster_url)

DEFAULTS = {
    'enabled': False, 'watch_subscriptions': True, 'auto_archive_empty': True,
    'source_directories': [], 'target_directory': '', 'wait_days': 3, 'quiet_days': 14,
    'enable_fallback_metadata': True,
    'check_interval_minutes': 60, 'retry_interval_minutes': 60, 'max_retries': 3,
    'notify': True, 'onlyonce': False, 'retry_failed': False,
    'cleanup_after_upload': False, 'strm_directory': '',
    'notify_cms': True,
    'operation': 'none', 'manual_job': '', 'manual_total': 0, 'manual_confirm': False, 'manual_push': False, 'manual_stop': False,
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


_FORM_CSS = """
.c115-form {container-type:inline-size;line-height:1.55;padding:2px 1px 12px}
.c115-form .group {border:1px solid rgba(var(--v-theme-on-surface),.14);border-radius:14px;margin-bottom:14px;overflow:hidden}
.c115-form .group-head {display:flex;align-items:center;gap:12px;padding:14px 16px;list-style:none}
.c115-form .number {font-variant-numeric:tabular-nums;color:rgb(var(--v-theme-primary));background:rgba(var(--v-theme-primary),.11);
 display:grid;place-items:center;min-width:34px;height:34px;border-radius:10px;font-size:.86rem;font-weight:700}
.c115-form .group-name {font-size:1rem;font-weight:600}
.c115-form .hint {font-size:.84rem;opacity:.8;white-space:normal;overflow-wrap:anywhere}
.c115-form .group-body {padding:4px 16px 16px}
.c115-form .pair {display:grid;gap:6px 20px;grid-template-columns:repeat(2,minmax(0,1fr));align-items:center}
.c115-form .pair>* {min-width:0}
.c115-form .intervals {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(280px,100%),1fr));gap:2px 20px;margin:0}
.c115-form .intervals>.v-col-12 {padding-inline:0;max-width:100%;width:100%;min-width:0}
.c115-form .v-text-field input {min-width:0;width:100%}
.c115-form .v-text-field .v-field__input:has(input) {padding-block:0}
.c115-form .pair:has(.v-select) {row-gap:0}
.c115-form .pair + div .v-select {margin-top:6px!important}
.c115-form .v-switch + .v-text-field {margin-top:14px}
.c115-form .v-label {white-space:normal;opacity:1;font-size:.93rem}
.c115-form .v-selection-control {min-height:44px}
.c115-form .v-field__input {min-width:0}
.c115-form .v-select {margin-block:16px!important}
.c115-form .v-select .v-field__input {padding-block:10px}
.c115-form .v-field {border-radius:9px}
.c115-form .v-chip {max-width:100%;height:auto;min-height:30px;white-space:normal;overflow-wrap:anywhere}
.c115-form .v-chip__content {min-width:0}
.c115-form .tip {overflow-wrap:anywhere}
.c115-form .v-select__selection-text {overflow-wrap:anywhere;white-space:normal}
.c115-form .v-field-label {white-space:nowrap}
.c115-form summary {cursor:pointer}
.c115-form summary::-webkit-details-marker {display:none}
.c115-form summary::after {content:"＋";margin-left:auto;font-size:1.15rem}
.c115-form details[open]>summary::after {content:"−"}
.c115-form summary:hover {background:rgba(var(--v-theme-on-surface),.04)}
.c115-form summary:focus-visible {outline:2px solid currentColor;outline-offset:-3px}
.c115-form .tip {padding:10px 12px;background:rgba(var(--v-theme-on-surface),.05);border-radius:10px;font-size:.85rem;margin-top:8px}
.c115-form .danger {border-left:3px solid rgb(var(--v-theme-warning))}
@container (max-width:600px) {
 .c115-form .pair {grid-template-columns:minmax(0,1fr);gap:3px}
 .c115-form .group-body {padding:2px 12px 12px}
 .c115-form .group-head {padding:12px}
 .c115-form .v-switch .v-label {font-size:.88rem}
}
"""


def form(directories: list[dict], jobs: list[dict], error: str) -> tuple[list[dict], dict]:
    """Keep routine settings visible. Store one-shot actions separately from preferences."""
    local = [d for d in directories if (d.get('library_storage') or 'local') == 'local' and d.get('library_path')]
    cloud = [d for d in directories if d.get('library_storage') == 'u115' and d.get('library_path')]
    names = {directory_key(d): d.get('name') or d['library_path'] for d in local}
    defaults = dict(DEFAULTS)
    defaults.update({f'target_{k}': '' for k in names})

    def options(entries):
        return [{'title': f"{d.get('name') or '媒体库'} · {d['library_path']}", 'value': directory_key(d)}
                for d in entries]

    def group(number, name, hint, *children, fold=False):
        heading = _el('summary' if fold else 'div', cls='group-head', children=[
            _el('span', number, cls='number'), _el('div', children=[
                _el('div', name, cls='group-name'), _el('div', hint, cls='hint')])])
        return _el('details' if fold else 'div', cls='group', children=[
            heading, _el('div', cls='group-body', children=list(children))])

    def tip(text, show='', warning=False):
        return _el('div', text, cls='tip danger' if warning else 'tip', **({'show': show} if show else {}))

    def pair(*items):
        return _el('div', cls='pair', children=list(items))

    def select(key, label, items, **props):
        return field('VSelect', key, label, items=items, variant='outlined', density='comfortable',
                     **{'item-title': 'title', 'item-value': 'value', 'hide-details': 'auto', 'class': 'my-2', **props})

    def number(key, title, minimum, maximum):
        return field('VTextField', key, title, type='number', min=minimum, max=maximum, step=1,
                     variant='outlined', density='comfortable', **{'hide-details': 'auto', 'class': 'mb-2'})

    controls = [_el('style', _FORM_CSS)]
    if error:
        controls.append(_alert(error, 'error', **{'class': 'mb-3'}))
    controls.append(group('01', '订阅与转存', '仅上传视频文件，不上传字幕、海报、NFO，也不刮削。',
        pair(switch('enabled', '启用插件', color='success'),
             switch('watch_subscriptions', '同步订阅并处理任务')),
        tip('同步、检查、转存和重试已暂停。手动删除后停止跟踪。', 'enabled && !watch_subscriptions', True),
        pair(switch('notify', '完成与失败通知'), switch('notify_cms', '转存后通知 CMS')),
        switch('auto_archive_empty', '自动归档已完成但无本地视频的订阅'),
        tip('相隔至少 24 小时复查仍为空才归档。同季新入库时恢复，不计入转存成功。', 'auto_archive_empty')))

    destinations = options(cloud)
    paths = [pair(select('source_directories', '本地媒体库', options(local), multiple=True, chips=True,
                    **{'closable-chips': True}),
             select('target_directory', '默认 115 目标', destinations, clearable=True))]
    if not local or not cloud:
        paths.append(tip('请先在 MP 目录管理中配置本地媒体库及 u115 目标。', warning=True))
    if local:
        # Only hashed directory keys enter FormRender expressions, never display names.
        for key, name in names.items():
            visible = f"(source_directories || []).includes('{key}')"
            paths.append(_el('div', show=visible, children=[
                select(f'target_{key}', f'{name} · 单独指定目标', destinations, clearable=True),
                tip('此库优先使用单独目标。清空后改用默认目录。', f'!!target_{key}'),
                tip('此库没有可用的 115 目标，请选择默认或单独目标。',
                    f'!target_{key} && !target_directory', True)]))
    controls.append(group('02', '转存目录', '沿用 MP 目录管理的命名规则。单独指定的目标优先。', *paths))

    intervals = [('wait_days', '末集播出后等待（天）', 0, 30),
                 ('check_interval_minutes', '检查间隔（分钟）', 5, 10080),
                 ('max_retries', '额外重试次数', 0, 20),
                 ('retry_interval_minutes', '重试间隔（分钟）', 5, 10080)]
    controls.append(group('03', '完结判断与重试', '自动转存需本季齐集，且两次季集信息一致，间隔至少24小时。',
        _el('VRow', cls='intervals', children=[_el('VCol', cols=12, md=6, cls='py-3', children=[number(*args)])
                              for args in intervals]),
        _el('div', '等待 0–30 天，检查与重试间隔 5–10080 分钟，重试 0–20 次。', cls='hint mb-3'),
        switch('enable_fallback_metadata', 'TMDB 信息不足时尝试 Bangumi 和豆瓣'),
        number('quiet_days', '缺少播出日期时的静默天数', 0, 90),
        _el('div', '0 为关闭，最多 90 天。从最后一次本地视频修改起算，仍须通过齐集和复查。', cls='hint'), fold=True))

    controls.append(group('04', '本地清理', '全局默认适用于所有未上传完成的季，单季设置优先。',
        switch('cleanup_after_upload', '默认在核验后清理本地文件与做种任务', color='warning'),
        field('VTextField', 'strm_directory', '本地 STRM 核验目录（可选，留空则沿用 115 接口核验）',
              placeholder='/media/Movie_strm/115网盘', variant='outlined', density='comfortable',
              **{'hide-details': 'auto', 'class': 'mt-3 mb-2'}),
        tip('填写本地 STRM 目录后：上传完成先通知 CMS，按 TMDB ID、季号与集号确认本地 STRM 齐全后再清理本地，'
            '历史补清理也直接核验本地 STRM，清理阶段不查询 115 接口以避免触发风控。留空时沿用原流程（115 核验后清理再通知 CMS）。'
            '关闭全局开关会暂停跟随全局的清理，单季开启和手动补清理仍生效。已转存的旧记录需在订阅历史逐季确认。', '', True)))
    actions = [('none', '仅保存设置'), ('onlyonce', '立即同步并检查'), ('retry_failed', '重试失败或暂停的任务'),
               ('manual_push', '直接推送当前视频'), ('manual_confirm', '修正集数并确认完结'), ('manual_stop', '停止跟踪本季')]
    choices = [{'title': f"{j['title']} · 第{j['season']}季 · {names.get(j.get('source_key'), '本地库')} · {state_label(j)}",
                'value': j['id']} for j in sorted(jobs, key=lambda j: j.get('updated_at', 0), reverse=True)
               if j.get('origin') == 'subscribe' and not j.get('tracking_stopped')
               and j['state'] not in ('checking', 'transferring', 'verifying', 'cancelled')]
    controls.append(group('05', '一次性操作', '单季操作可直接点订阅卡片右上角的 ⋯。这里可批量重试或自定义总集数。',
        select('operation', '保存时执行', [{'title': title, 'value': key} for key, title in actions],
               disabled='{{ !enabled }}'),
        tip('同步在订记录，重新检查自动归档的空季，保留完结等待条件。', "operation === 'onlyonce'"),
        tip('只重试失败步骤，已上传的任务仅重试清理或 CMS 通知。', "operation === 'retry_failed'"),
        _el('div', show="operation && operation.startsWith('manual_')", children=[
            select('manual_job', '选择剧集、季和本地库', choices, clearable=True),
            _el('div', '可选择仍在追更的任务。手动删除后停止跟踪，已停止的记录不能推送。', cls='hint')]),
        _el('div', show="operation === 'manual_confirm'", cls='mt-3', children=[
            number('manual_total', '正确总集数（0 使用 TMDB）', 0, 1000),
            tip('跳过播出日期、等待和复查，仍要求齐集。上传完成的任务请使用直接推送。', warning=True)]),
        tip('跳过完结和缺集检查，立即上传已有视频。已安排清理的任务也会按这次清单清理，请确认选择。',
            "operation === 'manual_push'", True),
        tip('停止本插件对该剧本季所有本地库的跟踪，保留记录和文件，不删除 MP 订阅。',
            "operation === 'manual_stop'", True),
        tip('已暂停任务处理，请先开启同步。', "!watch_subscriptions && operation !== 'none' && operation !== 'manual_stop'", True)))
    return [_el('VForm', cls='c115-form', children=controls)], defaults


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
# scoped to the report. No scripts or interpolated HTML.
_REPORT_CSS = """
.c115 { container-type:inline-size; padding-bottom:4rem; line-height:1.55 }
.c115 .topline,.c115 .heading,.c115 .info {display:flex;align-items:center;flex-wrap:wrap;gap:6px 12px}
.c115 .topline {font-size:.875rem;margin-bottom:10px}
.c115 .heading {justify-content:space-between}
.c115 .title {font-weight:600;overflow-wrap:anywhere;flex:1 1 100%;font-size:1rem;line-height:1.4}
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
.c115 .info {justify-content:space-between;margin-top:6px;font-size:.83rem;gap:4px}
.c115 .note {font-size:.8rem;overflow-wrap:anywhere;margin-top:6px;opacity:.85}
.c115 summary {cursor:pointer;list-style:none;padding:12px;display:grid;grid-template-columns:clamp(74px,24cqi,100px) minmax(0,1fr);
 align-items:center;gap:14px;min-height:48px}
.c115 .art {isolation:isolate;position:relative;aspect-ratio:2/3;border-radius:9px;overflow:hidden;display:grid;
 place-items:center;background:linear-gradient(140deg,rgba(var(--v-theme-primary),.24),rgba(var(--v-theme-primary),.06))}
.c115 .art .v-img {position:absolute;inset:0;width:100%;height:100%}
.c115 .art .placeholder {font-size:1.4rem;font-weight:700;opacity:.65}
.c115 .heading {gap:6px}
@container (max-width:300px) {.c115 summary {gap:9px;grid-template-columns:60px minmax(0,1fr)}}
.c115 summary::-webkit-details-marker {display:none}
.c115 .more {font-size:.8rem;white-space:nowrap;opacity:.84}
.c115 .more::after {content:"⌄";display:inline-block;margin-left:6px}
.c115 details[open] .more::after {transform:rotate(180deg)}
.c115 .body {border-top:1px solid rgba(var(--v-theme-on-surface),.12);padding:12px 16px;font-size:.86rem;overflow-wrap:anywhere}
.c115 .season {container-type:inline-size;position:relative}
.c115 .season:has(.quick-trigger) .title {padding-inline-end:32px}
.c115 .quick-trigger,.c115 .quick-close {position:absolute;inset:3px 3px auto auto;width:44px;height:44px;
 background:none;color:inherit;font-size:1.45rem;line-height:1;border-radius:50%;cursor:pointer}
.c115 .quick-trigger:hover,.c115 .quick-close:hover {background:rgba(var(--v-theme-on-surface),.09)}
.c115 button:focus-visible {outline:2px solid currentColor;outline-offset:-3px}
.c115 .tools {display:flex;gap:6px;margin-inline-start:auto;flex-wrap:wrap}
.c115 .tools button {min-height:40px;letter-spacing:normal}
.c115 .quick-panel {box-sizing:border-box;position:fixed;inset:0;margin:auto;padding:16px;width:min(386px,calc(100vw - 32px));
 height:fit-content;max-height:86dvh;overflow:auto;overscroll-behavior:contain;border-radius:18px;
 border:1px solid rgba(var(--v-theme-on-surface),.14);background:rgb(var(--v-theme-surface));
 color:rgb(var(--v-theme-on-surface));box-shadow:0 14px 54px rgba(0,0,0,.25);overflow-wrap:anywhere}
.c115 .quick-panel::backdrop {background:rgba(0,0,0,.45)}
.c115 .quick-name {font-size:1.05rem;font-weight:600;padding-right:32px}
.c115 .quick-meta {margin:10px 0 14px;font-size:.84rem;line-height:1.8;opacity:.84}
.c115 .quick-panel .v-btn {box-sizing:border-box;min-height:44px;font-size:.9rem;letter-spacing:normal}
.c115 .quick-panel details {margin-top:6px;border-top:1px solid rgba(var(--v-theme-on-surface),.11)}
.c115 .quick-panel summary {display:flex;justify-content:space-between;align-items:center;font-weight:500;
 padding:10px 6px;min-height:46px;font-size:.94rem;border-radius:6px}
.c115 .quick-panel summary::after {content:"＋";opacity:.75}
.c115 .quick-panel details[open]>summary::after {content:"−"}
.c115 .quick-options {display:flex;flex-direction:column;gap:9px;padding:0 5px 8px;font-size:.84rem}
@container (max-width:500px) {.c115 .tools {margin-inline-start:0;width:100%}.c115 .tools button {flex:1}}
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


def _poster(job: dict) -> dict:
    # Use MP's same-origin image cache. The browser handles resource authentication.
    layers = [_el('span', str(job.get('title') or '剧')[:1], cls='placeholder')]
    url = poster_url(job.get('poster'))
    if url:
        layers.append(_el('VImg', src='api/v1/system/cache/image?url=' + quote(url, safe=''),
                          cover=True, alt='', transition=False))
    return _el('div', cls='art', children=layers, **{'aria-hidden': 'true'})


def _action(plugin_id, label, action, params=None, color='primary', **props):
    button = _el('VBtn', label, color=color, variant='tonal', size='small', type='button', **props)
    button['events'] = {'click': {'api': f'plugin/{plugin_id}/quick', 'method': 'post',
                                  'params': dict(params or {}, action=action)}}
    return button


def _cleanup_badge(job, cfg):
    if not cfg or job.get('origin') != 'subscribe' or job.get('tracking_stopped') or job['state'] in ('cancelled', 'archived'):
        return None
    if job['state'] != 'completed':
        if not cfg.get('watch_subscriptions'):
            return '处理已暂停', 'default'
        return ('上传后清理', 'warning') if cleanup_choice(job, cfg) else ('保留本地', 'default')
    state = (job.get('cleanup') or {}).get('state')
    if state in ('pending', 'failed', 'waiting_strm') and not cleanup_allowed(job, cfg):
        return '清理已暂停', 'warning'
    return {'completed': ('已清理', 'success'), 'running': ('清理中', 'info'),
            'waiting_strm': ('等待 STRM', 'info'),
            'pending': ('等待清理', 'warning'), 'failed': ('清理失败', 'error'),
            'paused': ('清理已暂停', 'warning')}.get(state, ('保留本地', 'default'))


def _local_manifest_present(job, directories):
    try:
        root = directories[job['source_key']]
        return all(str(local_file(item['source'], root)) == item['resolved_source'] for item in job['manifest'])
    except (ValueError, OSError, RuntimeError, KeyError, TypeError):
        return False


def _quick_menu(job, title, plugin_id, cfg, directories):
    actions = card_actions(job, cfg)
    if not actions:
        return []
    params = {'job_id': job['id'], 'revision': card_revision(job, cfg)}
    panel = 'c115-' + params['revision'][:20]

    def submit(label, action, color='primary', **extra):
        payload = dict(params, **extra)
        if action != 'check':
            payload['confirm'] = True
        return _action(plugin_id, label, action, payload, color, block=True)

    def option(label, hint, *buttons, danger=False):
        return _el('details', name=panel, children=[
            _el('summary', label, cls='text-error' if danger else ''),
            _el('div', cls='quick-options', children=[_el('div', hint), *buttons])])

    target = cfg.get('target_' + job['source_key']) or cfg.get('target_directory')
    badge = _cleanup_badge(job, cfg)
    mode = '' if not badge else badge[0]
    if job['state'] != 'completed' and badge:
        mode += '（单季设置）' if isinstance(job.get('cleanup_override'), bool) else '（跟随全局）'
    info = [_el('div', '115 上传目录　' + (directories.get(target) or '请检查目录设置')),
            _el('div', f"清单 {len(job.get('files') or [])} 个视频 · {mode}" if mode else '已自动归档',
                cls='text-warning' if badge and badge[1] == 'warning' else '')]
    if len(cfg['source_directories']) > 1:
        info.insert(0, _el('div', '本地库　' + (directories.get(job['source_key']) or '未找到')))
    children = [_el('div', title, cls='quick-name'),
                _el('button', '×', type='button', cls='quick-close', popovertarget=panel,
                    popovertargetaction='hide', **{'aria-label': '关闭操作菜单'}),
                _el('div', cls='quick-meta', children=info)]
    if 'check' in actions:
        if job.get('manual'):
            info.append(_el('div', '本季已手动推送或确认完结，检查通过会上传。', cls='text-warning'))
        children.append(submit('立即检查本地 STRM' if job['state'] == 'completed' else '立即检查本季', 'check'))
    use_strm = bool(cfg.get('strm_directory'))
    warning = ('将移除关联做种任务、下载源、硬链接及本季独占的附属文件'
               + ('（仅核验本地 STRM，不查询 115）。' if use_strm else '，不等待 STRM。'))
    if 'retry' in actions:
        children.append(option('重试本季', '仅重试本季失败或暂停的步骤。' +
                               (warning if job.get('cleanup_requested') and cleanup_allowed(job, cfg)
                                and (job.get('cleanup') or {}).get('state') != 'completed' else ''),
                               submit('确认重试', 'retry')))
    if 'cleanup_now' in actions:
        backfill_hint = ('按 TMDB ID、季号与集号核验本地 STRM 是否齐全（不查 115）。' if use_strm
                         else '逐个复核 115 文件 ID、大小和本地内容。')
        children.append(option('补执行本地清理', backfill_hint + warning +
                               '仅执行本季一次，不受全局开关限制，无法撤销。',
                               submit('确认核验并清理本季', 'cleanup_now', 'error'), danger=True))
    if 'cleanup_off' in actions or 'cleanup_on' in actions:
        enable = 'cleanup_on' in actions
        choices = [submit('仅本季上传后清理', 'cleanup_on', 'warning') if enable else
                   submit('仅本季保留本地文件', 'cleanup_off')]
        if 'cleanup_default' in actions:
            default = '上传后清理' if cfg['cleanup_after_upload'] else '保留本地'
            choices.append(submit('恢复跟随全局 · ' + default, 'cleanup_default'))
        cleanup_prefix = '单季设置优先，即使关闭全局也会生效。选择清理后，本地 STRM 核验通过' if use_strm else '单季设置优先，即使关闭全局也会生效。选择清理后，115 核验通过'
        children.append(option('本季清理设置', cleanup_prefix + warning, *choices))
    if 'automatic' in actions:
        children.append(option('恢复自动判断', '取消手动推送或总集数修正，重新按自动规则检查。',
                               submit('恢复并检查', 'automatic')))
    if 'push' in actions:
        children.append(option('直接推送当前视频', '跳过完结和齐全检查，缺集也会按转存完成处理。' +
                               (warning if cleanup_choice(job, cfg) else ''),
                               submit('确认推送当前视频', 'push')))
    if 'confirm' in actions:
        buttons = [submit('按自动识别的集数确认', 'confirm')]
        hint = '跳过完结等待，集数齐全后自动上传。'
        if 'correct' in actions:
            total = continuous_total(job)
            expected = len(job.get('required_episodes') or [])
            if expected and expected != total:
                hint += f' 当前识别为 {expected} 集，本地连续 {total} 集。仅在总集数有误且已播完时修正。'
            else:
                hint += f' 本地连续 {total} 集，请核实已播完。'
            buttons.append(submit(f'修正为 {total} 集并确认完结', 'correct', total=total))
        children.append(option('修正集数并确认完结', hint + ' 自定义集数可在设置中填写。', *buttons))
    if 'stop' in actions:
        children.append(option('停止跟踪本季', '本季所有本地库的任务移入订阅历史。保留文件和 MP 订阅，其他季不受影响。',
                               submit('确认停止跟踪本季', 'stop', 'error'), danger=True))
    return [_el('button', '⋯', cls='quick-trigger', type='button', popovertarget=panel,
                **{'aria-label': title + ' 的更多操作', 'aria-haspopup': 'dialog'}),
            _el('div', cls='quick-panel', id=panel, popover='auto', role='dialog', children=children,
                **{'aria-label': title + ' 的操作'})]


def _card(job: dict, plugin_id: str, cfg: dict | None, directories: dict) -> dict:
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
    badge = _cleanup_badge(job, cfg)
    missing = (cfg and 'cleanup_now' in card_actions(job, cfg) and not _local_manifest_present(job, directories))
    if missing:
        badge = ('本地缺失或不可用', 'default')
    if badge:
        header[0]['content'].append(_chip(*badge, **{'class': 'ma-0'}))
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
        labels = {'pending': '等待本地清理', 'waiting_strm': '等待本地 STRM 齐全',
                  'running': '本地清理中', 'completed': '本地清理完成',
                  'failed': '清理失败待重试', 'paused': '清理已暂停', 'disabled': '本地文件保留'}
        status = '' if badge else labels.get(cleanup.get('state'), '本地文件保留')
        plan = (cleanup.get('plan') or {}).get('files') or []
        if plan:
            status += f" · 已清理{sum(x.get('state') == 'deleted' for x in plan)}/{len(plan)}个本地文件"
        if cms:
            status += ' · ' + {'sent': '已通知 CMS', 'failed': 'CMS 通知失败', 'paused': 'CMS 通知暂停'}.get(
                cms.get('state'), '等待通知 CMS')
        if status:
            header.append(_el('div', status.removeprefix(' · '), cls='note' if _history(job) else 'note text-warning'))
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
    details = _el('details', children=[
        _el('summary', children=[_poster(job), _el('div', children=header)]), _el('div', cls='body', children=body)])
    menu = _quick_menu(job, title, plugin_id, cfg, directories) if cfg and not missing else []
    return _el('div', cls='season', children=[details, *menu])


def page(jobs: list[dict], error: str, pending_subscriptions: list[dict] | None = None,
         plugin_id: str = 'Completed115Transfer', enabled: bool = False,
         subscriptions: list[dict] | None = None, watching: bool = True, *,
         cfg: dict | None = None, directories: dict | None = None, feedback: tuple[str, bool] | None = None) -> list[dict]:
    """Render the current queue and history with state-specific actions."""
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
        _chip(('运行中' if watching else '已暂停') if enabled else '未启用', 'success' if enabled and watching else 'warning'),
        _el('span', f'MP 在订 {active} 项'), _el('span', f'累计转存 {completed} 季')])]
    if not enabled:
        cfg = None
    if cfg:
        tools = [_action(plugin_id, '刷新状态', 'refresh', color='default')]
        if watching:
            tools.append(_action(plugin_id, '立即同步并检查', 'sync'))
        content[0]['content'].append(_el('div', cls='tools', children=tools))
    if feedback:
        content.append(_alert(feedback[0], 'success' if feedback[1] else 'warning', **{'class': 'mb-3'}))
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
            _el('div', cls='grid', children=[_card(j, plugin_id, cfg, directories or {}) for j in items]) if items else
            _el('div', empty, cls='text-center text-medium-emphasis py-8')]))
    return [_el('style', _REPORT_CSS), _el('div', cls='c115', children=content)]
