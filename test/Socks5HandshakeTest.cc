#include "Socks5Handshake.h"

#include <cppunit/extensions/HelperMacros.h>

#include "DlRetryEx.h"
#include "DlAbortEx.h"
#include "Option.h"
#include "TrackerProxy.h"

namespace aria2 {

class Socks5HandshakeTest : public CppUnit::TestFixture {
  CPPUNIT_TEST_SUITE(Socks5HandshakeTest);
  CPPUNIT_TEST(testConfig);
  CPPUNIT_TEST(testConnect);
  CPPUNIT_TEST(testAuthenticate);
  CPPUNIT_TEST(testErrors);
  CPPUNIT_TEST(testUdpHeader);
  CPPUNIT_TEST_SUITE_END();

  using Bytes = std::vector<unsigned char>;

  static void exchange(Socks5Handshake& h, const Bytes& request,
                       const Bytes& response)
  {
    CPPUNIT_ASSERT(request == h.output());
    while (!h.output().empty()) {
      CPPUNIT_ASSERT_EQUAL(size_t(0), h.readLength());
      h.written(1);
    }
    for (auto c : response) {
      CPPUNIT_ASSERT(h.readLength() > 0);
      h.receive(&c, 1);
    }
  }

public:
  void testConfig()
  {
    Option option;
    CPPUNIT_ASSERT(TrackerProxy::parse(option).host.empty());
    for (const char* uri :
         {"http://foo:80", "socks5://foo", "socks5://[foo]:80",
          "socks5://foo:0", "socks5://:80", "socks5://foo:65536",
          "socks5://foo:80/", "socks5://foo:80?", "socks5://foo:80#x",
          "socks5://a:b@foo:80"}) {
      option.put(PREF_BT_TRACKER_PROXY, uri);
      CPPUNIT_ASSERT_THROW(TrackerProxy::parse(option), DlAbortEx);
    }
    option.put(PREF_BT_TRACKER_PROXY, "socks5://[::1]:65535");
    auto proxy = TrackerProxy::parse(option);
    CPPUNIT_ASSERT_EQUAL(std::string("::1"), proxy.host);
    CPPUNIT_ASSERT_EQUAL(uint16_t(65535), proxy.port);
    option.put(PREF_BT_TRACKER_PROXY_USER, "user");
    CPPUNIT_ASSERT_THROW(TrackerProxy::parse(option), DlAbortEx);
    option.put(PREF_BT_TRACKER_PROXY_PASSWD, std::string(256, 'x'));
    CPPUNIT_ASSERT_THROW(TrackerProxy::parse(option), DlAbortEx);
    option.put(PREF_BT_TRACKER_PROXY_PASSWD, std::string(255, 'x'));
    CPPUNIT_ASSERT_EQUAL(size_t(255),
                         TrackerProxy::parse(option).password.size());
  }

  void testConnect()
  {
    Socks5Handshake h({}, Socks5Handshake::CONNECT, "a.b", 443);
    exchange(h, {5, 1, 0}, {5, 0});
    exchange(h, {5, 1, 0, 3, 3, 'a', '.', 'b', 1, 187},
             {5, 0, 0, 1, 127, 0, 0, 1, 4, 1});
    CPPUNIT_ASSERT(h.finished());
    CPPUNIT_ASSERT_EQUAL(size_t(0), h.readLength());
    CPPUNIT_ASSERT_EQUAL(std::string("127.0.0.1"), h.boundHost());
    CPPUNIT_ASSERT_EQUAL(uint16_t(1025), h.boundPort());
  }

  void testAuthenticate()
  {
    TrackerProxy proxy;
    proxy.username = "ab";
    proxy.password = "c";
    Socks5Handshake h(proxy, Socks5Handshake::UDP_ASSOCIATE, "0.0.0.0", 0);
    exchange(h, {5, 1, 2}, {5, 2});
    exchange(h, {1, 2, 'a', 'b', 1, 'c'}, {1, 0});
    exchange(h, {5, 3, 0, 1, 0, 0, 0, 0, 0, 0},
             {5, 0, 0, 3, 3, 'a', '.', 'b', 1, 2});
    CPPUNIT_ASSERT(h.finished());
    CPPUNIT_ASSERT_EQUAL(std::string("a.b"), h.boundHost());
    CPPUNIT_ASSERT_EQUAL(uint16_t(258), h.boundPort());
  }

  void testErrors()
  {
    TrackerProxy proxy;
    proxy.username = "x";
    proxy.password = "y";
    Socks5Handshake h(proxy, Socks5Handshake::CONNECT, "a", 80);
    CPPUNIT_ASSERT_THROW(exchange(h, {5, 1, 2}, {5, 0}), DlRetryEx);
    Socks5Handshake auth(proxy, Socks5Handshake::CONNECT, "a", 80);
    exchange(auth, {5, 1, 2}, {5, 2});
    CPPUNIT_ASSERT_THROW(exchange(auth, {1, 1, 'x', 1, 'y'}, {1, 1}),
                         DlRetryEx);
    for (const auto& reply :
         {Bytes{5, 1, 0, 1}, Bytes{4, 0, 0, 1}, Bytes{5, 0, 1, 1},
          Bytes{5, 0, 0, 9}, Bytes{5, 0, 0, 3, 0}}) {
      Socks5Handshake bad({}, Socks5Handshake::CONNECT, "a", 80);
      exchange(bad, {5, 1, 0}, {5, 0});
      CPPUNIT_ASSERT_THROW(exchange(bad, {5, 1, 0, 3, 1, 'a', 0, 80}, reply),
                           DlRetryEx);
    }
    CPPUNIT_ASSERT_THROW(socks5UdpHeader(std::string(256, 'z'), 80), DlRetryEx);
  }

  void testUdpHeader()
  {
    for (std::string host : {"127.0.0.1", "::1", "tracker.invalid"}) {
      auto data = socks5UdpHeader(host, 6969);
      std::string addr;
      uint16_t port = 0;
      for (size_t n = 0; n <= data.size(); ++n) {
        CPPUNIT_ASSERT(!parseSocks5UdpHeader(addr, port, data.data(), n));
      }
      data.push_back(0x42);
      CPPUNIT_ASSERT_EQUAL(
          data.size() - 1,
          parseSocks5UdpHeader(addr, port, data.data(), data.size()));
      CPPUNIT_ASSERT_EQUAL(host, addr);
      CPPUNIT_ASSERT_EQUAL(uint16_t(6969), port);
      data[2] = 1;
      CPPUNIT_ASSERT(
          !parseSocks5UdpHeader(addr, port, data.data(), data.size()));
    }
  }
};

CPPUNIT_TEST_SUITE_REGISTRATION(Socks5HandshakeTest);

} // namespace aria2
