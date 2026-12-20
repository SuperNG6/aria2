# aria2c 产品需求文档 · BitTorrent Tracker 专用 SOCKS5 代理

| 项目 | 内容 |
| --- | --- |
| 版本 | v0.1，待评审 |
| 源码基线 | aria2 `master`，提交 `9e72735` |
| 适用范围 | 启用 BitTorrent 的 aria2c，覆盖命令行、配置文件和 RPC 新建任务 |
| 交付阶段 | M1 支持 HTTP / HTTPS Tracker，M2 补齐 UDP Tracker |

本文描述拟议功能。示例参数在上述基线版本中尚不可用。

## 1. 用户需求与成功标准

部分用户可以直接连接 BT 节点，但本地网络无法解析或连接部分 Tracker，导致任务长时间找不到可用 Peer。用户希望通过已有的 SOCKS5 服务获取 Peer 列表，同时保留本地网络的上传和下载带宽。

**核心场景**：用户只添加一行配置，再像往常一样打开种子文件或磁力链接。

```ini
bt-tracker-proxy=socks5://127.0.0.1:7890
```

在仅代理端能访问 Tracker 的测试网络中，aria2c 应能通过 Tracker 发现此前未知的 Peer，直接连接该 Peer，完成文件下载并通过完整性校验。代理端应只观察到 Tracker 相关通信，客户端不得直连受代理保护的 Tracker。关闭代理服务后，已建立的 Peer 连接应能继续传输。

## 2. 流量边界

以下为 M2 完成后，配置专用代理并保留其余默认值时的行为。

| 请求 | 预期路径 |
| --- | --- |
| HTTP、HTTPS Tracker | 通过 SOCKS5 CONNECT 建立隧道，HTTPS 仍由 aria2c 与 Tracker 完成 TLS 握手 |
| UDP Tracker | 经 SOCKS5 UDP ASSOCIATE 返回的中继转发，包括 Tracker 协议的 connect 和 announce |
| Tracker 域名及受支持的重定向目标 | 默认交给代理解析 |
| Peer 握手、磁力链接元数据交换、文件上传及下载 | 保持直连，Tracker 返回的 Peer 地址不继承代理配置 |
| DHT、PEX、LPD | 沿用原有节点发现路径，专用代理不改变这些功能的启用状态 |
| WebSeed、普通 HTTP/HTTPS/FTP 下载、下载种子文件本身 | 沿用各自已有的网络与代理配置 |
| RPC 服务 | 原有监听、访问方式不变 |

覆盖种子内置 Tracker、磁力链接的 `tr` 参数和用户通过 `bt-tracker` 增加的地址。按请求用途决定路径，即使 Tracker 和普通文件位于同一主机也应分别处理。

本期不提供 Peer 代理、按域名分流、代理轮换、全局 SOCKS5 下载代理或图形配置界面。没有可用 Tracker 的磁力链接仍依赖已有的节点发现机制。

## 3. 配置约定

| 参数 | 默认值 | 行为 |
| --- | --- | --- |
| `bt-tracker-proxy` | 空 | 指定 `socks5://主机:端口`。空值保留原有行为 |
| `bt-tracker-proxy-user` | 空 | SOCKS5 用户名 |
| `bt-tracker-proxy-passwd` | 空 | SOCKS5 密码 |
| `bt-tracker-proxy-remote-dns` | `true` | 对走代理的请求使用远程解析。设为 `false` 时在本地解析，再经代理访问目标 IP |
| `bt-tracker-proxy-udp` | `true` | UDP Tracker 也走代理。显式设为 `false` 时允许使用原有 UDP 直连路径 |

### 3.1 使用示例

命令行指定代理并下载本地种子文件。

```sh
aria2c --bt-tracker-proxy=socks5://127.0.0.1:7890 example.torrent
```

若代理只支持 TCP，且用户接受 UDP Tracker 直连，可在配置文件中显式选择以下行为。

```ini
bt-tracker-proxy=socks5://127.0.0.1:7890
bt-tracker-proxy-udp=false
```

此时 UDP Tracker 可能在本地解析域名。若不接受 UDP 直连，应保留默认值，允许不支持 UDP 的代理导致该次请求失败。

### 3.2 生效范围与优先级

