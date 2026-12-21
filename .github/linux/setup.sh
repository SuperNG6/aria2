# shellcheck shell=bash
# Sourced by release.sh inside a clean Debian 13 container.
# Use one signed snapshot for the whole matrix, including security updates.
: "${arch:?target Debian architecture required}"
[[ $DEBIAN_SNAPSHOT =~ ^[0-9]{8}T000000Z$ ]]
export DEBIAN_FRONTEND=noninteractive LC_ALL=C
if [[ $arch != amd64 ]]; then dpkg --add-architecture "$arch"; fi
cat >/etc/apt/sources.list <<SOURCES
deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/$DEBIAN_SNAPSHOT/ trixie main
deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/$DEBIAN_SNAPSHOT/ trixie-updates main
deb [check-valid-until=no] http://snapshot.debian.org/archive/debian-security/$DEBIAN_SNAPSHOT/ trixie-security main
SOURCES
mv /etc/apt/sources.list.d/debian.sources /debian.sources.orig
apt-get -o Acquire::Retries=4 -o APT::Update::Error-Mode=any update
apt-get -o Acquire::Retries=4 install -y --no-install-recommends dpkg-dev file
host=$(dpkg-architecture -a"$arch" -qDEB_HOST_GNU_TYPE)
compiler=g++-$host
if [[ $arch == amd64 ]]; then compiler=g++; fi
apt-get -o Acquire::Retries=4 install -y --no-install-recommends \
  build-essential "$compiler" ccache qemu-user autoconf automake libtool autopoint \
  gettext pkg-config ca-certificates python3 openssl openssh-server \
  "libgpg-error-dev:$arch" "libzstd-dev:$arch" "libssl-dev:$arch" \
  "libc-ares-dev:$arch" "zlib1g-dev:$arch" "libexpat1-dev:$arch" \
  "libsqlite3-dev:$arch" "libssh2-1-dev:$arch"
export CC="ccache $host-gcc" CXX="ccache $host-g++"
export CCACHE_COMPILERCHECK=content CCACHE_MAXSIZE=300M
# Keep cache configuration outside the restored directory.
export CCACHE_CONFIGPATH=/etc/ccache.conf
ccache --zero-stats
