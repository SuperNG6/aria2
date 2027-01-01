aria2 · SuperNG6
=================

这是基于 `aria2/aria2 <https://github.com/aria2/aria2>`_ 的命令行下载工具。
可以单独为 BT Tracker 设置 SOCKS5 代理，让 Peer 直连传输文件。
HTTP 下载支持单服务器超过 16 个连接、更小的分片和按状态码重试。

`最新版本 <https://github.com/SuperNG6/aria2/releases/latest>`_ ·
`历史版本 <https://github.com/SuperNG6/aria2/releases>`_ ·
`本分支命令手册 <doc/manual-src/en/aria2c.rst>`_ ·
`源码构建 <#how-to-build>`_

各平台二进制下载
------------------

点击架构直接下载最新正式版。Linux、macOS 和 Android 使用
``.tar.gz``，Windows 使用 ``.zip``。

.. list-table::
   :header-rows: 1

   * - 平台
     - 下载
     - 构建说明
   * - Linux
     - `amd64 (x86_64) <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-linux-amd64.tar.gz>`__ ·
       `arm64 (aarch64) <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-linux-arm64.tar.gz>`__ ·
       `armv7 (armhf) <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-linux-armv7.tar.gz>`__ ·
       `i386 <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-linux-i386.tar.gz>`__ ·
       `riscv64 <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-linux-riscv64.tar.gz>`__
     - 全静态链接，支持 SFTP，无需系统提供 OpenSSL 的 ``legacy.so``
   * - Windows
     - `64 位 (x86_64) <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-windows-x86_64.zip>`__ ·
       `32 位 (i686) <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-windows-i686.zip>`__
     - 第三方库静态链接，依赖 Windows 系统 DLL，使用 WinTLS
   * - macOS 12+
     - `Apple Silicon (arm64) <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-macos-arm64.tar.gz>`__ ·
       `Intel (x86_64) <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-macos-x86_64.tar.gz>`__
     - 动态链接系统库，使用 AppleTLS 和系统 DNS 解析器
   * - Android 10+
     - `arm64 <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-android-arm64.tar.gz>`__ ·
       `armv7 <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-android-armv7.tar.gz>`__ ·
       `x86_64 <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-android-x86_64.tar.gz>`__ ·
       `x86 <https://github.com/SuperNG6/aria2/releases/latest/download/aria2-android-x86.tar.gz>`__
     - 命令行程序，无 APK。动态链接系统的 libc、libm、libdl 和 zlib

Windows 和 macOS 版未经开发者证书签名。下载
`SHA256SUMS <https://github.com/SuperNG6/aria2/releases/latest/download/SHA256SUMS>`_
可核对压缩包的 SHA-256。以 Linux x86_64 为例，将两个文件放在同一目录后运行::

    sha256sum --ignore-missing -c SHA256SUMS
    tar -xzf aria2-linux-amd64.tar.gz
    ./aria2c --no-conf --help=retry-on

``--version`` 显示上游版本号。看到 ``retry-on-403`` 等选项即可确认包含下载增强功能。
下文假设 ``aria2c`` 已加入 PATH。在解压目录运行时，Linux 和 macOS 用
``./aria2c``，Windows PowerShell 用 ``.\aria2c.exe``。

Linux 和 Android 访问 HTTPS 时仍需可信的 CA 证书。Linux 版默认读取
``/etc/ssl/certs/ca-certificates.crt``。证书在其他位置时，可用
``--ca-certificate=/path/to/ca-bundle.pem`` 指定文件。

相比上游的改动与用法
----------------------

按大小筛选 BT 文件
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

在配套的 AriaNg 新建任务时勾选小文件过滤，填写整数 MB。等添加成功就可以
关闭浏览器。磁力链接或远程种子拿到文件列表后，aria2 会先筛选再开始下载。
选择“稍后下载”时，筛选后的内容任务保持暂停。

命令行也可以直接使用。例如只想下载至少 100 MB 的文件::

    aria2c --bt-min-file-size=100MB example.torrent

* 默认关闭。全局启用可在 ``aria2.conf`` 写入 ``bt-min-file-size=100MB``。
  使用大写 ``MB``，最小为 ``1MB``，每 MB 按 1,048,576 字节计算。填 ``0`` 关闭。
* 单文件种子及全部小于阈值的任务保留原选择。``select-file`` 的手动选择优先。
  跨文件分片仍可能带有相邻文件的数据，清理方式由原有选项决定。
