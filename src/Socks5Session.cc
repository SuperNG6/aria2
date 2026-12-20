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
#include "Socks5Session.h"

#include "Command.h"
#include "DlRetryEx.h"
#include "DownloadEngine.h"
#include "NameResolver.h"
#include "Option.h"
#include "SocketCore.h"
#include "fmt.h"
#include "util.h"
#include "wallclock.h"
#ifdef ENABLE_ASYNC_DNS
#  include "AsyncNameResolverMan.h"
#endif

namespace aria2 {

Socks5Session::Socks5Session(DownloadEngine* e, Command* owner,
                             const std::shared_ptr<Option>& option,
                             Socks5Handshake::Operation operation,
                             const std::string& host, uint16_t port)
    : e_(e),
      owner_(owner),
      option_(option),
      proxy_(TrackerProxy::parse(*option)),
      operation_(operation),
      target_(host),
      port_(port),
      start_(global::wallclock())
{
}

Socks5Session::~Socks5Session()
{
  watch(NONE);
#ifdef ENABLE_ASYNC_DNS
  if (resolver_) {
    resolver_->disableNameResolverCheck(e_, owner_);
  }
#endif
}

void Socks5Session::watch(Watch event)
{
  if (event == watch_) {
    return;
  }
  if (watch_ == READ) {
    e_->deleteSocketForReadCheck(socket_, owner_);
  }
  else if (watch_ == WRITE) {
    e_->deleteSocketForWriteCheck(socket_, owner_);
  }
  watch_ = event;
  if (event == READ) {
    e_->addSocketForReadCheck(socket_, owner_);
  }
  else if (event == WRITE) {
    e_->addSocketForWriteCheck(socket_, owner_);
  }
}

bool Socks5Session::resolve(std::vector<std::string>& result,
                            const std::string& host)
{
  if (util::isNumericHost(host)) {
    result.push_back(host);
    return true;
  }
#ifdef ENABLE_ASYNC_DNS
  if (option_->getAsBool(PREF_ASYNC_DNS)) {
    if (!resolver_) {
      resolver_ = make_unique<AsyncNameResolverMan>();
      configureAsyncNameResolverMan(resolver_.get(), option_.get());
      resolver_->startAsync(host, e_, owner_);
    }
    if (resolver_->getStatus() == 0) {
      return false;
    }
    resolver_->getResolvedAddress(result);
    resolver_->disableNameResolverCheck(e_, owner_);
    resolver_.reset();
  }
  else
#endif
  {
    NameResolver resolver;
    if (option_->getAsBool(PREF_DISABLE_IPV6)) {
      resolver.setFamily(AF_INET);
    }
    resolver.resolve(result, host);
  }
  if (result.empty()) {
    throw DL_RETRY_EX(
        fmt("SOCKS5 name resolution failed for %s", host.c_str()));
  }
  return true;
}

bool Socks5Session::connectProxy(bool connectEvent)
{
  if (socket_) {
    if (!connectEvent) {
      return false;
    }
    const auto error = socket_->getSocketError();
    if (error.empty()) {
      return true;
    }
    watch(NONE);
    if (next_ == addresses_.size()) {
      throw DL_RETRY_EX("SOCKS5 proxy connection failed: " + error);
    }
  }
  while (next_ < addresses_.size()) {
    socket_ = std::make_shared<SocketCore>();
    try {
      socket_->establishConnection(addresses_[next_++], proxy_.port);
      watch(WRITE);
      return false;
    }
    catch (RecoverableException& ex) {
      if (next_ == addresses_.size()) {
        throw DL_RETRY_EX2("SOCKS5 proxy connection failed", ex);
      }
    }
  }
  throw DL_RETRY_EX("SOCKS5 proxy has no usable address");
}

bool Socks5Session::negotiate()
{
  // Each round either consumes bytes, advances a bounded handshake or
  // yields on EAGAIN. No bytes from the tunneled protocol are consumed.
  while (!handshake_->finished()) {
    const auto& out = handshake_->output();
    if (!out.empty()) {
      auto n = socket_->writeData(out.data(), out.size());
      if (!n) {
        watch(WRITE);
        return false;
      }
      handshake_->written(n);
    }
    else {
      unsigned char buf[262];
      auto n = handshake_->readLength();
      socket_->readData(buf, n);
      if (!n) {
        if (!socket_->wantRead()) {
          throw DL_RETRY_EX(
              fmt("SOCKS5 closed during %s", handshake_->stage()));
        }
        watch(READ);
        return false;
      }
      handshake_->receive(buf, n);
    }
  }
  watch(NONE);
  return true;
}

bool Socks5Session::advance(bool connectEvent)
{
  if (state_ == READY) {
    return true;
  }
  if (start_.difference(global::wallclock()) >=
      std::chrono::seconds(
          option_->getAsInt(PREF_BT_TRACKER_CONNECT_TIMEOUT))) {
    throw DL_RETRY_EX2(
        fmt("SOCKS5 timeout during %s",
            handshake_ ? handshake_->stage() : "proxy connection"),
        error_code::TIME_OUT);
  }
  if (state_ == RESOLVE_TARGET) {
    if (!proxy_.remoteDNS) {
      std::vector<std::string> targets;
      if (!resolve(targets, target_)) {
        return false;
      }
      target_ = targets.front();
    }
    state_ = RESOLVE_PROXY;
  }
  if (state_ == RESOLVE_PROXY) {
    if (!resolve(addresses_, proxy_.host)) {
      return false;
    }
    state_ = CONNECTING;
  }
  if (state_ == CONNECTING) {
    if (!connectProxy(connectEvent)) {
      return false;
    }
    if (operation_ == Socks5Handshake::CONNECT) {
      handshake_ =
          make_unique<Socks5Handshake>(proxy_, operation_, target_, port_);
    }
    else {
      // The UDP endpoint is not bound yet (RFC 1928 section 4).
      handshake_ = make_unique<Socks5Handshake>(
          proxy_, operation_,
          socket_->getAddressFamily() == AF_INET6 ? "::" : "0.0.0.0", 0);
    }
    state_ = NEGOTIATING;
  }
  if (!negotiate()) {
    return false;
  }
  if (operation_ == Socks5Handshake::UDP_ASSOCIATE) {
    relayHost_ = handshake_->boundHost();
    if (relayHost_ == "0.0.0.0" || relayHost_ == "::" ||
        relayHost_ == proxy_.host) {
      relayHost_ = socket_->getPeerInfo().addr;
    }
    if (!handshake_->boundPort() || !util::isNumericHost(relayHost_)) {
      throw DL_RETRY_EX("SOCKS5 proxy returned an invalid UDP relay endpoint");
    }
  }
  state_ = READY;
  return true;
}

} // namespace aria2
