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
#include "TrackerProxy.h"

#include "DlAbortEx.h"
#include "Option.h"
#include "SocketCore.h"
#include "uri.h"
#include "util.h"

namespace aria2 {

TrackerProxy TrackerProxy::parse(const Option& option)
{
  TrackerProxy proxy;
  const auto& uri = option.get(PREF_BT_TRACKER_PROXY);
  if (uri.empty()) {
    return proxy;
  }

  uri_split_result res{};
  if (uri.size() > 512 || !util::startsWith(uri, "socks5://") ||
      uri.find_first_of("/?#@", 9) != std::string::npos ||
      uri.find('\0') != std::string::npos ||
      uri_split(&res, uri.c_str()) != 0 || !res.port) {
    throw DL_ABORT_EX("bt-tracker-proxy requires socks5://HOST:PORT "
                      "without credentials, path, query or fragment");
  }
  proxy.host = uri::getFieldString(res, USR_HOST, uri.c_str());
  unsigned char addr[16];
  if (proxy.host.empty() || proxy.host.size() > 255 ||
      ((res.flags & USF_IPV6ADDR)
           ? net::getBinAddr(addr, proxy.host) != 16
           : proxy.host.find_first_not_of("abcdefghijklmnopqrstuvwxyz"
                                          "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                                          "0123456789.-_") !=
                 std::string::npos)) {
    throw DL_ABORT_EX("Invalid bt-tracker-proxy host");
  }
  proxy.port = res.port;
  proxy.username = option.get(PREF_BT_TRACKER_PROXY_USER);
  proxy.password = option.get(PREF_BT_TRACKER_PROXY_PASSWD);
  if (proxy.username.empty() != proxy.password.empty() ||
      proxy.username.size() > 255 || proxy.password.size() > 255) {
    throw DL_ABORT_EX("bt-tracker-proxy-user and bt-tracker-proxy-passwd "
                      "must both be empty or each contain 1-255 bytes");
  }
  proxy.remoteDNS = !option.defined(PREF_BT_TRACKER_PROXY_REMOTE_DNS) ||
                    option.getAsBool(PREF_BT_TRACKER_PROXY_REMOTE_DNS);
  return proxy;
}

} // namespace aria2
