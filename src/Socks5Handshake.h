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
#ifndef D_SOCKS5_HANDSHAKE_H
#define D_SOCKS5_HANDSHAKE_H

#include "common.h"
#include <string>
#include <vector>

namespace aria2 {

struct TrackerProxy;

// RFC 1928 / 1929. The caller owns the socket. Never read more than
// readLength() so the next protocol can take over the stream immediately.
class Socks5Handshake {
public:
  enum Operation { CONNECT = 1, UDP_ASSOCIATE = 3 };
  Socks5Handshake(const TrackerProxy& proxy, Operation operation,
                  const std::string& host, uint16_t port);

  const std::vector<unsigned char>& output() const { return output_; }
  void written(size_t n);
  size_t readLength() const;
  void receive(const unsigned char* data, size_t length);
  bool finished() const { return state_ == DONE; }
  const std::string& boundHost() const { return boundHost_; }
  uint16_t boundPort() const { return boundPort_; }
  const char* stage() const;

private:
  enum State { METHOD, AUTH, REPLY, DONE };
  State state_ = METHOD;
  std::vector<unsigned char> output_;
  std::vector<unsigned char> input_;
  std::vector<unsigned char> auth_;
  std::vector<unsigned char> request_;
  std::string boundHost_;
  uint16_t boundPort_ = 0;
};

// SOCKS5 UDP datagrams with FRAG = 0. Decoding returns the payload
// offset, or zero for a truncated, malformed or fragmented datagram.
std::vector<unsigned char> socks5UdpHeader(const std::string& host,
                                           uint16_t port);
size_t parseSocks5UdpHeader(std::string& host, uint16_t& port,
                            const unsigned char* data, size_t length);

} // namespace aria2

#endif // D_SOCKS5_HANDSHAKE_H
