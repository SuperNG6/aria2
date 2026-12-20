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
#include "TrackerHttpConnectCommand.h"

#include "DownloadEngine.h"
#include "HttpConnection.h"
#include "HttpRequestCommand.h"
#include "LogFactory.h"
#include "Logger.h"
#include "Request.h"
#include "RequestGroup.h"
#include "SocketCore.h"
#include "SocketRecvBuffer.h"
#include "fmt.h"

namespace aria2 {

TrackerHttpConnectCommand::TrackerHttpConnectCommand(
    cuid_t cuid, const std::shared_ptr<Request>& req,
    const std::shared_ptr<FileEntry>& fileEntry, RequestGroup* group,
    DownloadEngine* e)
    : AbstractCommand(cuid, req, fileEntry, group, e),
      session_(e, this, group->getOption(), Socks5Handshake::CONNECT,
               req->getHost(), req->getPort())
{
  A2_LOG_INFO(fmt("CUID#%" PRId64 " - %s tracker via SOCKS5 CONNECT", cuid,
                  req->getProtocol().c_str()));
  setStatus(STATUS_ONESHOT_REALTIME);
}

bool TrackerHttpConnectCommand::executeInternal()
{
  if (!session_.advance(writeEventEnabled() || errorEventEnabled() ||
                        hupEventEnabled())) {
    addCommandSelf();
    return false;
  }
  // Keep the original Request for Host, SNI and certificate verification.
  const auto& socket = session_.socket();
  const auto& req = getRequest();
  auto peer = socket->getPeerInfo();
  req->setConnectedAddrInfo(session_.proxyHost(), peer.addr, peer.port);
  auto conn = std::make_shared<HttpConnection>(
      getCuid(), socket, std::make_shared<SocketRecvBuffer>(socket));
  auto e = getDownloadEngine();
  auto next = make_unique<HttpRequestCommand>(
      getCuid(), req, getFileEntry(), getRequestGroup(), conn, e, socket);
  next->setStatus(STATUS_ONESHOT_REALTIME);
  e->setNoWait(true);
  e->addCommand(std::move(next));
  return true;
}

} // namespace aria2
