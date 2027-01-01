# 下载历史（V1）

本功能仅记录历史快照，与现有内存中的停止任务、会话、文件选择、控制文件和实际下载内容独立。仅在 SQLite3 编译启用时可用。

- `--download-history-db=PATH`：指定 SQLite 文件（空或缺省禁用）；Docker 配套版默认 `/config/download-history.db`。
- `--download-history-max-results=10000`：保留最新任务数量；范围 0–2147483647；0 不自动淘汰，超范围配置启动时拒绝。
- `aria2.getVersion` 的 `enabledFeatures` 包含 `Download History` 表示实例已配置历史库（若库无法打开/查询，则相应历史 RPC 明确返回错误）。

记录最终完成、失败、用户明确移除等待/暂停/活动任务的快照。正常暂停、内部重启与关机保存未完成任务不记录（包括保留先前镜像错误码的可恢复任务）；启用 force-save 的做种任务在正常关机恢复时不重复记账。成功的 BT 元数据父任务不记录。BT 数据完成后仍做种的任务留在活动列表，做种结束才记入历史；这是 V1 的明确边界，避免对 seeding/session 机制引入复杂去重状态。任务总大小按全部文件原始偏移计算，已选大小与逻辑完成量分开。未命名的失败/移除 URL 任务仅提取安全的文件末段显示，不保存完整 URL、用户名、密码、查询参数或伪造实际磁盘路径。最终选择不等于自动过滤原因，历史只报告真实 selected，不反推用户手动操作或阈值影响。未选中的共享分片可能产生逻辑完成量，不代表完整文件；记录的是下载时目录/路径，不保证移动后位置或文件存在。错误仅记录标准错误码，不保存可能包含鉴权 URL 的错误文本。

## RPC（沿用现有 secret 鉴权）

- `aria2.getDownloadHistory({limit?:50,cursor?:string,query?:string,status?:string,protocol?:string,fromMs?:string,toMs?:string})` → `{items,nextCursor}`。最多 200 条，query 最多 1024 UTF-8 字节；游标只在原查询条件中继续使用；末页 JSON-RPC nextCursor 为 null，XML-RPC 为 ""。from 含、to 不含。按终止 UTC 时间和历史 ID 倒序；不读取全部文件。
- `aria2.getDownloadHistoryDetail(historyId,{fileOffset?:0,fileLimit?:200})` → 任务摘要 + files + totalFileCount；文件上限 1000。
- `aria2.removeDownloadHistory([historyId,...])` → `{removedCount}`，最多 200 个 ID。
- `aria2.purgeDownloadHistory()` → `{removedCount}`。清空数据库历史行，不操作任何真实文件、活动任务或临时结果。

ID、大小、时间以十进制字符串返回，避免 JS 精度损失。默认保留数量的淘汰、删除和清空均级联文件行，不自动缩库。数据库打开/写入失败只影响历史，不改变原下载结果。新建 schema 只允许空库，不接管版本为0但含其他应用对象的数据库。若配置路径无效或库启动时被排他锁占用，先解除故障并重启核心恢复历史记录；期间没有历史记录保证。SQLite 使用短 busy timeout、完整事务与默认 rollback journal，无每分片写入、无后台轮询、无新服务。终态同步事务仍可能受实际磁盘 I/O 延迟影响，不承诺在故障挂载上的 I/O 时限。

## 回归

```sh
ARIA2C=/path/to/aria2c python3 -B test/download_history_test.py
```

测试使用真实本地下载、临时数据库、真实 RPC，覆盖重启持久化、任务/文件分页、查询、无历史能力、最大保留数量、BT 文件真实选择、删除历史不删除数据及库不可用时普通下载、末位文件位图、正常关机的镜像失败/force-save 续种、非空外部数据库保护、保留数溢出、XML-RPC 末页和 Unicode 搜索。
