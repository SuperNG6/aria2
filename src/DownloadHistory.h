/* Download history: GPL-2.0-or-later, same as aria2. */
#ifndef D_DOWNLOAD_HISTORY_H
#define D_DOWNLOAD_HISTORY_H

#include "common.h"
#include <chrono>
#include <memory>
#include <string>

struct sqlite3;

namespace aria2 {
struct DownloadResult;
class Dict;
class List;
class ValueBase;

// Independent of the bounded live DownloadResult list. All calls run on
// the download engine thread. The DB never stores URI or raw Option data.
class DownloadHistory {
public:
  DownloadHistory(const std::string& path, int maxResults);
  ~DownloadHistory();
  DownloadHistory(const DownloadHistory&) = delete;
  DownloadHistory& operator=(const DownloadHistory&) = delete;

  // True only after committing a new snapshot.
  bool record(const DownloadResult& result, bool movedAfterPause = false);
  std::unique_ptr<ValueBase> list(const Dict* options, bool jsonRpc);
  std::unique_ptr<ValueBase> detail(const std::string& id, const Dict* options);
  std::unique_ptr<ValueBase> remove(const List& ids);
  std::unique_ptr<ValueBase> purge();

private:
  sqlite3* db_ = nullptr;
  int maxResults_;
  int64_t count_ = 0;
  std::chrono::steady_clock::time_point lastWarning_{};
  void requireOpen() const;
  void prune();
  void warn();
};
}
#endif
