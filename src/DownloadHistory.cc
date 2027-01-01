/* Download history: GPL-2.0-or-later, same as aria2. */
#include "DownloadHistory.h"
#include <sqlite3.h>
#include <limits>

#include "BitfieldMan.h"
#include "DownloadResult.h"
#include "FileEntry.h"
#include "File.h"
#include "GroupId.h"
#include "ValueBase.h"
#include "DlAbortEx.h"
#include "LogFactory.h"
#include "util.h"
#include "uri.h"
#ifdef ENABLE_BITTORRENT
#  include "TorrentAttribute.h"
#endif

namespace aria2 {
namespace {

void check(sqlite3*, int rc)
{
  if (rc != SQLITE_OK && rc != SQLITE_ROW && rc != SQLITE_DONE) {
    // Do not include query contents or download paths in the error.
    throw DL_ABORT_EX(std::string("Download history SQLite error: ") +
                      sqlite3_errstr(rc));
  }
}

void exec(sqlite3* db, const char* sql)
{
  check(db, sqlite3_exec(db, sql, nullptr, nullptr, nullptr));
}

class Statement {
public:
  Statement(sqlite3* db, const std::string& sql) : db_(db)
  {
    check(db_, sqlite3_prepare_v2(db_, sql.c_str(), -1, &stmt_, nullptr));
  }
  ~Statement() { sqlite3_finalize(stmt_); }
  Statement(const Statement&) = delete;
  Statement& operator=(const Statement&) = delete;
  void text(int col, const std::string& val)
  {
    check(db_, sqlite3_bind_text(stmt_, col, val.data(),
                                 static_cast<int>(val.size()), SQLITE_TRANSIENT));
  }
  void number(int col, int64_t val)
  {
    check(db_, sqlite3_bind_int64(stmt_, col, val));
  }
  bool row()
  {
    int rc = sqlite3_step(stmt_);
    check(db_, rc);
    return rc == SQLITE_ROW;
  }
  int64_t number(int col) const { return sqlite3_column_int64(stmt_, col); }
  std::string text(int col) const
  {
    const auto* val = sqlite3_column_text(stmt_, col);
    return val ? std::string(reinterpret_cast<const char*>(val),
                              sqlite3_column_bytes(stmt_, col)) : std::string();
  }
  void reset()
  {
    check(db_, sqlite3_reset(stmt_));
    check(db_, sqlite3_clear_bindings(stmt_));
  }
private:
  sqlite3* db_;
  sqlite3_stmt* stmt_ = nullptr;
};

class Transaction {
public:
  explicit Transaction(sqlite3* db) : db_(db) { exec(db_, "BEGIN IMMEDIATE"); }
  ~Transaction()
  {
    if (!committed_) {
      sqlite3_exec(db_, "ROLLBACK", nullptr, nullptr, nullptr);
    }
  }
  Transaction(const Transaction&) = delete;
  Transaction& operator=(const Transaction&) = delete;
  void commit() { exec(db_, "COMMIT"); committed_ = true; }
private:
  sqlite3* db_;
  bool committed_ = false;
};

int64_t parseNumber(const std::string& input, int64_t min, int64_t max)
{
  int64_t out = 0;
  if (input.empty()) {
    throw DL_ABORT_EX("Invalid download history number");
  }
  for (char c : input) {
    if (c < '0' || c > '9' ||
        out > (std::numeric_limits<int64_t>::max() - (c - '0')) / 10) {
      throw DL_ABORT_EX("Invalid download history number");
    }
    out = out * 10 + c - '0';
  }
  if (out < min || out > max) {
    throw DL_ABORT_EX("Download history number out of range");
  }
  return out;
}

std::string stringOption(const Dict* options, const char* key)
{
  if (!options || !options->containsKey(key)) {
    return "";
  }
  auto value = downcast<String>(options->get(key));
  if (!value) {
    throw DL_ABORT_EX(std::string("Invalid download history option: ") + key);
  }
  return value->s();
}

int64_t numberOption(const Dict* options, const char* key,
                     int64_t def, int64_t min, int64_t max)
{
  if (!options || !options->containsKey(key)) {
    return def;
  }
  auto value = options->get(key);
  if (auto i = downcast<Integer>(value)) {
    if (i->i() >= min && i->i() <= max) {
      return i->i();
    }
  }
  else if (auto s = downcast<String>(value)) {
    return parseNumber(s->s(), min, max);
  }
  throw DL_ABORT_EX(std::string("Invalid download history option: ") + key);
}

const int64_t MAX_NUMBER = std::numeric_limits<int64_t>::max();
const char SELECT_TASK[] =
    "SELECT id,gid,name,protocol,status,ended_at_ms,dir,total_bytes,"
    "selected_bytes,completed_bytes,info_hash,error_code,file_count,"
    "selected_count FROM history_tasks";

std::unique_ptr<Dict> taskRow(const Statement& stmt)
{
  static const char* keys[] = {"id", "gid", "name", "protocol", "status",
    "endedAtMs", "dir", "totalBytes", "selectedBytes", "completedBytes",
    "infoHash", "errorCode", "fileCount", "selectedCount"};
  auto result = Dict::g();
  for (int i = 0; i < 14; ++i) {
    result->put(keys[i], stmt.text(i));
  }
  return result;
}

std::string pathRelativeToDir(const std::string& path, const std::string& dir)
{
  if (!dir.empty() && path.compare(0, dir.size(), dir) == 0 &&
      path.size() > dir.size()) {
    if (dir.back() == '/' || dir.back() == '\\') {
      return path.substr(dir.size());
    }
    if (path[dir.size()] == '/' || path[dir.size()] == '\\') {
      return path.substr(dir.size() + 1);
    }
  }
  return path;
}

std::string protocol(const DownloadResult& dr)
{
  if (!dr.infoHash.empty()) {
    return "bt";
  }
  // Only store the scheme, never the actual URI or its credentials.
  for (const auto& file : dr.fileEntries) {
    for (const auto* uris : {&file->getSpentUris(), &file->getRemainingUris()}) {
      for (const auto& uri : *uris) {
        auto scheme = uri.substr(0, uri.find(':'));
        if (scheme == "http" || scheme == "https" || scheme == "ftp" ||
            scheme == "sftp") {
          return scheme;
        }
        if (scheme == "magnet") {
          return "bt";
        }
      }
    }
  }
  return "other";
}

std::string name(const DownloadResult& dr)
{
#ifdef ENABLE_BITTORRENT
  if (dr.attrs.size() > CTX_ATTR_BT && dr.attrs[CTX_ATTR_BT]) {
    const auto* bt = static_cast<const TorrentAttribute*>(dr.attrs[CTX_ATTR_BT].get());
    if (!bt->name.empty()) {
      return bt->name;
    }
  }
#endif
  if (!dr.fileEntries.empty()) {
    auto name = dr.fileEntries.front()->getBasename();
    if (!name.empty()) {
      return name;
    }
    // A removed or failed task may not have received its output filename yet.
    // Reuse only the URI filename, never its authentication or query string.
    const auto& file = dr.fileEntries.front();
    for (const auto* uris : {&file->getSpentUris(), &file->getRemainingUris()}) {
      for (const auto& value : *uris) {
        uri::UriStruct parsed;
        if (uri::parse(parsed, value) && !parsed.file.empty() &&
            (parsed.protocol == "http" || parsed.protocol == "https" ||
             parsed.protocol == "ftp" || parsed.protocol == "sftp")) {
          return util::createSafePath(
              util::percentDecode(parsed.file.begin(), parsed.file.end()));
        }
      }
    }
  }
  return dr.gid->toHex();
}

std::unique_ptr<ValueBase> removedResponse(int64_t removed)
{
  auto result = Dict::g();
  result->put("removedCount", util::itos(removed));
  return std::move(result);
}

} // namespace

DownloadHistory::DownloadHistory(const std::string& path, int maxResults)
    : maxResults_(maxResults)
{
  try {
    check(db_, sqlite3_open(path.c_str(), &db_));
    sqlite3_busy_timeout(db_, 25);
    exec(db_, "PRAGMA foreign_keys=ON");
    int64_t version;
    {
      Statement stmt(db_, "PRAGMA user_version");
      stmt.row();
      version = stmt.number(0);
    }
    if (version == 0) {
      Transaction txn(db_);
      // Version zero is also the default for unrelated SQLite databases.
      // Initialize only an empty schema, never adopt another application's DB.
      {
        Statement existing(db_, "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1");
        if (existing.row()) {
          throw DL_ABORT_EX("Download history database has an existing schema");
        }
      }
      exec(db_,
          "CREATE TABLE history_tasks ("
          "id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,"
          "name TEXT NOT NULL,protocol TEXT NOT NULL,status TEXT NOT NULL,"
          "ended_at_ms INTEGER NOT NULL,dir TEXT NOT NULL,total_bytes INTEGER NOT NULL,"
          "selected_bytes INTEGER NOT NULL,completed_bytes INTEGER NOT NULL,"
          "info_hash TEXT NOT NULL,error_code INTEGER NOT NULL,"
          "file_count INTEGER NOT NULL,selected_count INTEGER NOT NULL);"
          "CREATE TABLE history_files ("
          "history_id INTEGER NOT NULL REFERENCES history_tasks(id) ON DELETE CASCADE,"
          "file_index INTEGER NOT NULL,path TEXT NOT NULL,total_bytes INTEGER NOT NULL,"
          "completed_bytes INTEGER NOT NULL,selected INTEGER NOT NULL,"
          "PRIMARY KEY(history_id,file_index));"
          "CREATE INDEX history_ended_idx ON history_tasks(ended_at_ms DESC,id DESC);"
          "PRAGMA user_version=1");
      txn.commit();
    }
    else if (version != 1) {
      throw DL_ABORT_EX("Unsupported download history schema");
    }
    {
      Statement count(db_, "SELECT count(*) FROM history_tasks");
      count.row();
      count_ = count.number(0);
    }
    if (maxResults_ && count_ > maxResults_) {
      Transaction txn(db_);
      prune();
      txn.commit();
      count_ = maxResults_;
    }
  }
  catch (const RecoverableException& e) {
    A2_LOG_WARN_EX("Download history unavailable; downloads remain enabled", e);
    if (db_) {
      sqlite3_close(db_);
      db_ = nullptr;
    }
  }
}

DownloadHistory::~DownloadHistory()
{
  if (db_) {
    sqlite3_close(db_);
  }
}

void DownloadHistory::requireOpen() const
{
  if (!db_) {
    throw DL_ABORT_EX("Download history is unavailable");
  }
}

void DownloadHistory::warn()
{
  const auto now = std::chrono::steady_clock::now();
  if (lastWarning_ == std::chrono::steady_clock::time_point{} ||
      now - lastWarning_ > std::chrono::minutes(1)) {
    A2_LOG_WARN("Download history transaction failed; download result unchanged");
    lastWarning_ = now;
  }
}

void DownloadHistory::prune()
{
  // Only run when the limit is exceeded; oldest entries, not payloads.
  Statement stmt(db_, "DELETE FROM history_tasks WHERE id IN "
                      "(SELECT id FROM history_tasks ORDER BY ended_at_ms,id LIMIT ?)");
  stmt.number(1, count_ - maxResults_);
  stmt.row();
}

void DownloadHistory::record(const DownloadResult& dr)
{
  // Internal metadata parents, normal restart/close and pauses are not history.
  if (!db_ || !dr.followedBy.empty() || dr.result == error_code::IN_PROGRESS ||
      (dr.inMemoryDownload && dr.result == error_code::FINISHED)) {
    return;
  }
  try {
    const auto timestamp = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    // DownloadResult::totalLength is filtered in selective download mode.
    // File offsets and the piece bitfield still span the entire torrent.
    // Match DownloadContext::getTotalLength without changing the live RPC.
    const auto totalLength = dr.fileEntries.empty()
                                 ? dr.totalLength
                                 : dr.fileEntries.back()->getLastOffset();
    int64_t selectedBytes = 0;
    size_t selectedCount = 0;
    for (const auto& file : dr.fileEntries) {
      if (file->isRequested()) {
        ++selectedCount;
        selectedBytes += file->getLength();
      }
    }
    Transaction txn(db_);
    Statement task(db_, "INSERT INTO history_tasks "
        "(gid,name,protocol,status,ended_at_ms,dir,total_bytes,selected_bytes,"
        "completed_bytes,info_hash,error_code,file_count,selected_count)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)");
    task.text(1, dr.gid->toHex());
    task.text(2, name(dr));
    task.text(3, protocol(dr));
    task.text(4, dr.result == error_code::FINISHED ? "completed" :
                 dr.result == error_code::REMOVED ? "removed" : "failed");
    task.number(5, timestamp);
    task.text(6, dr.dir);
    task.number(7, totalLength);
    task.number(8, selectedBytes);
    task.number(9, dr.completedLength);
    task.text(10, util::toHex(dr.infoHash));
    task.number(11, dr.result);
    task.number(12, dr.fileEntries.size());
    task.number(13, selectedCount);
    task.row();
    const auto id = sqlite3_last_insert_rowid(db_);
    Statement child(db_, "INSERT INTO history_files VALUES (?,?,?,?,?,?)");
    // Compute using the same piece-based length as aria2.getFiles; do not
    // construct RPC URI objects. No per-piece or periodic DB writes.
    std::unique_ptr<BitfieldMan> bf;
    if (dr.pieceLength > 0 && totalLength > 0 && !dr.bitfield.empty()) {
      bf = make_unique<BitfieldMan>(dr.pieceLength, totalLength);
      bf->setBitfield(reinterpret_cast<const unsigned char*>(dr.bitfield.data()),
                      dr.bitfield.size());
    }
    int64_t index = 0;
    for (const auto& file : dr.fileEntries) {
      child.number(1, id);
      child.number(2, ++index);
      child.text(3, pathRelativeToDir(file->getPath(), dr.dir));
      child.number(4, file->getLength());
      child.number(5, bf ? bf->getOffsetCompletedLength(file->getOffset(),
                                                         file->getLength()) : 0);
      child.number(6, file->isRequested() ? 1 : 0);
      child.row();
      child.reset();
    }
    ++count_;
    try {
      if (maxResults_ && count_ > maxResults_) {
        prune();
      }
      txn.commit();
    }
    catch (...) {
      --count_;
      throw;
    }
    if (maxResults_ && count_ > maxResults_) {
      count_ = maxResults_;
    }
  }
  catch (const RecoverableException&) {
    warn();
  }
}

std::unique_ptr<ValueBase> DownloadHistory::list(const Dict* options, bool jsonRpc)
{
  requireOpen();
  const auto limit = numberOption(options, "limit", 50, 1, 200);
  const auto cursor = stringOption(options, "cursor");
  const auto status = stringOption(options, "status");
  const auto proto = stringOption(options, "protocol");
  const auto query = stringOption(options, "query");
  // The UI allows 256 UTF-16 code units (up to 768 UTF-8 bytes).
  if (query.size() > 1024) {
    throw DL_ABORT_EX("Download history search is too long");
  }
  std::string sql = std::string(SELECT_TASK) + " WHERE 1=1";
  const auto from = numberOption(options, "fromMs", 0, 0, MAX_NUMBER);
  const auto to = numberOption(options, "toMs", MAX_NUMBER, 0, MAX_NUMBER);
  if (from > to) {
    throw DL_ABORT_EX("Invalid download history date range");
  }
  sql += " AND ended_at_ms >= ? AND ended_at_ms < ?";
  if (!cursor.empty()) {
    sql += " AND (ended_at_ms,id) < (?,?)";
  }
  if (!status.empty()) {
    sql += " AND status = ?";
  }
  if (!proto.empty()) {
    sql += " AND protocol = ?";
  }
  if (!query.empty()) {
    sql += " AND (instr(lower(name),lower(?)) > 0 OR EXISTS "
           "(SELECT 1 FROM history_files WHERE history_id=history_tasks.id "
           "AND instr(lower(path),lower(?)) > 0))";
  }
  sql += " ORDER BY ended_at_ms DESC,id DESC LIMIT ?";
  Statement stmt(db_, sql);
  int position = 1;
  stmt.number(position++, from);
  stmt.number(position++, to);
  if (!cursor.empty()) {
    const auto split = cursor.find(':');
    if (split == std::string::npos) {
      throw DL_ABORT_EX("Invalid download history cursor");
    }
    stmt.number(position++, parseNumber(cursor.substr(0, split), 0, MAX_NUMBER));
    stmt.number(position++, parseNumber(cursor.substr(split + 1), 1, MAX_NUMBER));
  }
  if (!status.empty()) {
    stmt.text(position++, status);
  }
  if (!proto.empty()) {
    stmt.text(position++, proto);
  }
  if (!query.empty()) {
    stmt.text(position++, query);
    stmt.text(position++, query);
  }
  stmt.number(position, limit + 1);
  auto rows = List::g();
  std::string next;
  while (stmt.row()) {
    if (rows->size() == static_cast<size_t>(limit)) {
      auto* last = downcast<Dict>(rows->get(rows->size() - 1));
      next = downcast<String>(last->get("endedAtMs"))->s() + ":" +
             downcast<String>(last->get("id"))->s();
      break;
    }
    rows->append(taskRow(stmt));
  }
  auto result = Dict::g();
  result->put("items", std::move(rows));
  // XML-RPC has no standard null value.  Keep JSON's null sentinel
  // and return an empty string on the XML transport.
  if (next.empty() && jsonRpc) {
    result->put("nextCursor", Null::g());
  }
  else {
    result->put("nextCursor", next);
  }
  return std::move(result);
}

std::unique_ptr<ValueBase> DownloadHistory::detail(const std::string& id,
                                                   const Dict* options)
{
  requireOpen();
  const auto rowid = parseNumber(id, 1, MAX_NUMBER);
  const auto offset = numberOption(options, "fileOffset", 0, 0, MAX_NUMBER);
  const auto limit = numberOption(options, "fileLimit", 200, 1, 1000);
  Statement task(db_, std::string(SELECT_TASK) + " WHERE id=?");
  task.number(1, rowid);
  if (!task.row()) {
    throw DL_ABORT_EX("Download history record not found");
  }
  auto result = taskRow(task);
  auto files = List::g();
  Statement stmt(db_, "SELECT file_index,path,total_bytes,completed_bytes,selected "
                      "FROM history_files WHERE history_id=? AND file_index>? "
                      "ORDER BY file_index LIMIT ?");
  stmt.number(1, rowid);
  stmt.number(2, offset);
  stmt.number(3, limit);
  while (stmt.row()) {
    auto file = Dict::g();
    file->put("index", stmt.text(0));
    file->put("path", stmt.text(1));
    file->put("totalBytes", stmt.text(2));
    file->put("completedBytes", stmt.text(3));
    file->put("selected", stmt.number(4) ? "true" : "false");
    files->append(std::move(file));
  }
  result->put("files", std::move(files));
  result->put("totalFileCount", task.text(12));
  return std::move(result);
}

std::unique_ptr<ValueBase> DownloadHistory::remove(const List& ids)
{
  requireOpen();
  if (ids.size() > 200) {
    throw DL_ABORT_EX("Too many download history record IDs");
  }
  Transaction txn(db_);
  Statement stmt(db_, "DELETE FROM history_tasks WHERE id=?");
  int64_t removed = 0;
  for (const auto& val : ids) {
    const auto* id = downcast<String>(val);
    if (!id) {
      throw DL_ABORT_EX("Invalid download history record ID");
    }
    stmt.number(1, parseNumber(id->s(), 1, MAX_NUMBER));
    stmt.row();
    removed += sqlite3_changes(db_);
    stmt.reset();
  }
  txn.commit();
  count_ -= removed;
  return removedResponse(removed);
}

std::unique_ptr<ValueBase> DownloadHistory::purge()
{
  requireOpen();
  Transaction txn(db_);
  exec(db_, "DELETE FROM history_tasks");
  auto removed = sqlite3_changes(db_);
  txn.commit();
  count_ = 0;
  return removedResponse(removed);
}

} // namespace aria2
