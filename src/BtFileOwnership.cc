// SPDX-License-Identifier: GPL-2.0-or-later
#include "BtFileOwnership.h"

#include "File.h"
#include "util.h"

namespace aria2 {

bool BtFileOwnership::Identity::read(const std::string& path, bool directory)
{
#ifdef __MINGW32__
  auto handle = CreateFileW(
      utf8ToWChar(path).c_str(), FILE_READ_ATTRIBUTES,
      FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
      OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
      nullptr);
  if (handle == INVALID_HANDLE_VALUE) {
    return false;
  }
  BY_HANDLE_FILE_INFORMATION info;
  auto ok = GetFileInformationByHandle(handle, &info);
  CloseHandle(handle);
  if (!ok || (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) ||
      directory != !!(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) ||
      (!directory && info.nNumberOfLinks != 1)) {
    return false;
  }
  auto combine = [](DWORD high, DWORD low) {
    return (static_cast<uint64_t>(high) << 32) | low;
  };
  device = info.dwVolumeSerialNumber;
  inode = combine(info.nFileIndexHigh, info.nFileIndexLow);
  birth = combine(info.ftCreationTime.dwHighDateTime,
                  info.ftCreationTime.dwLowDateTime);
  changed = combine(info.ftLastWriteTime.dwHighDateTime,
                    info.ftLastWriteTime.dwLowDateTime);
  size = combine(info.nFileSizeHigh, info.nFileSizeLow);
#else
  // A creation time where available distinguishes files when an inode is
  // recycled during the transfer. Fall back to lstat on older systems.
#  if defined(__linux__) && defined(__GLIBC__) && defined(STATX_BTIME)
  struct statx sx{};
  if (statx(AT_FDCWD, path.c_str(), AT_SYMLINK_NOFOLLOW,
            STATX_BASIC_STATS | STATX_BTIME, &sx) == 0) {
    if (directory ? !S_ISDIR(sx.stx_mode)
                  : (!S_ISREG(sx.stx_mode) || sx.stx_nlink != 1)) {
      return false;
    }
    device = (static_cast<uint64_t>(sx.stx_dev_major) << 32) | sx.stx_dev_minor;
    inode = sx.stx_ino;
    birth = sx.stx_btime.tv_sec * 1000000000ULL + sx.stx_btime.tv_nsec;
    changed = sx.stx_ctime.tv_sec * 1000000000ULL + sx.stx_ctime.tv_nsec;
    size = sx.stx_size;
    return inode != 0;
  }
#  endif
  struct stat st;
  if (lstat(path.c_str(), &st) != 0 ||
      (directory ? !S_ISDIR(st.st_mode)
                 : (!S_ISREG(st.st_mode) || st.st_nlink != 1))) {
    return false;
  }
  device = st.st_dev;
  inode = st.st_ino;
  size = st.st_size;
  birth = 0;
  changed = st.st_ctime * 1000000000ULL;
#  if defined(__APPLE__)
  birth =
      st.st_birthtimespec.tv_sec * 1000000000ULL + st.st_birthtimespec.tv_nsec;
  changed += st.st_ctimespec.tv_nsec;
#  elif defined(__linux__)
  changed += st.st_ctim.tv_nsec;
#  endif
#endif
  return inode != 0;
}

bool BtFileOwnership::Identity::matches(const Identity& other,
                                        bool checkChanges) const
{
  return device == other.device && inode == other.inode &&
         birth == other.birth &&
         (!checkChanges || (changed == other.changed && size == other.size));
}

bool BtFileOwnership::recordIdentity(
    std::set<std::pair<uint64_t, uint64_t>>& seen, const std::string& path)
{
  Identity current;
  return !current.read(path, false) ||
         seen.emplace(current.device, current.inode).second;
}

bool BtFileOwnership::isRegularFile(const std::string& path)
{
  return Identity().read(path, false);
}

bool BtFileOwnership::isDirectory(const std::string& path)
{
  return Identity().read(path, true);
}

void BtFileOwnership::beforeCreate(const std::string& path,
                                   const std::string& basePath)
{
  pending_.clear();
  if (basePath.empty() || (!basePath_.empty() && basePath_ != basePath) ||
      path.size() <= basePath.size() + 1 ||
      !util::startsWith(path, basePath + "/") ||
      util::detectDirTraversal(path.substr(basePath.size() + 1)) ||
      File(path).exists()) {
    return;
  }
#ifdef __MINGW32__
  if (path.find_first_of("\\:", basePath.size()) != std::string::npos) {
    return;
  }
#endif

  basePath_ = basePath;
  if (!File(basePath).isDir()) {
    File(basePath).mkdirs();
  }
  // Track directories only when our own mkdir succeeds. A missing path at
  // one instant does not prove we created it.
  for (auto pos = basePath.size(); pos != std::string::npos;
       pos = path.find('/', pos + 1)) {
    auto dir = path.substr(0, pos);
    bool created = dir != basePath && directories_.count(dir) == 0 &&
                   a2mkdir(utf8ToWChar(dir).c_str(), DIR_OPEN_MODE) == 0;
    Identity current;
    if (!current.read(dir, true)) {
      return;
    }
    auto result = directories_.emplace(dir, current);
    if (!result.second && !result.first->second.matches(current)) {
      return;
    }
    if (created) {
      createdDirectories_.insert(dir);
    }
  }
  pending_ = path;
}

void BtFileOwnership::created(const std::string& path)
{
  Identity current;
  if (!path.empty() && pending_ == path && current.read(path, false)) {
    files_[path] = current;
  }
  pending_.clear();
}

void BtFileOwnership::setPaused(bool paused)
{
  if (paused == paused_) {
    return;
  }
  for (auto i = files_.begin(); i != files_.end();) {
    Identity current;
    if (!current.read(i->first, false) ||
        !i->second.matches(current, paused_)) {
      i = files_.erase(i);
    }
    else {
      i->second = current;
      ++i;
    }
  }
  paused_ = paused;
}

void BtFileOwnership::pause() { setPaused(true); }

void BtFileOwnership::resume() { setPaused(false); }

bool BtFileOwnership::owns(const std::string& path) const
{
  auto file = files_.find(path);
  if (file == files_.end()) {
    return false;
  }
  Identity current;
  for (auto dir = File(path).getDirname();; dir = File(dir).getDirname()) {
    auto i = directories_.find(dir);
    if (i == directories_.end() || !current.read(dir, true) ||
        !i->second.matches(current)) {
      return false;
    }
    if (dir == basePath_) {
      break;
    }
  }
  return current.read(path, false) && file->second.matches(current, paused_);
}

bool BtFileOwnership::remove(const std::string& path)
{
  if (!owns(path) || a2unlink(utf8ToWChar(path).c_str()) != 0) {
    return false;
  }
  files_.erase(path);
  auto dir = File(path).getDirname();
  while (createdDirectories_.count(dir)) {
    Identity current;
    if (!current.read(dir, true) || !directories_.at(dir).matches(current) ||
        a2rmdir(utf8ToWChar(dir).c_str()) != 0) {
      break;
    }
    createdDirectories_.erase(dir);
    directories_.erase(dir);
    dir = File(dir).getDirname();
  }
  return true;
}

} // namespace aria2
