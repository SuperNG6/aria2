# BT 小文件过滤联调交接

本文记录三个源码仓库的联调结果。对应的 [产品要求与接口规格](bt-file-filter-spec.md) 和 [实施计划](bt-file-filter-plan.md) 随核心一起维护。

## 代码位置

三个仓库使用同名分支 `integration/bt-file-filter`。各自执行 `git fetch origin` 后切换到该分支即可接续。查看差异时，请按下表选取各自的基线。

| 仓库 | 分支起点 | 主要改动 |
| --- | --- | --- |
| [aria2](https://github.com/SuperNG6/aria2/tree/integration/bt-file-filter) | master · `4a30646f` | `download_helper.cc` 在创建 BT 内容时筛选。`bittorrent_helper.cc` 生成 1 起始的文件索引范围。`RpcMethodImpl.cc` 沿用已有文件选择和重启机制。 |
| [AriaNg](https://github.com/SuperNG6/AriaNg/tree/integration/bt-file-filter) | master · `b7471f0` | `aria2SettingService.js` 识别当前核心，`new.js` 在添加时传阈值，`ariaNgBtFileFilterService.js` 向新核心批量提交。详见 [前端 PRD](https://github.com/SuperNG6/AriaNg/blob/integration/bt-file-filter/docs/prd/bt-small-file-filter.md)。 |
| [docker-aria2](https://github.com/SuperNG6/docker-aria2/tree/integration/bt-file-filter) | **dev** · `7b32717` | Rust helper 的 `init.rs` 和 `banner.rs` 处理启动参数与展示。标准版、aria2b 版共用 [配置和升级约定](https://github.com/SuperNG6/docker-aria2/blob/integration/bt-file-filter/docs/configuration.md#bt-小文件过滤)。 |

## 先看这三个约定

1. `aria2.getVersion` 的 `enabledFeatures` 包含 `BitTorrent File Filter` 时，AriaNg 直接把 `bt-min-file-size` 交给核心，不再为了过滤而暂停新任务。旧核心保留浏览器流程。同一地址更换核心后刷新页面。
2. 选项值如 `100MB`，最小启用值为 `1MB`，`0` 关闭。页面开关关闭时沿用服务器默认值。预设阈值只作用于新任务，已有任务可从正在下载页单独批量处理。批量过滤不会重新勾选用户手动排除的文件，文件是否删除继续由原清理策略决定。
3. 等待添加或批量请求被服务器受理后即可关闭页面。“稍后下载”仍会暂停内容任务。BT 分片会跨越文件边界，不能把收到少量相邻数据视为重新选中了文件。核对结果时以 `getFiles` 的 `selected`、任务状态和清理模式为准。

## 验收记录

- 在 Debian 13 构建开启 BitTorrent、OpenSSL、WebSocket 和 CppUnit 的 aria2c。`make -C build check` 实际执行 1,000 项 CppUnit 用例并通过。`ARIA2C="$PWD/build/src/aria2c" python3 -B test/bt_file_selection_test.py` 的原有 13 项和新增的手动改选会话恢复用例分别通过。新用例验证重启并切换全局阈值后，小文件可以保持选中，大文件可以保持排除，任务仍暂停。
- AriaNg 运行 `npm test`、标准版和 AllInOne 构建、两种构建的 Chromium 模拟 RPC 验收。手机宽度下，批量提交曾短暂同时显示三个输入框。改用同一个阈值输入框，回归覆盖运行中的只读快照和完成后的可编辑状态。
- 在本机临时目录用独立的下载端、做种端和本地 tracker 运行 AriaNg 的 `test/aria2/real-aria2*.cjs` 场景。将容器主机名、端口、路径和 Chromium 启动位置映射到本机。新核心通过 11 项 BT 场景，旧版 aria2 1.37.0 通过 10 项 BT 场景，另有 5 项路径、混合提交和队列场景通过。
- 关键实测先关闭唯一的 AriaNg 页面，再启动磁力链接的做种端。新核心在页面关闭期间完成下载，5 个文件仅选中第 1、3 项，两项内容校验一致，其余三项在该测试的完成清理模式下均不存在。旧核心按原设计在重新打开页面后恢复筛选。
- docker-aria2 的 Rust 格式、检查、Clippy、32 项本机测试及 Shell 静态检查通过。另有 11 项容器专属测试跳过。对照本机核心的版本、帮助和 AllInOne 内容核对了 Dockerfile 所需的能力标识与选项。

## 镜像和发布边界

本次只交付联调分支。Dockerfile 从两个仓库的 GitHub `releases/latest` 下载制品，本地修改或分支推送不会更新现有镜像。按 [Docker 开发规格](https://github.com/SuperNG6/docker-aria2/blob/integration/bt-file-filter/docs/DEVELOPMENT_SPEC.md#2-构建产物与依赖) 的顺序，先准备含标识的核心 Linux 包和校验文件，再准备支持该标识的 AriaNg AllInOne，最后构建 Docker dev 镜像。前端新文案目前按开发规则提供英文和简体中文，正式发布前还需完成其他语言和发布校验。

未合并，未发布。依 docker-aria2 的 AGENTS.md，未构建 Docker 镜像、未启动测试容器或运行完整容器回归。获得对应授权和配套制品后，再检查标准版与 aria2b 版、旧卷升级和两代 s6 的启动链。容器场景见 `tests/cases/configuration.sh` 和 `tests/README.md`。
