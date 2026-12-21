// SPDX-License-Identifier: GPL-2.0-or-later
#ifndef D_BT_FILE_OWNERSHIP_H
#define D_BT_FILE_OWNERSHIP_H

#include "common.h"

#include <map>
#include <set>
#include <string>

namespace aria2 {

// One instance per download, surviving stop/start cycles in the same process.
// A filename in a torrent or a control file alone cannot authorize deletion.
class BtFileOwnership {
public:
  // Call immediately before and after successful exclusive file creation.
  void beforeCreate(const std::string& path, const std::string& basePath);
  void created(const std::string& path);

  // Capture file metadata after closing the writers. Recheck before allowing
  // the download to modify the files again.
  void pause();
  void resume();

  bool paused() const { return paused_; }
  bool owns(const std::string& path) const;
  // Detect two torrent entries resolving to one file, e.g. case aliases.
  static bool recordIdentity(std::set<std::pair<uint64_t, uint64_t>>& seen,
                             const std::string& path);
  bool remove(const std::string& path);

  static bool isRegularFile(const std::string& path);
  static bool isDirectory(const std::string& path);

private:
  struct Identity {
    uint64_t device;
    uint64_t inode;
    uint64_t birth;
    uint64_t changed;
    uint64_t size;

    bool read(const std::string& path, bool directory);
    bool matches(const Identity& other, bool checkChanges = false) const;
  };

  std::string pending_;
  std::string basePath_;
  std::map<std::string, Identity> files_;
  std::map<std::string, Identity> directories_;
  std::set<std::string> createdDirectories_;
  bool paused_ = false;

  void setPaused(bool paused);
};

} // namespace aria2

#endif // D_BT_FILE_OWNERSHIP_H
