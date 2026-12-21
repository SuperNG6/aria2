// SPDX-License-Identifier: GPL-2.0-or-later
#ifndef D_BT_FILE_SELECTION_H
#define D_BT_FILE_SELECTION_H

#include "BtFileOwnership.h"

#include <memory>
#include <vector>

namespace aria2 {

class BtProgressInfoFile;
class DefaultPieceStorage;
class DownloadContext;

// Lives as long as the request group. Disk adaptors and piece storage are
// replaced on every restart, including a change of select-file via RPC.
class BtFileSelection {
  std::shared_ptr<DownloadContext> dctx_;
  std::string prefix_;
  BtFileOwnership ownership_;

public:
  explicit BtFileSelection(const std::shared_ptr<DownloadContext>& dctx);

  void prepare(DefaultPieceStorage& storage, BtProgressInfoFile& progress);
  void pause() { ownership_.pause(); }
  void removeDeselected(const std::vector<bool>& previous,
                        DefaultPieceStorage& storage,
                        BtProgressInfoFile& progress);

  // If the feature was turned off between runs, the ordinary disk adaptor
  // cannot serve data backed only by part files.
  void discardMissing(DefaultPieceStorage& storage) const;
};

} // namespace aria2
#endif // D_BT_FILE_SELECTION_H