* 可在 ``aria2c --version`` 或 ``aria2.getVersion`` 的 ``enabledFeatures``
  中查看 ``BitTorrent File Filter``。未提供该标识时，配套 AriaNg 继续使用
  需要保持页面打开的旧流程。详见 `联调规格 <doc/bt-file-filter-spec.md>`_。

取消选择后立即清理 BT 文件
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

要在整个种子下载完成前释放磁盘空间，可在添加任务前将以下配置写入
``aria2.conf``，或在创建任务时通过 RPC 设置同名选项::

    bt-remove-unselected-file-immediately=true

此功能默认关闭，适用于多文件种子和已获取元数据的磁力链接。例如，原来选中
第 1、2、3 项，在 AriaNg 取消勾选第 2 项，或通过 ``aria2.changeOption``
设置 ``{"select-file":"1,3"}``。活动任务会短暂暂停，清理本任务创建的未完成
文件并自动恢复。已暂停的任务保持暂停。

* 已完成、原本就存在、进程重启前已创建的文件会保留。设置了 ``index-out``
  的任务跳过自动删除。同时开启旧选项 ``bt-remove-unselected-file`` 时，
  新选项的保护规则优先。
* 请将 ``<种子根路径>.aria2.parts/`` 和 ``.aria2`` 控制文件一起保留。
  校验、续传和做种需要其中的共享分片数据。重新勾选时会补下缺失的数据。

BT Tracker 专用 SOCKS5 代理
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

当本地网络无法访问 Tracker、但可以直连 Peer 时，可只代理 Tracker 请求。
将地址换成自己的 SOCKS5 服务端地址，种子文件也可以换成带 Tracker 的磁力链接::

    aria2c --bt-tracker-proxy=socks5://127.0.0.1:7890 example.torrent

也可以把以下配置写入 ``aria2.conf``，用 ``aria2c --conf-path=./aria2.conf example.torrent``
加载。只需设置第一行，后两行是默认值::

    bt-tracker-proxy=socks5://127.0.0.1:7890
    bt-tracker-proxy-remote-dns=true
    bt-tracker-proxy-udp=true

* 默认关闭。启用后，HTTP(S) Tracker 及其重定向优先走专用代理，覆盖通用代理和
  ``no-proxy``。代理失败时按原规则重试或切换 Tracker，不会自动回退直连。
* 默认由代理解析 Tracker 域名。将 ``bt-tracker-proxy-remote-dns`` 设为
  ``false`` 可改用本地解析。代理服务器自身的域名始终由本机解析。
* UDP Tracker 使用 SOCKS5 UDP ASSOCIATE，关闭 DHT 也能工作。代理须支持 UDP 中继。
  **仅在允许 UDP Tracker 直连时** 设置 ``bt-tracker-proxy-udp=false``，
  此时 UDP Tracker 使用原有的 IPv4 DHT 通道和本地解析。
* 需要认证时，在配置文件中同时填写 ``bt-tracker-proxy-user`` 和
  ``bt-tracker-proxy-passwd``，不要把凭据写进代理地址。RPC 查询会省略密码。
  SOCKS5 用户名密码认证本身不加密，请使用可信代理并保护配置及会话文件。

**Peer 仍能看到你的出口 IP。** 磁力链接的元数据和文件由 Peer 直传。
DHT、PEX、局域网发现、Web Seed 和普通下载沿用各自设置。
Tracker 若公布代理出口地址，可能影响其他 Peer 主动连入。

通过 RPC 创建任务时，可将以下对象作为 ``aria2.addUri`` 或 ``aria2.addTorrent``
的选项传入。值使用字符串。传入 ``{"bt-tracker-proxy": ""}`` 可对单个新任务取消
继承的专用代理。已有任务不支持热切换代理::

    {
      "bt-tracker-proxy": "socks5://127.0.0.1:7890",
      "bt-tracker-proxy-remote-dns": "true",
      "bt-tracker-proxy-udp": "true"
    }

并发连接与分片
~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1

   * - 选项
     - 上游限制
     - 本分支限制
     - 默认值不变
   * - ``-x`` / ``max-connection-per-server``
     - 最多 16
     - 参数上限 2,147,483,647
     - 1
   * - ``-k`` / ``min-split-size``
     - 最小 1 MiB
     - 最小 1 KiB
     - 20 MiB
   * - ``piece-length``
     - 最小 1 MiB
     - 最小 1 KiB
     - 1 MiB

