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
#include "BtPartFile.h"

#include <algorithm>
#include <array>

#include "BtFileOwnership.h"
#include "DlAbortEx.h"
#include "FileEntry.h"
#include "fmt.h"
#include "util.h"

namespace aria2 {

BtPartFile::BtPartFile(const std::string& path, const FileEntry& file,
                       int32_t pieceLength)
    : DefaultDiskWriter(path), path_(path), length_(file.getLength())
{
  if (pieceLength <= 0 || file.getOffset() < 0 || length_ < 0) {
    throw DL_ABORT_EX("Invalid part file geometry.");
  }
  const auto start = file.getOffset() % pieceLength;
  prefixEnd_ = std::min(length_, (pieceLength - start) % pieceLength);
  const auto tail = (start + length_ % pieceLength) % pieceLength;
  suffixStart_ = length_ - std::min(length_, tail);
  if (suffixStart_ <= prefixEnd_) {
    // The whole file fits inside one piece or two adjacent shared pieces.
    prefixEnd_ = suffixStart_ = length_;
  }
  // The basename contains the info hash and file index.
  header_ = fmt("aria2-parts/1 %s %" PRId64 " %" PRId64 " %" PRId32 "\n",
                File(path).getBasename().c_str(), file.getOffset(), length_,
                pieceLength);
}

void BtPartFile::openFile(int64_t totalLength)
{
  if (File(path_).exists()) {
    openExistingFile();
  }
  else if (!payload_.empty()) {
    original_ = make_unique<DefaultDiskWriter>(payload_);
    original_->enableReadOnly();
    original_->openExistingFile();
  }
  else {
    initAndOpenFile();
  }
}

void BtPartFile::closeFile()
{
  original_.reset();
  DefaultDiskWriter::closeFile();
}

void BtPartFile::initAndOpenFile(int64_t totalLength)
{
  const auto dir = File(path_).getDirname();
  util::mkdirs(dir);
  if (!BtFileOwnership::isDirectory(dir)) {
    throw DL_ABORT_EX(fmt("Unsafe part file directory: %s", dir.c_str()));
  }
  createExclusive();
  try {
    DefaultDiskWriter::writeData(
        reinterpret_cast<const unsigned char*>(header_.data()), header_.size(),
        0);
  }
  catch (...) {
    closeFile();
    throw;
  }
}

void BtPartFile::openExistingFile(int64_t totalLength)
{
  if (!BtFileOwnership::isDirectory(File(path_).getDirname()) ||
      !BtFileOwnership::isRegularFile(path_)) {
    throw DL_ABORT_EX(fmt("Unsafe or missing part file: %s", path_.c_str()));
  }
  DefaultDiskWriter::openExistingFile();
  try {
    std::string header(header_.size(), '\0');
    if (DefaultDiskWriter::readData(
            reinterpret_cast<unsigned char*>(&header[0]), header.size(), 0) !=
            static_cast<ssize_t>(header.size()) ||
        header != header_ || size() > physicalOffset(length_)) {
      throw DL_ABORT_EX(fmt("Invalid part file: %s", path_.c_str()));
    }
  }
  catch (...) {
    closeFile();
    throw;
  }
}

size_t BtPartFile::span(int64_t offset) const
{
  if (offset < 0 || offset >= length_) {
    return 0;
  }
  if (offset < prefixEnd_) {
    return prefixEnd_ - offset;
  }
  return offset < suffixStart_ ? 0 : length_ - offset;
}

int64_t BtPartFile::physicalOffset(int64_t offset) const
{
  if (offset >= suffixStart_) {
    offset -= suffixStart_ - prefixEnd_;
  }
  return static_cast<int64_t>(header_.size()) + offset;
}

bool BtPartFile::contains(int64_t offset, size_t len)
{
  return len && len <= span(offset) &&
         physicalOffset(offset) + static_cast<int64_t>(len) <= size();
}

void BtPartFile::writeData(const unsigned char* data, size_t len,
                           int64_t offset)
{
  if (len > span(offset)) {
    throw DL_ABORT_EX(fmt("Write outside shared pieces: %s", path_.c_str()));
  }
  if (original_ && len) {
    initAndOpenFile();
    try {
      // The other edge may already belong to a verified piece.
      const auto size = original_->size();
      std::array<unsigned char, 64_k> buf;
      auto copy = [&](int64_t pos, int64_t end) {
        end = std::min(end, size);
        while (pos < end) {
          auto n = original_->readData(
              buf.data(), std::min<int64_t>(buf.size(), end - pos), pos);
          if (n <= 0) {
            throw DL_ABORT_EX("Could not read preserved file.");
          }
          DefaultDiskWriter::writeData(buf.data(), n, physicalOffset(pos));
          pos += n;
        }
      };
      copy(0, prefixEnd_);
      copy(suffixStart_, length_);
      original_.reset();
    }
    catch (...) {
      closeFile();
      File(path_).remove();
      throw;
    }
  }
  if (len) {
    DefaultDiskWriter::writeData(data, len, physicalOffset(offset));
  }
}

ssize_t BtPartFile::readData(unsigned char* data, size_t len, int64_t offset)
{
  if (original_) {
    return original_->readData(data, len, offset);
  }
  if (!payload_.empty() && !span(offset)) {
    DefaultDiskWriter original(payload_);
    original.enableReadOnly();
    original.openExistingFile();
    if (offset < suffixStart_) {
      len = std::min<int64_t>(len, suffixStart_ - offset);
    }
    return original.readData(data, len, offset);
  }
  len = std::min(len, span(offset));
  return len ? DefaultDiskWriter::readData(data, len, physicalOffset(offset))
             : 0;
}

} // namespace aria2
