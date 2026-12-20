# Tracker 专用 SOCKS5 代理开发计划

基于 [PRD v0.1](bt-tracker-socks5-prd.md) 和 `9e72735`。工作分支为 `feature/bt-tracker-socks5`。按下列顺序开发，先保证 TCP 路径隔离，再接入 UDP。各阶段的验收结果记录在本文末尾。

## 工作拆分

- [x] P0 基线。用独立构建目录生成原版 aria2c，执行 CppUnit，记录依赖、可用协议及已有失败。
- [x] P1 配置。注册五个选项，校验最终合并的配置，覆盖 CLI、配置文件和 RPC 创建路径。验证空值恢复、凭据脱敏和磁力链接继承。对应 A01、A05、A07。
- [x] P2 协议。实现地址编解码、认证协商、CONNECT 和 UDP ASSOCIATE 非阻塞状态机。单测覆盖分段响应、拒绝降级、畸形数据、地址类型与长度边界。
- [x] P3 M1。仅在 HTTP announce 的内部任务标记代理，使用独立连接，保持 TLS 目标名，隔离通用代理、重定向与连接池。接入事件循环和超时。通过本地代理、Tracker 和 Peer 验证 A01–A08。
- [x] P4 M2。以独立的 SOCKS5 控制连接及 UDP 套接字承载代理 announce，复用现有 UDP Tracker 协议逻辑，保留 DHT 原有路径。验证中继、事务、取消、超时和重新关联。通过 A09–A12。
- [x] P5 交付。补充使用手册和复现命令，运行单元、集成、无 BT 构建及差异检查，记录实际结果和未覆盖的场景。

## 设计约束与验证方法

1. 专用配置仅影响 Tracker 请求。连接失败、DNS 失败和协议拒绝均走现有 Tracker 失败流程，禁止隐式直连。仅显式关闭 UDP 代理才沿用已有 UDP 路径。
2. 用事件驱动的增量读写处理握手。首版不跨 announce 复用代理隧道或 UDP 关联，以减少连接池污染、跨任务事务混淆和失效连接 ID。
3. 本地测试使用可区分的代理与直连端点。以独立观测到的请求、目标域名、Peer 数据、输出文件和失败路径为准。回归检查普通下载、未配置代理和并发任务。
4. 以 PRD 编号追踪结果。不能复现的场景单列，不将设计预期当作实测结果。

## 执行记录

P0 已通过。原版于 Linux x86_64 使用 GCC、OpenSSL、c-ares 和 CppUnit 构建，975 个测试全部通过。P2 增加 5 个单测，合计 980 个通过。

M1 首轮通过 11 个本地集成测试，覆盖直连、HTTP、HTTPS 磁力链接重定向、认证与备用 Tracker、远程和本地解析、IPv6 代理、超时、证书错误、RPC 任务隔离。

M1 追加的 announce 生命周期和代理恢复用例通过。

M2 已完成。在 DHT 关闭的情况下，客户端通过带认证的 SOCKS5 中继完成 UDP Tracker 请求和文件下载。打开 DHT 后，本地 DHT 引导节点收到直连数据包。另用本地 Dante 1.4.2 独立验证了 TCP CONNECT 和 UDP ASSOCIATE，两个测试均完成了 Peer 文件传输。

## 使用方法

在 `aria2.conf` 中添加下面一行，将端口换成本机 SOCKS5 服务端口。

```ini
bt-tracker-proxy=socks5://127.0.0.1:7890
```

也可以在创建任务时指定。

```sh
aria2c --bt-tracker-proxy=socks5://127.0.0.1:7890 example.torrent
```

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `bt-tracker-proxy` | 空 | 支持域名、IPv4、带方括号的 IPv6。留空沿用原有网络设置 |
| `bt-tracker-proxy-user`、`bt-tracker-proxy-passwd` | 均为空 | 需要认证时成对设置，每项 1–255 字节，不能内嵌在地址中 |
| `bt-tracker-proxy-remote-dns` | `true` | 由代理解析 Tracker 域名。设为 `false` 时仅将解析改回本地 |
| `bt-tracker-proxy-udp` | `true` | 代理必须支持 UDP ASSOCIATE。显式设为 `false` 才允许 UDP Tracker 使用原有 IPv4 DHT 直连通道 |

专用代理覆盖通用代理和 `no-proxy` 的 Tracker 路由。请求失败按 Tracker 规则重试或切换，绝不自动直连。RPC 在 `aria2.addUri`、`aria2.addTorrent` 的 options 中使用相同参数名，值为字符串。已有任务不支持热切换。详细用法见 [aria2c 手册](manual-src/en/aria2c.rst)。

## 代码定位