例如，允许一个任务向同一服务器建立最多 24 个连接。将示例网址换成实际下载地址::

    aria2c -x24 -s24 -k1M --piece-length=256K https://example.org/file.iso

``-x`` 限制每台服务器的连接数，``-s`` 限制整个任务的连接数，默认是 5。
实际并发还取决于文件大小和服务器对 Range 请求的支持。
``-k`` 决定何时继续拆分，``piece-length`` 决定分片边界，两者都可以小到 ``1K``。
大文件使用很小的分片会增加内存开销。BT 下载沿用种子指定的分片大小。

HTTP 重试与请求头
~~~~~~~~~~~~~~~~~~~

如果服务器偶尔限流或繁忙，可以让 aria2 等待 5 秒后再试，含首次请求最多尝试 3 次::

    aria2c --retry-wait=5 --max-tries=3 https://example.org/file.iso

* ``retry-wait`` 默认是 ``0``。设为正数时，除上游已有的 502、503，
  还会重试 408、429、507、520、521。504 保留原有行为，等待时间为 0 也可重试。
* 确认 400、403 或 406 只是暂时错误时，可分别设置 ``retry-on-400=true``、
  ``retry-on-403=true`` 或 ``retry-on-406=true``。
  ``retry-on-unknown=true`` 会重试其他未单独处理的 HTTP 错误，也包括上述三项。
  四个开关默认关闭，均要求 ``retry-wait`` 大于 0。401 仍走认证流程，
  404 仍由 ``max-file-not-found`` 控制。
* 发送时连接关闭、客户端 TLS 握手失败，或启动期过后速度降至
  ``lowest-speed-limit`` 及以下时，也可重试。速度下限默认关闭。
  ``max-tries`` 默认是 ``5``，设为 ``0`` 表示无限尝试。每次握手都遵循原有证书校验设置。

**升级提示**　本分支默认不自动发送 ``Want-Digest`` 请求头。
要向服务器请求摘要，在 ``aria2.conf`` 中设置 ``http-want-digest=true``。
已有的 ``no-want-digest-header=true`` 会阻止自动生成，手动指定的
``--header`` 仍然有效。

构建与来源
~~~~~~~~~~~~

发布包使用系统内存分配器。自行编译时可安装 mimalloc 开发库并运行
``./configure --with-mimalloc``。mimalloc、jemalloc、tcmalloc 最多启用一个。
下载增强功能移植自 P3TERX、myfreeer 等贡献者的
`Aria2-Pro-Core 补丁 <https://github.com/antman666/Aria2-Pro-Core/tree/0b43796d97b6e9d01ce173646460d475a29a3f55/patch>`_。
各平台的构建参数见 `打包脚本 <.github/release.sh>`_。

Linux 版由 GitHub Actions 在 Debian 13 中使用发行版维护的静态库构建。
每个发布包附带 ``build-info.json``，记录依赖版本和 ``aria2c`` 的 SHA-256。
Linux 版还记录 Debian 完整修订号、构建镜像和软件包快照。
每周检查只构建并验证候选版本。具体流程见
`Linux 静态发布说明 <doc/linux-static-release-prd.zh-CN.md>`_。

Disclaimer
----------
This program comes with no warranty.
You must use this program at your own risk.

Introduction
------------

aria2 is a utility for downloading files. The supported protocols are
HTTP(S), FTP, SFTP, BitTorrent, and Metalink. aria2 can download a
file from multiple sources/protocols and tries to utilize your maximum
download bandwidth. It supports downloading a file from
HTTP(S)/FTP/SFTP and BitTorrent at the same time, while the data
downloaded from HTTP(S)/FTP/SFTP is uploaded to the BitTorrent
swarm. Using Metalink's chunk checksums, aria2 automatically validates
chunks of data while downloading a file like BitTorrent.

The project page is located at https://aria2.github.io/.

See the `aria2 Online Manual
<https://aria2.github.io/manual/en/html/>`_ (`Russian translation
<https://aria2.github.io/manual/ru/html/>`_, `Portuguese
translation <https://aria2.github.io/manual/pt/html/>`_) to learn
how to use aria2.

This fork adds a tracker-only SOCKS5 proxy, higher connection limits,
smaller pieces and configurable HTTP retries. Automatic ``Want-Digest``
requests are off by default. See the `fork manual <doc/manual-src/en/aria2c.rst>`_
for the new options. For example, to proxy only BitTorrent trackers::

    aria2c --bt-tracker-proxy=socks5://127.0.0.1:7890 example.torrent

