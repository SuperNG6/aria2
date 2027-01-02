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
#include "MetadataInfo.h"
#include "Option.h"
#include "prefs.h"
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
    "selected_count,completion_reason FROM history_tasks";

std::unique_ptr<Dict> taskRow(const Statement& stmt)
{
  static const char* keys[] = {"id", "gid", "name", "protocol", "status",
    "endedAtMs", "dir", "totalBytes", "selectedBytes", "completedBytes",
    "infoHash", "errorCode", "fileCount", "selectedCount"};
  auto result = Dict::g();
  for (int i = 0; i < 14; ++i) {
    result->put(keys[i], stmt.text(i));
  }
  const auto reason = stmt.text(14);
  if (reason == "incompleteManualMove" || reason == "movedAfterPause") {
    result->put("completionReason", "movedAfterPause");
    // Earlier pause snapshots only stored the move reason. Compare the
    // selected, not whole-torrent, length for those rows.
    const bool incomplete =
        reason == "incompleteManualMove" || stmt.number(9) < stmt.number(8);
    result->put("incompleteManualMove", incomplete ? "true" : "false");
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

// The session stores the metadata parent GID, not the generated payload
// GID. Keep that stable origin internally without storing the source URI.
std::string sessionGid(const DownloadResult& dr)
{
  if (dr.metadataInfo && !dr.metadataInfo->dataOnly()) {
    return GroupId::toHex(dr.metadataInfo->getGID());
  }
  return dr.gid->toHex();
}

// Only suppress a completed, unchanged force-save snapshot replayed from an
// input list with a persisted GID and no newly downloaded payload. A fresh add,
// a changed selection and an actual re-download remain distinct events.
bool alreadyRecordedReplay(sqlite3* db, const DownloadResult& dr,
                           const std::string& origin, int64_t totalLength,
                           int64_t selectedBytes, size_t selectedCount)
{
  if (!dr.historySessionRestore || dr.result != error_code::FINISHED ||
      dr.sessionDownloadLength != 0 || !dr.option ||
      !dr.option->getAsBool(PREF_FORCE_SAVE)) {
    return false;
  }

  // The empty session_gid fallback also recognizes rows written by the
  // pre-release old core after a rollback to its original v1 schema.
  Statement prior(db, "SELECT id FROM history_tasks WHERE status='completed' "
                      "AND completion_reason='' "
                      "AND (session_gid=? OR (session_gid='' AND gid=?)) "
                      "AND name=? AND protocol=? AND dir=? AND info_hash=? "
                      "AND total_bytes=? AND selected_bytes=? "
                      "AND file_count=? AND selected_count=?");
  prior.text(1, origin);
  prior.text(2, origin);
  prior.text(3, name(dr));
  prior.text(4, protocol(dr));
  prior.text(5, dr.dir);
  prior.text(6, util::toHex(dr.infoHash));
  prior.number(7, totalLength);
  prior.number(8, selectedBytes);
  prior.number(9, dr.fileEntries.size());
  prior.number(10, selectedCount);
  while (prior.row()) {
    Statement files(db, "SELECT path,total_bytes,selected FROM history_files "
                        "WHERE history_id=? ORDER BY file_index");
    files.number(1, prior.number(0));
    bool same = true;
    for (const auto& file : dr.fileEntries) {
      if (!files.row() ||
          files.text(0) != pathRelativeToDir(file->getPath(), dr.dir) ||
          files.number(1) != file->getLength() ||
          files.number(2) != (file->isRequested() ? 1 : 0)) {
        same = false;
        break;
      }
    }
    if (same && !files.row()) {
      return true;
    }
  }
  return false;
}

std::string literalLikePattern(const std::string& query)
{
  std::string pattern = "%";
  for (char c : query) {
    if (c == '%' || c == '_' || c == '\\') {
      pattern += '\\';
    }
    pattern += c;
  }
  pattern += '%';
  return pattern;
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
          "file_count INTEGER NOT NULL,selected_count INTEGER NOT NULL,"
          "session_gid TEXT NOT NULL DEFAULT '',"
          "completion_reason TEXT NOT NULL DEFAULT '');"
          "CREATE TABLE history_files ("
          "history_id INTEGER NOT NULL REFERENCES history_tasks(id) ON DELETE CASCADE,"
          "file_index INTEGER NOT NULL,path TEXT NOT NULL,total_bytes INTEGER NOT NULL,"
          "completed_bytes INTEGER NOT NULL,selected INTEGER NOT NULL,"
          "PRIMARY KEY(history_id,file_index));"
          "CREATE INDEX history_ended_idx ON history_tasks(ended_at_ms DESC,id DESC);"
          "CREATE INDEX history_session_gid_idx ON history_tasks(session_gid,status);"
          "PRAGMA user_version=1");
      txn.commit();
    }
    else if (version != 1) {
      throw DL_ABORT_EX("Unsupported download history schema");
    }
    else {
      // Add a compatible defaulted extension to the v1 contract.
      // Older readers/writers name their columns explicitly, so the schema
      // version and existing tasks remain usable on rollback.
      bool hasSessionGid = false;
      bool hasCompletionReason = false;
      {
        Statement columns(db_, "PRAGMA table_info(history_tasks)");
        while (columns.row()) {
          const auto column = columns.text(1);
          hasSessionGid |= column == "session_gid";
          hasCompletionReason |= column == "completion_reason";
        }
      }
      if (!hasSessionGid) {
        Transaction txn(db_);
        exec(db_, "ALTER TABLE history_tasks ADD COLUMN "
                  "session_gid TEXT NOT NULL DEFAULT ''");
        // Original rows know only the payload GID (equal to the origin for
        // direct downloads). A prior uncached magnet has no recoverable
        // origin in the old schema; do not guess from its info hash/path.
        exec(db_, "UPDATE history_tasks SET session_gid=gid");
        exec(db_, "CREATE INDEX history_session_gid_idx "
                  "ON history_tasks(session_gid,status)");
        txn.commit();
      }
      if (!hasCompletionReason) {
        exec(db_, "ALTER TABLE history_tasks ADD COLUMN "
                  "completion_reason TEXT NOT NULL DEFAULT ''");
      }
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

bool DownloadHistory::record(const DownloadResult& dr, bool movedAfterPause)
{
  // Archive under completed without erasing the actual download result.
  const auto code = movedAfterPause ? error_code::FINISHED : dr.result;
  // Internal metadata parents, normal restart/close and pauses are not history.
  if (!db_ || !dr.followedBy.empty() || code == error_code::IN_PROGRESS ||
      (dr.inMemoryDownload && code == error_code::FINISHED)) {
    return false;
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
    const auto origin = sessionGid(dr);
    if (!movedAfterPause &&
        alreadyRecordedReplay(db_, dr, origin, totalLength, selectedBytes,
                              selectedCount)) {
      return false;
    }
    Statement task(db_, "INSERT INTO history_tasks "
        "(gid,name,protocol,status,ended_at_ms,dir,total_bytes,selected_bytes,"
        "completed_bytes,info_hash,error_code,file_count,selected_count,"
        "session_gid,completion_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)");
    task.text(1, dr.gid->toHex());
    task.text(2, name(dr));
    task.text(3, protocol(dr));
    task.text(4, code == error_code::FINISHED  ? "completed"
                 : code == error_code::REMOVED ? "removed"
                                               : "failed");
    task.number(5, timestamp);
    task.text(6, dr.dir);
    task.number(7, totalLength);
    task.number(8, selectedBytes);
    task.number(9, dr.completedLength);
    task.text(10, util::toHex(dr.infoHash));
    task.number(11, code);
    task.number(12, dr.fileEntries.size());
    task.number(13, selectedCount);
    task.text(14, origin);
    const char* reason = "";
    if (movedAfterPause) {
      reason = dr.result == error_code::FINISHED ? "movedAfterPause"
                                                 : "incompleteManualMove";
    }
    task.text(15, reason);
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
    return true;
  }
  catch (const RecoverableException&) {
    warn();
    return false;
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
  // SQLite's default LIKE is ASCII-insensitive, just like lower()+instr.
  // Escaping all wildcard characters preserves literal substring searches.
  // Keep the old expression for unusual embedded NUL queries or SQLite
  // builds whose compile-time LIKE policy changes the default.
  const bool useLike = query.find('\0') == std::string::npos &&
                       !sqlite3_compileoption_used("CASE_SENSITIVE_LIKE");
  if (!query.empty()) {
    if (useLike) {
      sql += " AND (name LIKE ? ESCAPE '\\' OR EXISTS "
             "(SELECT 1 FROM history_files WHERE history_id=history_tasks.id "
             "AND path LIKE ? ESCAPE '\\'))";
    }
    else {
      sql += " AND (instr(lower(name),lower(?)) > 0 OR EXISTS "
             "(SELECT 1 FROM history_files WHERE history_id=history_tasks.id "
             "AND instr(lower(path),lower(?)) > 0))";
    }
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
    const auto search = useLike ? literalLikePattern(query) : query;
    stmt.text(position++, search);
    stmt.text(position++, search);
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
