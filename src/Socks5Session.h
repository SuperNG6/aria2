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
#ifndef D_SOCKS5_SESSION_H
#define D_SOCKS5_SESSION_H

#include "common.h"

#include <memory>
#include <string>
#include <vector>

#include "Socks5Handshake.h"
#include "TimerA2.h"
#include "TrackerProxy.h"

namespace aria2 {

class AsyncNameResolverMan;
class Command;
class DownloadEngine;
class Option;
class SocketCore;

// An announce owns its session. Only this command's sockets and DNS
// queries are registered with the engine, independently of the HTTP pool.
class Socks5Session {
public:
  Socks5Session(DownloadEngine* e, Command* owner,
                const std::shared_ptr<Option>& option,
                Socks5Handshake::Operation operation, const std::string& host,
                uint16_t port);
  ~Socks5Session();

  // Returns false while waiting for DNS or socket readiness.
  bool advance(bool connectEvent);
  const std::shared_ptr<SocketCore>& socket() const { return socket_; }
  const std::string& proxyHost() const { return proxy_.host; }
  const std::string& target() const { return target_; }
  const std::string& relayHost() const { return relayHost_; }
  uint16_t relayPort() const { return handshake_->boundPort(); }

private:
  enum State { RESOLVE_TARGET, RESOLVE_PROXY, CONNECTING, NEGOTIATING, READY };
  enum Watch { NONE, READ, WRITE };
  void watch(Watch event);
  bool resolve(std::vector<std::string>& result, const std::string& host);
  bool connectProxy(bool connectEvent);
  bool negotiate();

  DownloadEngine* e_;
  Command* owner_;
  std::shared_ptr<Option> option_;
  TrackerProxy proxy_;
  Socks5Handshake::Operation operation_;
  std::string target_;
  uint16_t port_;
  Timer start_;
  State state_ = RESOLVE_TARGET;
  Watch watch_ = NONE;
  std::vector<std::string> addresses_;
  size_t next_ = 0;
  std::shared_ptr<SocketCore> socket_;
  std::unique_ptr<Socks5Handshake> handshake_;
  std::string relayHost_;
#ifdef ENABLE_ASYNC_DNS
  std::unique_ptr<AsyncNameResolverMan> resolver_;
#endif
};

} // namespace aria2

#endif // D_SOCKS5_SESSION_H