Features
--------

Here is a list of features:

* Command-line interface
* Download files through HTTP(S)/FTP/SFTP/BitTorrent
* Segmented downloading
* Metalink version 4 (RFC 5854) support(HTTP/FTP/SFTP/BitTorrent)
* Metalink version 3.0 support(HTTP/FTP/SFTP/BitTorrent)
* Metalink/HTTP (RFC 6249) support
* HTTP/1.1 implementation
* HTTP Proxy support
* HTTP BASIC authentication support
* HTTP Proxy authentication support
* Well-known environment variables for proxy: ``http_proxy``,
  ``https_proxy``, ``ftp_proxy``, ``all_proxy`` and ``no_proxy``
* HTTP gzip, deflate content encoding support
* Verify peer using given trusted CA certificate in HTTPS
* Client certificate authentication in HTTPS
* Chunked transfer encoding support
* Load Cookies from the file using the Firefox3 format, Chromium/Google Chrome
  and the Mozilla/Firefox
  (1.x/2.x)/Netscape format.
* Save Cookies in the Mozilla/Firefox (1.x/2.x)/Netscape format.
* Custom HTTP Header support
* Persistent Connections support
* FTP/SFTP through HTTP Proxy
* Download/Upload speed throttling
* BitTorrent extensions: Fast extension, DHT, PEX, MSE/PSE,
  Multi-Tracker, UDP tracker
* BitTorrent `WEB-Seeding <http://getright.com/seedtorrent.html>`_.
  aria2 requests chunk more than piece size to reduce the request
  overhead. It also supports pipelined requests with piece size.
* BitTorrent Local Peer Discovery
* Rename/change the directory structure of BitTorrent downloads
  completely
* JSON-RPC (over HTTP and WebSocket)/XML-RPC interface
* Run as a daemon process
* Selective download in multi-file torrent/Metalink
* Native BitTorrent size filtering with ``--bt-min-file-size=100MB``
* Optional immediate cleanup of deselected BitTorrent files with
  ``--bt-remove-unselected-file-immediately=true``. See the
  `file selection requirements (Chinese) <doc/bt-file-selection-prd.zh-CN.md>`_.
* Chunk checksum validation in Metalink
* Can disable segmented downloading in Metalink
* Netrc support
* Configuration file support
* Download URIs found in a text file or stdin and the destination
  directory and output file name can be specified optionally
* Parameterized URI support
* IPv6 support with Happy Eyeballs
* Disk cache to reduce disk activity


Upstream versioning and release schedule
-----------------------------------------

We use 3 numbers for the aria2 version: MAJOR.MINOR.PATCH.  We will ship
MINOR updates on the 15th of every month.  We may skip a release if we have
had no changes since the last release.  The feature and documentation
freeze happens 10 days before the release day (the 5th day of the month)
for translation teams.  We will raise an issue about the upcoming
release around that day.

We may release PATCH releases between regular releases if we have
security issues.

The MAJOR version will stay at 1 for the time being.

How to get source code
----------------------

To get this fork with the tracker proxy and download enhancements, run::

    $ git clone https://github.com/SuperNG6/aria2.git

This will create an aria2 directory in your current directory and source
files are stored there.

Dependency
----------


======================== ========================================
features                  dependency
======================== ========================================
HTTPS                    OSX or GnuTLS or OpenSSL or Windows
SFTP                     libssh2
BitTorrent               None. Optional: libnettle+libgmp or libgcrypt
                         or OpenSSL (see note)
Metalink                 libxml2 or Expat.
Checksum                 None. Optional: OSX or libnettle or libgcrypt
                         or OpenSSL or Windows (see note)
gzip, deflate in HTTP    zlib
Async DNS                C-Ares
Firefox3/Chromium cookie libsqlite3
XML-RPC                  libxml2 or Expat.
JSON-RPC over WebSocket  libnettle or libgcrypt or OpenSSL
======================== ========================================


.. note::

  libxml2 has precedence over Expat if both libraries are installed.
  If you prefer Expat, run configure with ``--without-libxml2``.

.. note::

  On Apple OSX, OS-level SSL/TLS support will be preferred. Hence
  neither GnuTLS nor OpenSSL is required on that platform. If you'd
  like to disable this behavior, run configure with
  ``--without-appletls``.

  GnuTLS has precedence over OpenSSL if both libraries are installed.
  If you prefer OpenSSL, run configure with ``--without-gnutls``
  ``--with-openssl``.

  On Windows, there is SSL implementation available that is based on
  the native Windows SSL capabilities (Schannel) and it will be
  preferred.  Hence neither GnuTLS nor OpenSSL is required on that
  platform.  If you'd like to disable this behavior, run configure
  with ``--without-wintls``.

