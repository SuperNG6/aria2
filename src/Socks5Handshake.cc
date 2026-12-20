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
#include "Socks5Handshake.h"

#include <cassert>

#include "DlRetryEx.h"
#include "SocketCore.h"
#include "TrackerProxy.h"
#include "fmt.h"

namespace aria2 {
namespace {

using Bytes = std::vector<unsigned char>;

void appendString(Bytes& dest, const std::string& s)
{
  if (s.empty() || s.size() > 255) {
    throw DL_RETRY_EX("Invalid SOCKS5 field length");
  }
  dest.push_back(static_cast<unsigned char>(s.size()));
  dest.insert(dest.end(), s.begin(), s.end());
}

void appendAddress(Bytes& dest, const std::string& host, uint16_t port)
{
  unsigned char addr[16];
  const auto len = net::getBinAddr(addr, host);
  if (len) {
    dest.push_back(len == 4 ? 1 : 4);
    dest.insert(dest.end(), addr, addr + len);
  }
  else {
    dest.push_back(3);
    appendString(dest, host);
  }
  dest.push_back(port >> 8);
  dest.push_back(port & 0xff);
}

// Both the command reply and the UDP envelope use ATYP at offset 3.
size_t headerLength(const unsigned char* data, size_t length)
{
  if (length < 4) {
    return 4;
  }
  switch (data[3]) {
  case 1:
    return 10;
  case 4:
    return 22;
  case 3:
    if (length < 5) {
      return 5;
    }
    return data[4] ? 7 + data[4] : 0;
  default:
    return 0;
  }
}

bool parseAddress(std::string& host, uint16_t& port, const unsigned char* data,
                  size_t length)
{
  if (data[3] == 3) {
    host.assign(reinterpret_cast<const char*>(data + 5), data[4]);
    if (host.find('\0') != std::string::npos) {
      return false;
    }
  }
  else {
    char addr[64];
    if (inetNtop(data[3] == 1 ? AF_INET : AF_INET6, data + 4, addr,
                 sizeof(addr)) != 0) {
      return false;
    }
    host = addr;
  }
  port = (data[length - 2] << 8) | data[length - 1];
  return true;
}

} // namespace

Socks5Handshake::Socks5Handshake(const TrackerProxy& proxy, Operation operation,
                                 const std::string& host, uint16_t port)
    : output_{5, 1, 0}, request_{5, static_cast<unsigned char>(operation), 0}
{
  if (!proxy.username.empty()) {
    output_[2] = 2;
    auth_.push_back(1);
    appendString(auth_, proxy.username);
    appendString(auth_, proxy.password);
  }
  appendAddress(request_, host, port);
}

const char* Socks5Handshake::stage() const
{
  switch (state_) {
  case METHOD:
    return "method negotiation";
  case AUTH:
    return "authentication";
  case REPLY:
    return "command reply";
  default:
    return "established";
  }
}

void Socks5Handshake::written(size_t n)
{
  assert(n <= output_.size());
  output_.erase(output_.begin(), output_.begin() + n);
}

size_t Socks5Handshake::readLength() const
{
  if (!output_.empty() || finished()) {
    return 0;
  }
  if (state_ != REPLY) {
    return 2 - input_.size();
  }
  return headerLength(input_.data(), input_.size()) - input_.size();
}

void Socks5Handshake::receive(const unsigned char* data, size_t length)
{
  assert(length && length <= readLength());
  input_.insert(input_.end(), data, data + length);
  if (state_ == REPLY) {
    if (input_.size() < 4) {
      return;
    }
    if (input_[0] != 5 || input_[2] != 0 ||
        !headerLength(input_.data(), input_.size())) {
      throw DL_RETRY_EX("Invalid SOCKS5 reply");
    }
    if (input_[1] != 0) {
      throw DL_RETRY_EX(fmt("SOCKS5 request rejected (REP=%u)", input_[1]));
    }
    if (readLength()) {
      return;
    }
    if (!parseAddress(boundHost_, boundPort_, input_.data(), input_.size())) {
      throw DL_RETRY_EX("Invalid SOCKS5 bound address");
    }
    state_ = DONE;
    return;
  }
  if (input_.size() < 2) {
    return;
  }
  if (state_ == METHOD) {
    if (input_[0] != 5 || input_[1] != (auth_.empty() ? 0 : 2)) {
      throw DL_RETRY_EX("SOCKS5 authentication method rejected");
    }
    if (!auth_.empty()) {
      output_.swap(auth_);
      state_ = AUTH;
      input_.clear();
      return;
    }
  }
  else if (input_[0] != 1 || input_[1] != 0) {
    throw DL_RETRY_EX("SOCKS5 authentication failed");
  }
  output_.swap(request_);
  input_.clear();
  state_ = REPLY;
}

std::vector<unsigned char> socks5UdpHeader(const std::string& host,
                                           uint16_t port)
{
  Bytes data{0, 0, 0};
  appendAddress(data, host, port);
  return data;
}

size_t parseSocks5UdpHeader(std::string& host, uint16_t& port,
                            const unsigned char* data, size_t length)
{
  if (length < 4 || data[0] || data[1] || data[2]) {
    return 0;
  }
  const auto n = headerLength(data, length);
  if (!n || length <= n || !parseAddress(host, port, data, n)) {
    return 0;
  }
  return n;
}

} // namespace aria2
