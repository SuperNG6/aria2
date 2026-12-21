// SPDX-License-Identifier: GPL-2.0-or-later
#include "BtFileSelection.h"

#include <algorithm>
#include <array>
#include <set>

#include "BtPartFile.h"
#include "BtProgressInfoFile.h"
#include "DefaultPieceStorage.h"
#include "DlAbortEx.h"
#include "DownloadContext.h"
#include "File.h"
#include "FileEntry.h"
#include "LogFactory.h"
#include "MultiDiskAdaptor.h"
#include "bittorrent_helper.h"
#include "fmt.h"
#include "message.h"
#include "util.h"

namespace aria2 {

namespace {
// Half-open interval of pieces intersecting a non-empty file.
struct PieceRange {
  size_t first, end;

  PieceRange(const FileEntry& file, int32_t length)
      : first(file.getOffset() / length),
        end((file.getOffset() + file.getLength() - 1) / length + 1)
  {
  }
};

// Transfer only the intersection of this piece with this file. Both
// writers use the same file-local logical offsets, even for a packed part.
void copyFragment(DiskWriter& src, DiskWriter& dst, int64_t offset, size_t len)
{
  std::array<unsigned char, 64_k> buf;
  while (len) {
    auto n = src.readData(buf.data(), std::min(len, buf.size()), offset);
    if (n <= 0) {
      throw DL_ABORT_EX("Short read while moving a shared BitTorrent piece.");
    }
    dst.writeData(buf.data(), n, offset);
    len -= n;
    offset += n;
  }
}

struct Fragment {
  int64_t offset;
  size_t length;