.. note::

  On Apple OSX, the OS-level checksum support will be preferred,
  unless aria2 is configured with ``--without-appletls``.

  libnettle has precedence over libgcrypt if both libraries are
  installed.  If you prefer libgcrypt, run configure with
  ``--without-libnettle --with-libgcrypt``. If OpenSSL is selected over
  GnuTLS, neither libnettle nor libgcrypt will be used.

  If none of the optional dependencies are installed, an internal
  implementation that only supports md5 and sha1 will be used.

  On Windows, there is SSL implementation available that is based on
  the native Windows capabilities and it will be preferred, unless
  aria2 is configured with ``--without-wintls``.

A user can have one of the following configurations for SSL and crypto
libraries:

* OpenSSL
* GnuTLS + libgcrypt
* GnuTLS + libnettle
* Apple TLS (OSX only)
* Windows TLS (Windows only)

You can disable BitTorrent and Metalink support by providing
``--disable-bittorrent`` and ``--disable-metalink`` to the configure
script respectively.

To enable async DNS support, you need c-ares.

* c-ares: http://c-ares.haxx.se/

How to build
------------

aria2 is primarily written in C++. Initially, it was written based on
C++98/C++03 standard features. We are now migrating aria2 to the C++11
standard. The current source code requires a C++11 aware compiler. For
well-known compilers, such as g++ and clang, the ``-std=c++11`` or
``-std=c++0x`` flag must be supported.

To build aria2 from the source package, you need the following
development packages (package name may vary depending on the
distribution you use):

* libgnutls-dev    (Required for HTTPS, BitTorrent, Checksum support)
* nettle-dev       (Required for BitTorrent, Checksum support)
* libgmp-dev       (Required for BitTorrent)
* libssh2-1-dev    (Required for SFTP support)
* libc-ares-dev    (Required for async DNS support)
* libxml2-dev      (Required for Metalink support)
* zlib1g-dev       (Required for gzip, deflate decoding support in HTTP)
* libsqlite3-dev   (Required for Firefox3/Chromium cookie support)
* pkg-config       (Required to detect installed libraries)

You can use libgcrypt-dev instead of nettle-dev and libgmp-dev:

* libgpg-error-dev (Required for BitTorrent, Checksum support)
* libgcrypt-dev    (Required for BitTorrent, Checksum support)

You can use libssl-dev instead of
libgnutls-dev, nettle-dev, libgmp-dev, libgpg-error-dev and libgcrypt-dev:

* libssl-dev       (Required for HTTPS, BitTorrent, Checksum support)

You can use libexpat1-dev instead of libxml2-dev:

* libexpat1-dev    (Required for Metalink support)

On Fedora you need the following packages: gcc, gcc-c++, kernel-devel,
libgcrypt-devel, libxml2-devel, openssl-devel, gettext-devel, cppunit

If you downloaded source code from a git repository, you have to install
the following packages to get autoconf macros:

* libxml2-dev
* libcppunit-dev
* autoconf
* automake
* autotools-dev
* autopoint
* libtool

And run the following command to generate configure script and other files
necessary to build the program::

    $ autoreconf -i

Also, you need `Sphinx <http://sphinx-doc.org/>`_ to build the man page.

If you are building aria2 for Mac OS X, take a look at
the makerelease-osx.mk GNU Make makefile.

The quickest way to build aria2 is first to run configure script::

    $ ./configure

To build statically linked aria2, use ``ARIA2_STATIC=yes``
command-line option::

    $ ./configure ARIA2_STATIC=yes

To use mimalloc, install its development library and configure with
``--with-mimalloc``. Select at most one of ``--with-mimalloc``,
``--with-jemalloc`` and ``--with-tcmalloc``. The system allocator remains
the default.

With ``ARIA2_STATIC=yes`` and OpenSSL 3, the BitTorrent implementation
uses aria2's built-in ARC4 support. This avoids loading the system's
OpenSSL legacy module into a statically linked executable.

After configuration is done, run ``make`` to compile the program::

    $ make

See `Cross-compiling Windows binary`_ to create a Windows binary.
See `Cross-compiling Android binary`_ to create an Android binary.