| 入口 | 实现 |
| --- | --- |
| 配置合并与校验 | [TrackerProxy.cc](../src/TrackerProxy.cc)、[OptionHandlerFactory.cc](../src/OptionHandlerFactory.cc)、[RpcMethod.cc](../src/RpcMethod.cc) |
| 路由选择 | [TrackerWatcherCommand.cc](../src/TrackerWatcherCommand.cc) 只标记内部 HTTP announce，或为 UDP announce 分配独立命令 |
| 握手及 DNS | [Socks5Handshake.cc](../src/Socks5Handshake.cc) 负责协议编解码，[Socks5Session.cc](../src/Socks5Session.cc) 管理事件、地址解析、认证和超时 |
| HTTP / HTTPS | [TrackerHttpConnectCommand.cc](../src/TrackerHttpConnectCommand.cc) 将隧道和原始请求交给现有 HTTP/TLS 逻辑。代理套接字不进入连接池 |
| UDP | [UDPTrackerProxyCommand.cc](../src/UDPTrackerProxyCommand.cc) 管理中继和控制连接。[UDPTrackerClient.cc](../src/UDPTrackerClient.cc) 管理事务和 Peer 列表。域名响应通过关联、端口、操作和事务 ID 校验后，锁定签发连接 ID 的目标地址 |

## 验收结果

测试平台为 Debian 13 x86-64。端到端测试使用真实 aria2c 做种和下载，比较完整的 64 KiB 文件内容。代理模拟器从 `127.0.0.2` 转发，直连客户端使用 `127.0.0.1`。除专门的 DHT 和 WebSeed 用例外，关闭其他节点来源。测试代码见 [Socks5HandshakeTest.cc](../test/Socks5HandshakeTest.cc) 和 [tracker_proxy_test.py](../test/tracker_proxy_test.py)。

| PRD | 对应集成用例（省略 `test_`） | 结果 |
| --- | --- | --- |
| A01 | direct、legacy_http_proxy、webseed_and_extra_tracker | 通过。原有 HTTP 代理和普通 WebSeed 路由保留 |
| A02 | http | 通过。专用代理优先，获取 Peer 后直连下载 |
| A03 | https_magnet、bad_certificate、unsupported_redirect | 通过。跨域重定向、SNI、证书错误及非 HTTP 跳转均符合预期 |
| A04 | local_dns、local_dns_failure、udp_local_dns | 通过。额外使用 strace 检查默认配置下的 HTTP、HTTPS 和 UDP 请求，目标域名进入 SOCKS5 帧，未观察到 53 端口查询 |
| A05 | auth_denied、invalid_cli、auth_config_and_failover | 通过。未回显密码，认证失败不直连 |
| A06 | proxy_offline、proxy_recovery、peer_survives_proxy_failure | 通过。代理恢复后可重试，已建立的直连下载可独立完成 |
| A07 | rpc_isolation | 通过。并发任务可选用不同代理、清空代理或直接下载普通文件，查询不返回代理密码 |
| A08 | lifecycle、handshake_timeout | 通过。观察到启动、周期更新、完成和停止，握手等待期间 RPC 可响应 |
| A09 | udp_no_dht | 通过。关闭 DHT 后仍可代理下载，忽略错误中继、分片、短包、错端口及错误事务 |
| A10 | udp_concurrent、udp_recovery_and_dht | 通过。并发事务隔离、控制连接断开后新建关联、DHT 直连 |
| A11 | udp_refused、udp_direct_opt_out、udp_timeout | 通过。默认不回退，显式选择时才直连 |
| A12 | ipv6_proxy、udp_ipv6_relay、udp_ipv6_tracker、cancel | 通过。覆盖 IPv4、IPv6、localhost，交替强制取消 6 次并检查进程套接字数 |

| 构建 | CppUnit | 本地集成 |
| --- | ---: | ---: |
| 原版 OpenSSL + c-ares | 975 通过 | 未运行新功能用例 |
| 优化版 OpenSSL + c-ares，epoll | 980 通过 | 29 通过 |
| GnuTLS + libaria2，无 c-ares，select | 988 通过 | 29 通过 |
| ASan + UBSan，poll | 980 通过 | 29 通过，未报告内存或未定义行为错误 |
| 关闭 BitTorrent 和 c-ares | 588 通过 | 不适用 |

另通过 Sphinx 严格模式生成英文 man 页、Bash 补全语法检查及 Git 空白字符检查。

## 复现

参照 [README.rst](../README.rst) 准备 Autotools、gettext、C++ 编译器、OpenSSL、c-ares 和 CppUnit。集成测试另需 Python 3、OpenSSL 命令、可绑定的回环地址和本地端口。从仓库根目录执行下列命令。

```sh
autoreconf -i
mkdir -p ../build-aria2
cd ../build-aria2
../aria2/configure --disable-nls --without-gnutls --with-openssl --with-libcares
make -j4 check
src/aria2c --no-conf --help=bt-tracker-proxy
ARIA2C="$PWD/src/aria2c" python3 -B ../aria2/test/tracker_proxy_test.py
```

## 限制和使用注意

- 仅在 Linux 回环网络实测，未访问公共 Tracker，未验证 Windows、macOS 或具体运营商环境。
- SOCKS5 本身不加密用户名和密码。请使用可信代理，保护配置文件和保存的会话文件。Peer 直连会暴露本机出口地址，Tracker 记录代理出口可能影响其他节点主动连入。
- UDP 中继接受数值地址、通配地址或与代理配置相同的主机名。为避免额外本地解析，独立的中继域名会被拒绝。不重组 SOCKS5 UDP 分片。
- 禁用异步 DNS 时，代理主机和显式选择的本地目标解析沿用系统同步解析器，耗时受系统设置影响。