  Fragment(const FileEntry& file, size_t index, int32_t pieceLength)
  {
    int64_t start =
        static_cast<int64_t>(index) * pieceLength - file.getOffset();
    offset = std::max<int64_t>(0, start);
    length = std::min(file.getLength(), start + pieceLength) - offset;
  }
};
} // namespace

BtFileSelection::BtFileSelection(const std::shared_ptr<DownloadContext>& dctx)
    : dctx_(dctx),
      prefix_(dctx->getBasePath() + ".aria2.parts/" +
              bittorrent::getInfoHashString(dctx) + ".")
{
}

void BtFileSelection::discardMissing(DefaultPieceStorage& storage) const
{
  std::vector<bool> discard(dctx_->getNumPieces());
  const auto& files = dctx_->getFileEntries();
  for (size_t i = 0; i < files.size(); ++i) {
    auto& file = *files[i];
    if (!file.getLength()) {
      continue;
    }
    PieceRange range(file, dctx_->getPieceLength());
    if (!file.exists()) {
      std::fill(discard.begin() + range.first, discard.begin() + range.end,
                true);
    }
    else if (File(prefix_ + util::itos(i + 1)).exists()) {
      // The protected original may differ from its private overlay.
      discard[range.first] = discard[range.end - 1] = true;
    }
  }
  storage.discardPieces(discard);
}

void BtFileSelection::prepare(DefaultPieceStorage& storage,
                              BtProgressInfoFile& progress)
{
  auto& disk = static_cast<MultiDiskAdaptor&>(*storage.getDiskAdaptor());
  disk.setPartFilePrefix(prefix_);
  ownership_.resume();
  auto pieceLength = dctx_->getPieceLength();
  const auto& files = dctx_->getFileEntries();
  std::vector<bool> discard(dctx_->getNumPieces());
  std::vector<std::string> restored;
  for (size_t i = 0; i < files.size(); ++i) {
    auto& file = *files[i];
    const auto& path = file.getPath();
    const auto partPath = prefix_ + util::itos(i + 1);
    bool existing = file.exists();
    bool havePart = file.getLength() && File(partPath).exists();
    if (existing && !havePart) {
      continue;
    }
    BtPartFile part(partPath, file, pieceLength);
    if (havePart) {
      part.enableReadOnly();
      part.openExistingFile();
    }

    DefaultDiskWriter output(path);
    if (file.isRequested() && !existing) {
      ownership_.beforeCreate(path, dctx_->getBasePath());
      output.createExclusive();
      ownership_.created(path);
    }
    if (!file.getLength()) {
      continue;
    }

    PieceRange range(file, pieceLength);
    try {
      for (size_t p = range.first; p < range.end; ++p) {
        bool edge = p == range.first || p + 1 == range.end;
        if (existing && !edge) {
          continue;
        }
        // Never overwrite a pre-existing payload with an overlay. On
        // re-selection its boundaries must be checked or downloaded again.
        if (existing && file.isRequested()) {
          discard[p] = true;
          continue;
        }
        if (havePart && edge && storage.hasPiece(p) &&
            storage.isPieceSelected(p)) {
          Fragment frag(file, p, pieceLength);
          if (part.contains(frag.offset, frag.length)) {
            if (file.isRequested()) {
              copyFragment(part, output, frag.offset, frag.length);
            }
            continue;
          }
        }
        // A missing file cannot back exclusive or partially received pieces.
        discard[p] = true;
      }
      if (havePart && file.isRequested()) {
        if (!existing) {
          output.syncOrThrow();
        }
        restored.push_back(partPath);
      }
    }
    catch (RecoverableException&) {
      if (!existing && file.isRequested()) {
        output.closeFile();
        ownership_.remove(path);
      }
      throw;
    }
  }
  storage.discardPieces(discard);
  if (!restored.empty()) {
    progress.save();
    for (const auto& path : restored) {
      if (BtFileOwnership::isRegularFile(path)) {
        File(path).remove();
      }
    }
  }
}

void BtFileSelection::removeDeselected(const std::vector<bool>& previous,
                                       DefaultPieceStorage& storage,
                                       BtProgressInfoFile& progress)
{
  const auto& files = dctx_->getFileEntries();
  auto pieceLength = dctx_->getPieceLength();
  std::vector<bool> discard(dctx_->getNumPieces());
  std::vector<std::string> remove;
  if (!ownership_.paused()) {
    // Closing the writers may have failed while draining the cache.
    return;
  }
  std::set<std::pair<uint64_t, uint64_t>> identities;
  for (const auto& file : files) {
    if (!BtFileOwnership::recordIdentity(identities, file->getPath())) {
      return;
    }
  }
  for (size_t i = 0; i < files.size(); ++i) {
    auto& file = *files[i];
    const auto& path = file.getPath();
    if (!previous[i] || file.isRequested() || !file.getLength() ||
        !ownership_.owns(path)) {
      continue;
    }
    PieceRange range(file, pieceLength);
    size_t missing = range.first;
    while (missing < range.end && storage.hasPiece(missing)) {
      ++missing;
    }
    if (missing == range.end) {
      continue;
    }

    DefaultDiskWriter input(path);
    BtPartFile part(prefix_ + util::itos(i + 1), file, pieceLength);
    bool copying = false;
    for (size_t p = range.first; p < range.end; ++p) {
      if (!storage.isPieceSelected(p) || !storage.hasPiece(p)) {
        discard[p] = true;
        continue;
      }
      if (!copying) {
        input.enableReadOnly();
        input.openExistingFile();
        part.openFile();
        copying = true;
      }
      Fragment frag(file, p, pieceLength);
      copyFragment(input, part, frag.offset, frag.length);
    }
    if (copying) {
      part.syncOrThrow();
    }
    remove.push_back(path);
  }
  if (remove.empty()) {
    return;
  }
  // A failed migration or control-file write must leave all originals intact.
  storage.discardPieces(discard);
  progress.save();
  for (const auto& path : remove) {
    if (ownership_.remove(path)) {
      A2_LOG_INFO(fmt(MSG_FILE_REMOVED, path.c_str()));
    }
    else {
      A2_LOG_WARN(fmt(MSG_FILE_COULD_NOT_REMOVED, path.c_str()));
    }
  }
}

} // namespace aria2