The configure script checks available libraries and enables as many
features as possible except for experimental features not enabled by
default.

Since 1.1.0, aria2 checks the certificate of HTTPS servers by default.
If you build with OpenSSL or the recent version of GnuTLS which has
``gnutls_certificate_set_x509_system_trust()`` function and the
library is properly configured to locate the system-wide CA
certificates store, aria2 will automatically load those certificates
at the startup. If it is not the case, I recommend supplying the path
to the CA bundle file. For example, in Debian the path to CA bundle
file is '/etc/ssl/certs/ca-certificates.crt' (in ca-certificates
package). This may vary depending on your distribution. You can give
it to configure script using ``--with-ca-bundle option``::

    $ ./configure --with-ca-bundle='/etc/ssl/certs/ca-certificates.crt'
    $ make

Without ``--with-ca-bundle`` option, you will encounter the error when
accessing HTTPS servers because the certificate cannot be verified
without the CA bundle. In such a case, you can specify the CA bundle file
using aria2's ``--ca-certificate`` option.  If you don't have the CA bundle
file installed, then the last resort is to disable the certificate
validation using ``--check-certificate=false``.

Using the native OSX (AppleTLS) and/or Windows (WinTLS) implementation
will automatically use the system certificate store, so
``--with-ca-bundle`` is not necessary and will be ignored when using
these implementations.

By default, the bash_completion file named ``aria2c`` is installed to
the directory ``$prefix/share/doc/aria2/bash_completion``.  To change
the install directory of the file, use ``--with-bashcompletiondir``
option.

After a ``make``, the executable is located at ``src/aria2c``.

aria2 uses CppUnit for automated unit testing. To run the unit test::

    $ make check

Cross-compiling Windows binary
------------------------------

