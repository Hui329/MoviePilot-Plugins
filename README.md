# 完结剧集转存115

MoviePilot V3 插件：同步MP当前及新增电视剧订阅；某一季播完、集数齐全且稳定后，使用MP原生存储接口仅上传视频到115。
手动删除订阅后停止跟踪；MP正常完成订阅后继续等待完结并上传。
满足完结条件后自动上传，详情页只显示进度和结果。支持按本地库选择目标、自动重试和任务恢复。
**不上传字幕、海报、NFO等附属文件，不触发刮削。整季上传后可联动已有CMS通知V3；可选按季清理本地文件及做种任务，默认关闭清理。**

v0.7.0 未上传完成的季默认跟随全局清理开关。卡片可单独保留、清理或恢复跟随全局。已转存的季需在订阅历史逐一确认补清理，重新核对 115 文件 ID、当前路径、大小和本地内容。单季明确开启及手动补清理独立于全局开关。

v0.6.0 在订阅卡片右上角加入「⋯」，可检查本季、重试、推送、修正集数或停止跟踪。顶部可以刷新状态或同步并检查。批量重试和自定义总集数仍在设置里。

支持当前及历史任务的分季海报，按用途分组配置，一次性操作保存后复位。按明确的剧集和季号唤醒任务。详情页分为“当前订阅”和“订阅历史”，支持展开单季明细。MP 正常完成且没有本地视频的季默认在至少 24 小时复查后自动归档，同季迟到入库可恢复。归档不计作 115 上传成功。

配置和行为详见 [插件使用说明](plugins.v3/completed115transfer/README.md)。

## 仓库结构

```text
package.v3.json
plugins.v3/completed115transfer/
  __init__.py       # 生命周期、事件、任务状态、管理API
  host.py           # MP V3公开接口适配；原生路径预览与单视频上传
  logic.py          # 季集、路径、清单和完结复查规则
  cleanup.py        # 精确按季清理、文件身份校验和中断恢复
  ui.py             # MP原生配置页和任务详情
  README.md
tests/v3/completed115transfer/
scripts/build_release.py
```

## 安装

MP插件市场使用GitHub仓库的 **main分支**，不直接安装任意本地ZIP。

发布到自己的插件仓库：把 `package.v3.json` 和 `plugins.v3/completed115transfer/` 放入仓库main分支；
若已有 `package.v3.json`，**合并**其中的 `Completed115Transfer` 条目，不覆盖其他插件。
在MP插件市场设置中添加自己的仓库根地址，例如 `https://github.com/你的账号/你的插件仓库`，再安装本插件。

本地开发联调可将本目录作为完整插件仓库挂载到MP容器内，并把**容器内路径**加入
`PLUGIN_LOCAL_REPO_PATHS`；按MP的本地插件仓库流程同步/安装。可设置 `PLUGIN_AUTO_RELOAD=true`。
这些配置采用MP官方V3开发指南的本地仓库机制，不需要修改主程序。

提供的ZIP是便于转移或放入仓库的源码包，不代表已发布到GitHub或已在当前机器安装MP。

## 本地检查

使用Python 3.12+运行无第三方依赖的离线测试：

```sh
python -m unittest discover -s tests/v3/completed115transfer -v
python -m compileall -q plugins.v3
python scripts/build_release.py
```

生产环境使用MP自己的Python环境，无需安装额外插件依赖。
测试通过后仍需在真实MP V3宿主加载一次，核对目录选择、自动上传、禁用/重载和u115复制。

## 参考合同

- [MP插件规范](https://wiki.movie-pilot.org/zh/plugin)
- [官方V3开发指南](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Plugin_Development.md)
- [原生整理公开入口](https://github.com/jxxghp/MoviePilot/blob/v3/app/chain/transfer/workflow.py)
- [存储查询和操作](https://github.com/jxxghp/MoviePilot/blob/v3/app/chain/storage.py)
- [只读历史SDK](https://github.com/jxxghp/MoviePilot/blob/v3/app/sdk/queries.py)
- [参考上传插件](https://github.com/sanqianxingluo/MoviePilot-Plugins/tree/main/plugins.v3/p115autoupload)

首版使用当前V3公开合同并进行启动能力检查。未复制参考插件的Cookie上传实现。
