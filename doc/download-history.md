# 下载历史（V1）

本功能仅记录历史快照，与现有内存中的停止任务、会话、文件选择、控制文件和实际下载内容独立。仅在 SQLite3 编译启用时可用。

- `--download-history-db=PATH`：指定 SQLite 文件（空或缺省禁用）；Docker 配套版默认 `/config/download-history.db`。
- `--download-history-max-results=10000`：保留最新任务数量；范围 0–2147483647；0 不自动淘汰，超范围配置启动时拒绝。
- `aria2.getVersion` 的 `enabledFeatures` 包含 `Download History` 表示实例已配置历史库（若库无法打开/查询，则相应历史 RPC 明确返回错误）。

记录最终完成、失败、用户明确移除等待/暂停/活动任务的快照。正常暂停、内部重启与关机保存未完成任务不记录（包括保留先前镜像错误码的可恢复任务）；启用 force-save 的做种任务在正常关机恢复时不重复记账。成功的 BT 元数据父任务不记录。BT 数据完成后仍做种的任务留在活动列表，做种结束才记入历史；这是 V1 的明确边界。对 force-save 保存的已完成任务，若从含原 GID 的输入列表恢复、无需重新传输 payload，且历史仍保留该会话 GID 的相同完成文件快照，则不会重复入库；元数据派生任务使用已有的元数据父 GID 作为会话标识。新的 RPC/CLI 添加（包括相同 InfoHash/路径，以及显式重新使用 GID）、恢复后真实重新下载、文件选择变化仍可形成新的完成记录。本修复不改变 aria2 session 文件格式、生成 GID、下载结果或控制文件。删除或淘汰历史行后不另存无限增长的去重墓碑，如保存任务之后重新完成可以再次出现。输入列表人工复用 GID 表示恢复身份；本地 Metalink 原机制不稳定保存父 GID、旧实验库未记录未缓存 magnet 的元数据父 GID，无法事后无歧义恢复这两类标识。任务总大小按全部文件原始偏移计算，已选大小与逻辑完成量分开。未命名的失败/移除 URL 任务仅提取安全的文件末段显示，不保存完整 URL、用户名、密码、查询参数或伪造实际磁盘路径。最终选择不等于自动过滤原因，历史只报告真实 selected，不反推用户手动操作或阈值影响。未选中的共享分片可能产生逻辑完成量，不代表完整文件；记录的是下载时目录/路径，不保证移动后位置或文件存在。错误仅记录标准错误码，不保存可能包含鉴权 URL 的错误文本。

## RPC（沿用现有 secret 鉴权）

- `aria2.archivePausedDownload(gid,pauseId)` → GID。供已成功移动文件的暂停脚本调用。启用历史后，活动任务真正进入暂停、发出暂停事件时生成一次性 `pauseId`，可从 `aria2.tellStatus(gid,["status","pauseId"])` 读取。Linux 暂停脚本通过环境变量 `ARIA2_PAUSE_ID` 接收派发时的标识，须核对首次 RPC 及移动前的标识。恢复、重新暂停、重启、复用 GID 或更改 `out`、`dir`、`index-out` 后，旧标识失效。初始「稍后下载」和普通暂停不会自动写历史。
- 核心依赖调用方确认移动成功，不检查磁盘落点。仅当暂停状态及标识匹配、历史事务提交成功时才将任务移出队列，不触发完成或删除钩子，不生成内存停止记录。历史列表及详情返回 `status="completed"` 和 `completionReason="movedAfterPause"`，保留原目录、实际完成量及文件选择。对于这类记录，列表与详情还返回字符串 `incompleteManualMove`。值为 `"true"` 表示移动时下载未完成，`"false"` 表示已选内容已下载完成（例如暂停做种）。新记录在归档前保留核心的完成判断，选取部分 BT 文件时不按种子总大小判断。早期已标明暂停移动的记录，若下载量低于已选字节数则也标为未完成。普通完成记录没有这两个字段。历史表通过带空默认值的 `completion_reason` 列兼容扩展，保留原版本号及历史数据。
- `aria2.getDownloadHistory({limit?:50,cursor?:string,sessionId?:string,query?:string,status?:string,protocol?:string,fromMs?:string,toMs?:string})` → `{items,nextCursor,sessionId}`。最多 200 条，query 最多 1024 UTF-8 字节；query 保留字面子串语义（%、_ 和反斜线不作为通配符，ASCII 忽略大小写）。首次查询可不传 sessionId；分页游标必须携带原查询响应的 sessionId，且只在原查询条件中继续使用。末页 JSON-RPC nextCursor 为 null，XML-RPC 为 ""。from 含、to 不含。按终止 UTC 时间和历史 ID 倒序；不读取全部文件。
- `aria2.getDownloadHistoryDetailV2(historyId,{sessionId:string,fileOffset?:0,fileLimit?:200})` → 任务摘要 + files + totalFileCount；文件上限 1000。
- `aria2.removeDownloadHistoryV2([historyId,...],sessionId)` → `{removedCount}`，最多 200 个 ID。
- `aria2.purgeDownloadHistoryV2(sessionId)` → `{removedCount}`。清空数据库历史行，不操作任何真实文件、活动任务或临时结果。