1. 没有专用代理地址时，其他四项不启用代理。现有 HTTP 代理、环境变量和 UDP 行为保持不变。
2. 有专用代理时，受其管理的 Tracker 请求优先使用该代理，不叠加通用代理，也不因 `no-proxy` 匹配而直连。Tracker 专用选项不得改变其他请求。
3. 配置文件提供默认值，命令行可覆盖，RPC 的 `aria2.addUri` 和 `aria2.addTorrent` 可按任务覆盖。显式清空地址恢复该任务原有路由。磁力链接生成的后续下载任务继承该配置。
4. 首版仅要求创建任务时生效。不同任务的代理地址、凭据、连接及 UDP 会话必须隔离。运行中热切换不在首版范围内。

### 3.3 参数校验

- 地址支持域名、IPv4 和带方括号的 IPv6，端口范围为 1–65535。拒绝非 SOCKS5 协议、缺失主机或端口、内嵌凭据、非空路径、查询串和片段。
- 用户名与密码均为空时使用无认证模式。配置认证时两项必须同时提供，每项为 1–255 字节，不接受无认证降级。
- 非法配置应在发起网络请求前报告参数名和原因。RPC 新建任务返回参数错误，不得静默忽略错误并直连。

## 4. 运行时行为

### FR-01　覆盖完整 announce 生命周期

启动、周期更新、下载完成及停止时，所有按原逻辑应发送的 announce 都须遵循同一代理策略。保持原有 Tracker 分组、顺序、重试间隔和停止时限。某个 Tracker 不可用时，允许按原有规则继续尝试其他 Tracker。

### FR-02　DNS、重定向与 HTTPS

远程解析开启时，客户端仅可为建立代理连接解析代理自身的主机名，不得预解析 Tracker 域名或在代理解析失败后改用本地解析。使用 IP 字面量时直接传递地址。支持的 HTTP/HTTPS 重定向每一跳均继承代理策略，无法保证该策略时终止该次请求。保留目标主机的 Host、TLS SNI 和原有证书校验策略，禁止为绕过错误自动关闭校验。

### FR-03　UDP 中继与 DHT 隔离

代理 UDP Tracker 应在 DHT 关闭时独立工作，且不得为此开启 DHT。保持 SOCKS5 控制连接，连接断开后废弃关联的中继和 Tracker Connection ID，后续按重试策略重新建立。多个 Tracker 并发时，即使请求使用域名而响应携带 IP，也要将回复交给正确的任务，并丢弃非预期中继或不匹配事务的响应。

### FR-04　错误与恢复

| 情况 | 用户可观察到的行为 |
| --- | --- |
| 代理拒绝连接、超时或认证失败 | 显示失败阶段，进入现有 Tracker 失败处理流程 |
| 代理无法解析 Tracker 或拒绝目标 | 保留代理策略，按原有规则尝试其他 Tracker |
| 代理拒绝 UDP ASSOCIATE 或中继超时 | 仅该 UDP 请求失败，HTTP/HTTPS Tracker 仍可工作 |
| 所有 Tracker 失败 | 不将任务标为下载成功，不中断已有 Peer 传输，按原机制等待重试或其他节点来源 |
| 代理恢复 | 下次正常重试可重新建立代理连接，无需重启 aria2c |

任何受代理保护的请求失败后都不得自动回退直连。握手和等待响应必须有超时限制，沿用适用的 Tracker 连接与请求超时设置。代理卡顿不得阻塞其他任务、RPC 或正常退出。

### FR-05　可诊断性与隐私

日志应能区分 Tracker 协议、选用路径、失败阶段和原因。日志、错误信息、RPC 选项查询不得明文回显代理密码。诊断信息避免输出含私有 Tracker passkey 的完整 URL。

使用说明必须提醒用户：

- Peer 直连会向对端暴露本机网络出口 IP。SOCKS5 本身不加密代理认证和普通 HTTP/UDP 内容，应使用可信代理。
- Tracker 可能记录代理出口 IP 和本机监听端口，导致其他 Peer 难以通过该记录主动连入。保留用户原有的 `bt-external-ip` 设置，不自动探测或额外上报公网 IP。
- 代理可达不保证存在活跃 Peer，也不保证下载速度。

## 5. 里程碑与发布条件

| 阶段 | 交付内容 | 发布条件 |
| --- | --- | --- |
| M1 | 参数、认证、HTTP/HTTPS 隧道、DNS、重定向、错误处理及 Peer 直连验证 | 通过下表 M1 用例。若提供测试版，代理开启且 UDP 代理默认为真时，明确报告 UDP 代理尚未支持并跳过该请求，禁止静默直连 |
| M2 | UDP 中继、会话恢复、并发隔离、关闭 DHT 时的独立运行 | 通过全部用例，更新命令行帮助、使用手册和配置示例后发布完整功能 |