In this section, we describe how to build a Windows binary using a
mingw-w64 (http://mingw-w64.org/doku.php) cross-compiler on Debian
Linux. The MinGW (http://www.mingw.org/) may not be able to build
aria2.

The easiest way to build Windows binary is using Dockerfile.mingw.  See
Dockerfile.mingw how to build a binary.  If you cannot use Dockerfile,
then continue to read the following paragraphs.

Basically, after compiling and installing depended libraries, you can
do cross-compile just passing appropriate ``--host`` option and
specifying ``CPPFLAGS``, ``LDFLAGS``, and ``PKG_CONFIG_LIBDIR``
variables to configure. For convenience and to lower our own
development cost, we provide an easier way to configure the build
settings.

``mingw-config`` script is a configure script wrapper for mingw-w64.
We use it to create official Windows build.  This script assumes
the following libraries have been built for cross-compile:

* c-ares
* expat
* sqlite3
* zlib
* libssh2
* cppunit

Some environment variables can be adjusted to change build settings:

``HOST``
  cross-compile to build programs to run on ``HOST``. It defaults to
  ``i686-w64-mingw32``. To build a 64bit binary, specify
  ``x86_64-w64-mingw32``.

``PREFIX``
  Prefix to the directory where dependent libraries are installed.  It
  defaults to ``/usr/local/$HOST``. ``-I$PREFIX/include`` will be
  added to ``CPPFLAGS``. ``-L$PREFIX/lib`` will be added to
  ``LDFLAGS``. ``$PREFIX/lib/pkgconfig`` will be set to
  ``PKG_CONFIG_LIBDIR``.

For example, to build a 64bit binary do this::

    $ HOST=x86_64-w64-mingw32 ./mingw-config

If you want libaria2 dll with ``--enable-libaria2``, then don't use
``ARIA2_STATIC=yes`` and prepare the DLL version of external
libraries.

Cross-compiling Android binary
------------------------------

In this section, we describe how to build Android binary using Android
NDK cross-compiler on Debian Linux.

At the time of this writing, Android NDK r21e should compile aria2
without errors.

``android-config`` script is a configure script wrapper for Android
build.  We use it to create an official Android build.  This script
assumes the following libraries have been built for cross-compile:

* c-ares
* openssl
* expat
* zlib
* libssh2

When building the above libraries, make sure that disable shared
library and enable only static library. We are going to link those
libraries statically.

``android-config`` assumes that ``$ANDROID_HOME`` and ``$NDK``
environment variables are defined.

We currently use Android NDK r21e.  ``$NDK`` should point to the
directory to Android NDK.  The build tools will be found under
``$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/``.

All the dependent libraries must be installed under
``$ANDROID_HOME/usr/local``.

After ``android-config``, run ``make`` to compile sources.

Building documentation
----------------------

`Sphinx <http://sphinx-doc.org/>`_ is used to building the
documentation. aria2 man pages will be build when you run ``make`` if
they are not up-to-date.  You can also build an HTML version of the aria2
man page by ``make html``. The HTML version manual is also available
`online <https://aria2.github.io/manual/en/html/>`_ (`Russian
translation <https://aria2.github.io/manual/ru/html/>`_, `Portuguese
translation <https://aria2.github.io/manual/pt/html/>`_).

BitTorrent
-----------

About file names
~~~~~~~~~~~~~~~~
The file name of the downloaded file is determined as follows:

single-file mode
    If "name" key is present in .torrent file, the file name is the value
    of "name" key. Otherwise, the file name is the base name of .torrent
    file appended by ".file". For example, .torrent file is
    "test.torrent", then file name is "test.torrent.file".  The
    directory to store the downloaded file can be specified by -d
    option.

multi-file mode
    The complete directory/file structure mentioned in .torrent file
    is created.  The directory to store the top directory of
    downloaded files can be specified by -d option.

Before download starts, a complete directory structure is created if
needed. By default, aria2 opens at most 100 files mentioned in
.torrent file, and directly writes to and reads from these files.
The number of files to open simultaneously can be controlled by
``--bt-max-open-files`` option.

DHT
~~~

aria2 supports mainline compatible DHT. By default, the routing table
for IPv4 DHT is saved to ``$XDG_CACHE_HOME/aria2/dht.dat`` and the
routing table for IPv6 DHT is saved to
``$XDG_CACHE_HOME/aria2/dht6.dat`` unless files exist at
``$HOME/.aria2/dht.dat`` or ``$HOME/.aria2/dht6.dat``. aria2 uses the
same port number to listen on for both IPv4 and IPv6 DHT.

UDP tracker
~~~~~~~~~~~

Direct UDP tracker requests share the IPv4 DHT socket and require IPv4
DHT to be enabled. Use ``--dht-listen-port`` to change its port.
With ``--bt-tracker-proxy`` set and ``--bt-tracker-proxy-udp=true``,
UDP trackers use a dedicated SOCKS5 relay even when DHT is disabled.

Other things should be noted
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* ``-o`` option is used to change the file name of .torrent file itself,
  not a file name of a file in .torrent file. For this purpose, use
  ``--index-out`` option instead.
* The port numbers that aria2 uses by default are 6881-6999 for TCP
  and UDP.
* aria2 doesn't configure port-forwarding automatically. Please
  configure your router or firewall manually.
* The maximum number of peers is 55. This limit may be exceeded when
  the download rate is low. This download rate can be adjusted using
  ``--bt-request-peer-speed-limit`` option.
* As of release 0.10.0, aria2 stops sending request messages after
  selective download completes.

Metalink
--------

The current implementation supports HTTP(S)/FTP/SFTP/BitTorrent.  The
other P2P protocols are ignored. Both Metalink4 (RFC 5854) and
Metalink version 3.0 documents are supported.

For checksum verification, md5, sha-1, sha-224, sha-256, sha-384, and
sha-512 are supported. If multiple hash algorithms are provided, aria2
uses a stronger one. If whole file checksum verification fails, aria2
doesn't retry the download and just exits with a non-zero return code.

The supported user preferences are version, language, location,
protocol, and os.

If chunk checksums are provided in the Metalink file, aria2 automatically
validates chunks of data during download. This behavior can be turned
off by a command-line option.

If a signature is included in a Metalink file, aria2 saves it as a file
after the completion of the download.  The file name is download
file name + ".sig". If the same file already exists, the signature file is
not saved.

In Metalink4, a multi-file torrent could appear in metalink:metaurl
element.  Since aria2 cannot download 2 same torrents at the same
time, aria2 groups files in metalink:file element which has the same
BitTorrent metaurl, and downloads them from a single BitTorrent swarm.
This is a basically multi-file torrent download with file selection, so
the adjacent files which are not in Metalink document but share the same
piece with the selected file are also created.

If relative URI is specified in metalink:url or metalink:metaurl
element, aria2 uses the URI of Metalink file as base URI to resolve
the relative URI. If relative URI is found in the Metalink file which is
read from the local disk, aria2 uses the value of ``--metalink-base-uri``
option as base URI. If this option is not specified, the relative URI
will be ignored.

Metalink/HTTP
-------------

The current implementation only uses rel=duplicate links.  aria2
understands Digest header fields and check whether it matches the
digest value from other sources. If it differs, drop the connection.
aria2 also uses this digest value to perform checksum verification
after the download is finished. aria2 recognizes geo value. To tell aria2
which location you prefer, you can use ``--metalink-location`` option.

netrc
-----

netrc support is enabled by default for HTTP(S)/FTP/SFTP.  To disable
netrc support, specify -n command-line option.  Your .netrc file
should have correct permissions(600).

WebSocket
---------

The WebSocket server embedded in aria2 implements the specification
defined in RFC 6455. The supported protocol version is 13.

libaria2
--------

The libaria2 is a C++ library that offers aria2 functionality to the
client code. Currently, libaria2 is not built by default. To enable
libaria2, use ``--enable-libaria2`` configure option.  By default,
only the shared library is built. To build a static library, use
``--enable-static`` configure option as well. See libaria2
documentation to know how to use API.

References
----------

* `aria2 Online Manual <https://aria2.github.io/manual/en/html/>`_
* https://aria2.github.io/
* `RFC 959 FILE TRANSFER PROTOCOL (FTP) <http://tools.ietf.org/html/rfc959>`_
* `RFC 1738 Uniform Resource Locators (URL) <http://tools.ietf.org/html/rfc1738>`_
* `RFC 2428 FTP Extensions for IPv6 and NATs <http://tools.ietf.org/html/rfc2428>`_
* `RFC 2616 Hypertext Transfer Protocol -- HTTP/1.1 <http://tools.ietf.org/html/rfc2616>`_
* `RFC 3659 Extensions to FTP <http://tools.ietf.org/html/rfc3659>`_
* `RFC 3986 Uniform Resource Identifier (URI): Generic Syntax <http://tools.ietf.org/html/rfc3986>`_
* `RFC 4038 Application Aspects of IPv6 Transition <http://tools.ietf.org/html/rfc4038>`_
* `RFC 5854 The Metalink Download Description Format <http://tools.ietf.org/html/rfc5854>`_
* `RFC 6249 Metalink/HTTP: Mirrors and Hashes <http://tools.ietf.org/html/rfc6249>`_
* `RFC 6265 HTTP State Management Mechanism <http://tools.ietf.org/html/rfc6265>`_
* `RFC 6266 Use of the Content-Disposition Header Field in the Hypertext Transfer Protocol (HTTP) <http://tools.ietf.org/html/rfc6266>`_
* `RFC 6455 The WebSocket Protocol <http://tools.ietf.org/html/rfc6455>`_
* `RFC 6555 Happy Eyeballs: Success with Dual-Stack Hosts <http://tools.ietf.org/html/rfc6555>`_

* `The BitTorrent Protocol Specification <http://www.bittorrent.org/beps/bep_0003.html>`_
* `BitTorrent: DHT Protocol <http://www.bittorrent.org/beps/bep_0005.html>`_
* `BitTorrent: Fast Extension <http://www.bittorrent.org/beps/bep_0006.html>`_
* `BitTorrent: IPv6 Tracker Extension <http://www.bittorrent.org/beps/bep_0007.html>`_
* `BitTorrent: Extension for Peers to Send Metadata Files <http://www.bittorrent.org/beps/bep_0009.html>`_
* `BitTorrent: Extension Protocol <http://www.bittorrent.org/beps/bep_0010.html>`_
* `BitTorrent: Multitracker Metadata Extension <http://www.bittorrent.org/beps/bep_0012.html>`_
* `BitTorrent: UDP Tracker Protocol for BitTorrent <http://www.bittorrent.org/beps/bep_0015.html>`_
  and `BitTorrent udp-tracker protocol specification <http://www.rasterbar.com/products/libtorrent/udp_tracker_protocol.html>`_.
* `BitTorrent: WebSeed - HTTP/FTP Seeding (GetRight style) <http://www.bittorrent.org/beps/bep_0019.html>`_
* `BitTorrent: Private Torrents <http://www.bittorrent.org/beps/bep_0027.html>`_
* `BitTorrent: BitTorrent DHT Extensions for IPv6 <http://www.bittorrent.org/beps/bep_0032.html>`_
* `BitTorrent: Message Stream Encryption <http://wiki.vuze.com/w/Message_Stream_Encryption>`_
* `Kademlia: A Peer-to-peer Information System Based on the  XOR Metric <https://pdos.csail.mit.edu/~petar/papers/maymounkov-kademlia-lncs.pdf>`_