sessionId 与当前实例的 `aria2.getSessionInfo` 一致。必须使用展示给用户的历史列表所属 sessionId，而非临时获取新实例的 ID 再执行旧操作。核心在线程内先校验 token 再执行历史查询/删除事务；缺失或不匹配会返回错误，客户端提示重新加载列表，不自动重放旧操作。原实验版未保护的三个 RPC 名称不再注册；新客户端只调用 V2 名称，因此回滚到旧实验核心也不会静默执行无保护删除。

ID、大小、时间以十进制字符串返回，避免 JS 精度损失。默认保留数量的淘汰、删除和清空均级联文件行，不自动缩库。数据库打开/写入失败只影响历史，不改变原下载结果。新建 schema 只允许空库，不接管版本为0但含其他应用对象的数据库。若配置路径无效或库启动时被排他锁占用，先解除故障并重启核心恢复历史记录；期间没有历史记录保证。内部会话 GID 字段与索引采用向后兼容的 v1 增量迁移：已有直接任务继承原 GID，可回滚到按原字段显式读写的旧核心，不删除已有历史、不修改 user_version；旧实验核心写入的未知会话字段为空，按直接任务 GID 尝试识别而不以文件名/InfoHash 猜测。SQLite 使用短 busy timeout、完整事务与默认 rollback journal，无每分片写入、无后台轮询、无新服务。终态同步事务仍可能受实际磁盘 I/O 延迟影响，不承诺在故障挂载上的 I/O 时限。

## 配套暂停脚本

Linux 版由 Docker helper 设置内部环境变量 `ARIA2_PAUSE_LOCK_PREFIX`。worker 在最后一次检查状态前独占 `<前缀><GID>.lock`，在移动、清理和归档结束后释放。核心不等待文件复制，锁被占用时 `aria2.unpause` 和 `aria2.changeOption` 返回错误，`aria2.unpauseAll` 跳过该项。未设置前缀的独立核心沿用原有恢复行为。

历史库提交与会话文件保存相互独立。正常关闭会保存会话。归档成功后若在会话更新前强制终止，重启可能从上次会话恢复已经归档的暂停项，不会撤销文件移动或回滚历史。

## 回归

```sh
ARIA2C=/path/to/aria2c python3 -B test/download_history_test.py
```

测试使用真实本地下载、临时数据库、真实 RPC，覆盖重启持久化、任务/文件分页、查询、无历史能力、最大保留数量、BT 文件真实选择、删除历史不删除数据及库不可用时普通下载、末位文件位图、正常关机的镜像失败/force-save 续种、非空外部数据库保护、保留数溢出、XML-RPC 末页和 Unicode 搜索，以及同 RPC 地址换库时旧 session 的分页/详情/单删/批删/清空保护、旧未保护 RPC 拒绝、已完成 force-save 离线重复恢复与真正重新下载区分、磁力元数据父子 GID、v1 增量迁移和搜索通配符字面匹配。
