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
#ifndef D_UDP_TRACKER_PROXY_COMMAND_H
#define D_UDP_TRACKER_PROXY_COMMAND_H

#include "Command.h"
#include "Socks5Session.h"
#include "UDPTrackerClient.h"

namespace aria2 {

// One UDP association and one tracker transaction chain per announce.
// No dependency on DHT, and no connection ID survives its relay.
class UDPTrackerProxyCommand : public Command {
public:
  UDPTrackerProxyCommand(cuid_t cuid, DownloadEngine* e,
                         const std::shared_ptr<UDPTrackerRequest>& req,
                         const std::shared_ptr<Option>& option);
  ~UDPTrackerProxyCommand() CXX11_OVERRIDE;
  bool execute() CXX11_OVERRIDE;

private:
  DownloadEngine* e_;
  std::shared_ptr<UDPTrackerRequest> req_;
  Socks5Session session_;
  std::unique_ptr<UDPTrackerClient> client_;
  std::shared_ptr<SocketCore> udp_;
  std::chrono::seconds timeout_;
  Timer started_;
  std::string target_;
  bool waitingWrite_ = false;

  void openRelay();
  void receive();
  void sendPending();
  void process();
  void fail(int error);
};

} // namespace aria2

#endif // D_UDP_TRACKER_PROXY_COMMAND_H
