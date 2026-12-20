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
#include "UDPTrackerProxyCommand.h"

#include <array>
#include <cstring>

#include "DlRetryEx.h"
#include "DownloadEngine.h"
#include "LogFactory.h"
#include "Logger.h"
#include "Option.h"
#include "SocketCore.h"
#include "TrackerWatcherCommand.h"
#include "UDPTrackerRequest.h"
#include "bittorrent_helper.h"
#include "fmt.h"
#include "util.h"
#include "wallclock.h"

namespace aria2 {

UDPTrackerProxyCommand::UDPTrackerProxyCommand(
    cuid_t cuid, DownloadEngine* e,
    const std::shared_ptr<UDPTrackerRequest>& req,
    const std::shared_ptr<Option>& option)
    : Command(cuid),
      e_(e),
      req_(req),
      session_(e, this, option, Socks5Handshake::UDP_ASSOCIATE, req->remoteAddr,
               req->remotePort),
      client_(make_unique<UDPTrackerClient>()),
      timeout_(option->getAsInt(PREF_BT_TRACKER_TIMEOUT))
{
  setStatus(STATUS_ONESHOT_REALTIME);
  A2_LOG_INFO(
      fmt("CUID#%" PRId64 " - UDP tracker via SOCKS5 UDP ASSOCIATE", cuid));
}

UDPTrackerProxyCommand::~UDPTrackerProxyCommand()
{
  if (udp_) {
    e_->deleteSocketForReadCheck(session_.socket(), this);
    e_->deleteSocketForReadCheck(udp_, this);
    if (waitingWrite_) {
      e_->deleteSocketForWriteCheck(udp_, this);
    }
  }
}

void UDPTrackerProxyCommand::openRelay()
{
  // A connected UDP socket accepts datagrams only from the negotiated relay.
  auto udp = std::make_shared<SocketCore>(SOCK_DGRAM);
  udp->establishConnection(session_.relayHost(), session_.relayPort(), false);
  udp_ = std::move(udp);
  e_->addSocketForReadCheck(session_.socket(), this);
  e_->addSocketForReadCheck(udp_, this);
  started_ = global::wallclock();
  target_ = session_.target();
  client_->addRequest(req_);
}

void UDPTrackerProxyCommand::receive()
{
  std::array<unsigned char, 65536> data;
  size_t len = data.size();
  udp_->readData(data.data(), len);
  if (!len || client_->getInflightRequests().empty()) {
    return;
  }
  std::string source;
  uint16_t port;
  auto offset = parseSocks5UdpHeader(source, port, data.data(), len);
  if (!offset || port != req_->remotePort || len - offset < 8) {
    return;
  }
  // Remote DNS usually returns a numeric source for a domain destination.
  // Accept it only from our relay, for the sole expected action and
  // transaction.
  auto payload = data.data() + offset;
  auto action = bittorrent::getIntParam(payload, 0);
  const auto& expected = client_->getInflightRequests().front();
  if ((action != UDPT_ACT_ERROR &&
       action != static_cast<uint32_t>(expected->action)) ||
      bittorrent::getIntParam(payload, 4) != expected->transactionId) {
    return;
  }
  unsigned char address[16], target[16];
  const auto size = net::getBinAddr(address, source);
  const auto targetSize = net::getBinAddr(target, target_);
  if (targetSize) {
    // IPv6 literals can have several textual representations.
    if (size != targetSize || memcmp(address, target, size) != 0) {
      return;
    }
  }
  else if (!size && !util::strieq(source, target_)) {
    return;
  }
  std::shared_ptr<UDPTrackerRequest> received;
  if (client_->receiveReply(received, payload, len - offset, req_->remoteAddr,
                            port, global::wallclock(), size == 16) == 0 &&
      action == UDPT_ACT_CONNECT) {
    // Keep the endpoint which issued this connection ID, even with round
    // robin DNS. The tracker client still uses the logical tracker name.
    target_ = source;
  }
}

void UDPTrackerProxyCommand::sendPending()
{
  auto& now = global::wallclock();
  while (!client_->getPendingRequests().empty()) {
    unsigned char payload[100];
    std::string host;
    uint16_t port;
    auto len =
        client_->createRequest(payload, sizeof(payload), host, port, now);
    if (len < 0) {
      break; // Waiting for the tracker connection ID.
    }
    auto frame = socks5UdpHeader(target_, port);
    frame.insert(frame.end(), payload, payload + len);
    auto sent = udp_->writeData(frame.data(), frame.size());
    if (!sent && udp_->wantWrite()) {
      if (!waitingWrite_) {
        e_->addSocketForWriteCheck(udp_, this);
        waitingWrite_ = true;
      }
      return;
    }
    if (static_cast<size_t>(sent) != frame.size()) {
      throw DL_RETRY_EX("Incomplete SOCKS5 UDP datagram");
    }
    client_->requestSent(now);
  }
  if (waitingWrite_) {
    e_->deleteSocketForWriteCheck(udp_, this);
    waitingWrite_ = false;
  }
}

void UDPTrackerProxyCommand::process()
{
  if (!udp_) {
    if (!session_.advance(writeEventEnabled() || errorEventEnabled() ||
                          hupEventEnabled())) {
      return;
    }
    openRelay();
  }
  else {
    if (started_.difference(global::wallclock()) >= timeout_) {
      throw DL_RETRY_EX2("SOCKS5 UDP tracker timeout", error_code::TIME_OUT);
    }
    // TCP EOF invalidates the entire association (RFC 1928 section 7).
    unsigned char byte;
    size_t n = 1;
    session_.socket()->readData(&byte, n);
    if (n || !session_.socket()->wantRead()) {
      throw DL_RETRY_EX("SOCKS5 UDP control connection closed or invalid");
    }
    receive();
    client_->handleTimeout(global::wallclock());
  }
  sendPending();
}

void UDPTrackerProxyCommand::fail(int error)
{
  client_.reset();
  req_->state = UDPT_STA_COMPLETE;
  req_->error = error;
}

bool UDPTrackerProxyCommand::execute()
{
  if (!req_->user_data || e_->isForceHaltRequested()) {
    fail(UDPT_ERR_SHUTDOWN);
    return true;
  }
  try {
    process();
  }
  catch (RecoverableException& ex) {
    A2_LOG_WARN_EX("SOCKS5 UDP tracker request failed", ex);
    fail(ex.getErrorCode() == error_code::TIME_OUT ? UDPT_ERR_TIMEOUT
                                                   : UDPT_ERR_NETWORK);
  }
  if (req_->state == UDPT_STA_COMPLETE) {
    auto watcher = static_cast<TrackerWatcherCommand*>(req_->user_data);
    watcher->setStatus(STATUS_ONESHOT_REALTIME);
    e_->setNoWait(true);
    return true;
  }
  e_->addCommand(std::unique_ptr<Command>(this));
  return false;
}

} // namespace aria2