## 6. 验收矩阵

搭建本地可控的 SOCKS5 服务、DNS、HTTP/HTTPS/UDP Tracker 和 Peer。为代理与客户端设置可区分的网络来源。核心下载用例关闭 DHT、PEX、LPD 和 WebSeed，清空历史节点，仅让 Tracker 返回测试 Peer。通过客户端连接记录、代理日志、DNS 查询记录、Tracker 与 Peer 端记录交叉验证，不能仅依赖 aria2c 的成功日志。

| 编号 | 阶段 | 测试操作 | 通过标准 |
| --- | --- | --- | --- |
| A01 | M1 | 不配置专用代理，分别启用和关闭已有通用代理 | 与基线的 Tracker、普通下载和 Peer 路径一致 |
| A02 | M1 | 使用本地种子，HTTP Tracker 仅代理可达 | 成功获取 Peer，直连完成下载并校验通过，代理未连接 Peer |
| A03 | M1 | 磁力链接经 HTTP 重定向至另一域名的 HTTPS Tracker | 每一跳均经代理，元数据及文件由 Peer 直传，错误证书在开启校验时被拒绝 |
| A04 | M1 | 本地 DNS 无法解析 Tracker，分别开启和关闭远程解析 | 开启时成功且本地无目标查询，关闭时解析失败，不绕过代理 |
| A05 | M1 | 测试无认证、正确凭据、错误密码、非法地址及不完整凭据 | 合法配置成功，错误配置或认证明确失败，密码未出现在日志或 RPC 回显中 |
| A06 | M1 | 首个 Tracker 不可达，备用可达，随后停止代理并恢复 | 按策略切换和恢复，受保护目标的直连尝试为零，已连接 Peer 继续传输 |
| A07 | M1 | RPC 并发创建使用不同代理的任务，并从同一主机普通下载文件 | 路径和凭据无混用，普通下载遵循原有设置 |
| A08 | M1 | 记录启动、周期更新、完成和停止事件，模拟代理握手超时 | 已发送事件全部经指定路径，其他任务和 RPC 继续响应，退出不无限等待 |
| A09 | M2 | 关闭 DHT，仅使用 UDP Tracker 和远程 DNS | 经中继完成 connect 和 announce，获得 Peer 并直连完成下载，无 DHT 流量 |
| A10 | M2 | 开启 DHT，并发访问多个 UDP Tracker，断开代理控制连接后恢复 | DHT 仍直连，响应不串任务，旧会话失效，新会话可用 |
| A11 | M2 | 代理拒绝 UDP，分别使用默认值和显式关闭 UDP 代理 | 默认无 UDP 直连且其他 Tracker 可用，仅显式关闭时允许原有 UDP 路径 |
| A12 | M2 | 使用 IPv4、IPv6 和域名代理地址，重复启动、取消任务 | 在对应网络可用时连接成功，任务退出后无持续增长的套接字或待处理请求 |

## 7. 研发定位与评审项

- [TrackerWatcherCommand.cc](../src/TrackerWatcherCommand.cc) 负责选择 announce 路径，也会启动 Peer 连接。代理作用域须限定到具体 announce 请求。
- [HttpInitiateConnectionCommand.cc](../src/HttpInitiateConnectionCommand.cc) 和 [HttpRequestCommand.cc](../src/HttpRequestCommand.cc) 涉及连接复用和 TLS。首版可禁用代理 Tracker 连接池复用，避免与普通下载共用连接。
- [DHTSetup.cc](../src/DHTSetup.cc) 和 [DHTInteractionCommand.cc](../src/DHTInteractionCommand.cc) 当前将 UDP Tracker 与 DHT 收发关联。代理路径需独立管理中继，复用 [UDPTrackerClient.cc](../src/UDPTrackerClient.cc) 时需处理域名与响应 IP 的匹配。
- [BtSetup.cc](../src/BtSetup.cc) 和 [ActivePeerConnectionCommand.cc](../src/ActivePeerConnectionCommand.cc) 是验证节点发现与 Peer 连接隔离的入口。

**待评审的默认策略**：专用代理优先于通用代理和绕过规则，代理失败禁止自动直连，显式关闭 UDP 代理即允许 UDP 直连，运行中不热切换。验收用例按这些约定编写。
