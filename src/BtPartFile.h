/* <!-- copyright */
/*
 * aria2 - The high speed download utility
 *
 * Copyright (C) 2026 aria2 contributors
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation; either version 2 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program; if not, write to the Free Software
 * Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA
 *
 * In addition, as a special exception, the copyright holders give
 * permission to link the code of portions of this program with the
 * OpenSSL library under certain conditions as described in each
 * individual source file, and distribute linked combinations
 * including the two.
 * You must obey the GNU General Public License in all respects
 * for all of the code used other than OpenSSL.  If you modify
 * file(s) with this exception, you may extend this exception to your
 * version of the file(s), but you are not obligated to do so.  If you
 * do not wish to do so, delete this exception statement from your
 * version.  If you delete this exception statement from all source
 * files in the program, then also delete it here.
 */
/* copyright --> */
#ifndef D_BT_PART_FILE_H
#define D_BT_PART_FILE_H

#include "DefaultDiskWriter.h"

#include <memory>

namespace aria2 {

class FileEntry;

// A skipped file can share its first and last pieces with other files.
// Pack just these fragments after a header, keeping the offsets stable
// across changes to the selection. Callers use offsets in the skipped file.
class BtPartFile : public DefaultDiskWriter {
  std::string path_;
  std::string header_;
  std::string payload_;
  std::unique_ptr<DefaultDiskWriter> original_;
  int64_t length_;
  int64_t prefixEnd_;
  int64_t suffixStart_;

  size_t span(int64_t offset) const;
  int64_t physicalOffset(int64_t offset) const;

public:
  BtPartFile(const std::string& path, const FileEntry& file,
             int32_t pieceLength);

  // Existing unselected files are read-only. A boundary write creates
  // a private copy of the two edges, leaving the original untouched.
  void preservePayload(const std::string& path) { payload_ = path; }
  void openFile(int64_t totalLength = 0) CXX11_OVERRIDE;
  void closeFile() CXX11_OVERRIDE;
  void openExistingFile(int64_t totalLength = 0) CXX11_OVERRIDE;
  void initAndOpenFile(int64_t totalLength = 0) CXX11_OVERRIDE;

  // This checks the stored length only. The control file still determines
  // which pieces are complete, as the suffix may have been written first.
  bool contains(int64_t offset, size_t len);

  void writeData(const unsigned char* data, size_t len,
                 int64_t offset) CXX11_OVERRIDE;
  ssize_t readData(unsigned char* data, size_t len,
                   int64_t offset) CXX11_OVERRIDE;

  void enableMmap() CXX11_OVERRIDE {}
  void dropCache(int64_t len, int64_t offset) CXX11_OVERRIDE {}
};

} // namespace aria2

#endif // D_BT_PART_FILE_H
