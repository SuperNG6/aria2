# PRD · 面向 docker-aria2 的静态构建与发布

## 目标和决定

在 `SuperNG6/aria2` 中构建一次，经验证后交给标准版和 a2b 版 Docker 镜像复用。使用 Debian 13 维护的静态库和 glibc，保留发行版的安全回补。优先保证下载功能和运行时兼容性。Linux 产物不得依赖动态加载器或系统共享库才能启动，在最小文件系统内也要能解析域名、校验证书和下载数据。

GitHub Actions 直接启动官方 `debian:13` 容器。无需维护编译用 Dockerfile 或额外的工具链镜像，不引入 musl 或上游依赖源码构建。下载器自带的 wslay 继续随仓库编译。Windows、macOS、Android 保留原构建策略，增加版本清单与统一的发布校验。

## 交付和触发条件

| 入口 | 范围 | 对外发布 |
| --- | --- | --- |
| 每周一 03:23 UTC（北京时间 11:23） | 五种 Linux 架构，依赖差异报告，已验证的测试包 | 无 |
| 手动运行 Release binaries，版本号留空 | 全部 13 个架构 | 无 |
| 在 master 手动指定新版本或推送匹配的正式标签 | 全部 13 个架构，校验每一个压缩包和依赖表 | 所有任务通过后才创建 GitHub Release |

正式发版前，Codex 按 [AGENTS.md](../AGENTS.md#codex-writes-the-release-notes-before-publishing) 对比上次发布，将面向用户的中文说明随源码提交到 `doc/releases/<完整标签>.md`。工作流在构建前检查对应文件，发布时在正文后附加下载指引和折叠的依赖表。定时检查和版本号留空的构建无需准备说明。

每周检查跟随 Debian 13 的 main、updates 和 security。更新先生成候选构建，维护者通过 Actions 的任务摘要查看相对最新正式版的修订号变化。正式发布时重新解析当批次的环境和依赖并重新测试。定时检查没有发布入口，不写回代码或修改现有标签。

## 实施计划与验收标准

### 1. 同批次使用相同环境

- 每批从 `debian:13` 解析一次镜像摘要。仓库不写死摘要。五个 Linux 架构使用相同的镜像与前一日 UTC 零点的 Debian 软件包快照，给镜像归档留出同步时间。
- APT 校验签名与包摘要。历史快照允许过期的 Release 时间戳。索引、包或目标架构不可用时，任务失败，避免不同架构悄悄切换来源。
- 在包内记录源码提交、镜像摘要、快照日期、目标架构、工具链、完整包修订号和程序 SHA-256。记录链接器选择的静态库文件、所属包及摘要，便于区分交叉工具链和目标系统的开发包。

### 2. 复用编译结果

- 使用 Actions Cache 保存 ccache，按 Debian 大版本、目标架构、提交和快照区分。相同架构允许回退到之前成功构建的缓存。编译器按内容识别，ccache 检查源码、头文件及编译选项。
- 缓存不包含整个构建目录、发布程序、测试结果或 Debian 包索引。每轮重新运行 configure、链接、检查和测试。冷缓存必须能完成构建，复编时在日志中展示命中统计。

### 3. 验证交付的 Linux 程序

| 目标 | 执行方式 | 检查 |
| --- | --- | --- |
| amd64 | 原生 | ELF64、x86-64、50 项本地集成用例 |
| arm64 | qemu-aarch64 | ELF64、AArch64 |
| armv7 | qemu-arm | ELF32、ARM、硬浮点 ABI |
| i386 | qemu-i386 | ELF32、Intel 80386 |
| riscv64 | qemu-riscv64 | ELF64、RISC-V |

- 全部目标用 readelf 检查 ELF 类型、CPU、PT_INTERP 和 DT_NEEDED。用目标程序检查功能、依赖版本、即时清理、Tracker 代理和 HTTP 重试选项。
- 从最终压缩包提取程序，先核对清单中的提交、目标和 SHA-256。用空文件系统构建等价于 FROM scratch 的测试容器，仿真时额外放入静态 QEMU。在内部网络提供临时 HTTPS、SFTP 和 RPC 测试，端口不映射到公网。
- 不挂载 CA 时，必须因不信任证书失败。挂载临时 CA 后，异步及同步 DNS 都应通过，HTTPS、SFTP 的文件摘要必须匹配。验证 SQLite Cookie、GZip 和实际 XML-RPC 响应。使用空的 OpenSSL 模块目录。
- amd64 额外在有 IPv6 的 Linux runner 上直接运行刚解压的程序，验证 BT 文件选择、HTTP 下载选项及 Tracker 代理。测试失败时不上传该架构交付包。

### 4. 版本报告与发布校验

- 每个压缩包提供 `build-info.json`。Linux 核对程序实际报告与 pkg-config 版本，单列 Debian 完整修订号。其他平台按实际构建的依赖头文件记录版本，系统动态组件注明由系统提供。
- 发布任务读取所有压缩包的清单，验证目标、提交和程序摘要，检查五种 Linux 架构的镜像及快照一致。Release Notes 自动生成跨平台依赖版本表和 Linux 的 Debian 包明细。不同架构的版本有差异时分别显示。
- 使用发行包的 SHA256SUMS 校验外层压缩包。清单用于核对包内程序和追溯依赖。上一版有清单时校验 GitHub 附件摘要并读取清单对比。首个基准 v1.37.0-superng6.3 未携带清单，使用[五份构建日志](https://github.com/SuperNG6/aria2/actions/runs/50711708832)核实的修订号。
- 发布前核对完整的 13 个目标。缺包、摘要不匹配、功能缺失或测试失败均阻止发布。

## 本地复现

在有 Docker、Git、jq、OpenSSL、Python 3、IPv6 的 x86_64 Linux 主机和干净的 Git 检出目录中运行。脚本只复制 Git 跟踪的文件。以下示例测试 amd64，可将目标改成其他 Linux 架构并复用对应的缓存目录。

```bash
set -euo pipefail
export TARGET=linux-amd64 GITHUB_SHA="$(git rev-parse HEAD)"
export RUNNER_TEMP="$PWD/build/release-cache/$TARGET"
batch=$(GITHUB_EVENT_NAME=workflow_dispatch bash .github/linux/batch.sh)
export DEBIAN_IMAGE="$(sed -n 's/^image=//p' <<<"$batch")"
export DEBIAN_SNAPSHOT="$(sed -n 's/^snapshot=//p' <<<"$batch")"
bash .github/linux/run.sh
tar -xOf "dist/aria2-$TARGET.tar.gz" ./build-info.json | jq .
GITHUB_REPOSITORY=SuperNG6/aria2 python3 -B .github/dependency_report.py
```

最后一行需要已登录的 GitHub CLI。若重放历史批次，可从已验证的清单获取对应的镜像和快照。包中编译时间和运行环境信息可能改变，验收依据是当前包的摘要校验及功能验证。

## 边界与回滚

- 仅验证常规 Docker DNS、TLS 和本地网络场景。外部 CA 证书、DNS 配置、下载目录权限、特殊 NSS 服务及用户自定义 TLS 模块仍由运行环境负责。QEMU 覆盖用户态执行，真机内核和硬件行为另行验证。
- 此改造不改变 docker-aria2 的镜像下载地址、文件清理钩子或已挂载配置。切换镜像前需单独验证 `.aria2.parts` 的移动、保留和清理行为。
- 安全更新必须重新编译静态程序，并在容器内替换程序。若出现回归，镜像切回上一可用标签和对应的 SHA256SUMS，不覆盖历史附件。任何通过记录都只对已覆盖的版本和场景有效。
