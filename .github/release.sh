#!/usr/bin/env bash
set -euo pipefail

arch=${TARGET#*-}
jobs=4
args=(--disable-nls --without-gnutls --without-libgcrypt --without-libnettle)
binary=aria2c
strip_tool="strip"
export CXXFLAGS="-O2 -g0"
export CFLAGS="-O2 -g0"

# Pin cross-build dependencies to exact source revisions.
source_tree() {
  local repo=$1 revision=$2 dest=$3
  mkdir -p "$dest"
  curl -fsSL --retry 4 "https://codeload.github.com/$repo/tar.gz/$revision" |
    tar -xz --strip-components=1 -C "$dest"
}

build_dependency() {
  local src=$1
  shift
  cmake -Wno-deprecated -S "$src" -B "$src/build-release" "${toolchain[@]}" \
    -DCMAKE_INSTALL_PREFIX="$prefix" -DCMAKE_INSTALL_LIBDIR=lib \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF "$@"
  cmake --build "$src/build-release" -j "$jobs"
  cmake --install "$src/build-release"
}

case "$TARGET" in
  linux-*)
    if [[ $arch == armv7 ]]; then arch=armhf; fi
    export DEBIAN_FRONTEND=noninteractive
    if [[ $arch != amd64 ]]; then dpkg --add-architecture "$arch"; fi
    apt-get update
    apt-get install -y --no-install-recommends dpkg-dev file
    host=$(dpkg-architecture -a"$arch" -qDEB_HOST_GNU_TYPE)
    compiler=g++-$host
    if [[ $arch == amd64 ]]; then compiler=g++; fi
    apt-get install -y --no-install-recommends build-essential "$compiler" \
      autoconf automake libtool autopoint gettext pkg-config ca-certificates \
      "libgpg-error-dev:$arch" "libzstd-dev:$arch" \
      python3 openssl "libssl-dev:$arch" "libc-ares-dev:$arch" "zlib1g-dev:$arch" \
      "libexpat1-dev:$arch" "libsqlite3-dev:$arch" "libssh2-1-dev:$arch"
    multiarch=$(dpkg-architecture -a"$arch" -qDEB_HOST_MULTIARCH)
    export PKG_CONFIG_LIBDIR="/usr/lib/$multiarch/pkgconfig"
    export ARIA2_STATIC=yes
    strip_tool=$host-strip
    args+=(--build=x86_64-linux-gnu --host="$host" --with-openssl --with-libexpat
      --with-libcares --with-libz --with-sqlite3 --with-libssh2 --without-libxml2
      --with-ca-bundle=/etc/ssl/certs/ca-certificates.crt)
    ;;
  macos-*)
    brew install autoconf automake libtool gettext pkgconf
    gettext_prefix=$(brew --prefix gettext)
    sdk=$(xcrun --show-sdk-path)
    export PATH="$gettext_prefix/bin:$PATH"
    export MACOSX_DEPLOYMENT_TARGET=12.0
    export CC="clang -arch $arch" CXX="clang++ -arch $arch"
    export PKG_CONFIG_LIBDIR="$sdk/usr/lib/pkgconfig"
    export LIBXML2_CFLAGS="-I$sdk/usr/include/libxml2"
    export LIBXML2_LIBS="-lxml2" ZLIB_LIBS="-lz" ZLIB_CFLAGS="-I/usr/include"
    export SQLITE3_LIBS="-lsqlite3" SQLITE3_CFLAGS="-I/usr/include"
    args+=(--build=aarch64-apple-darwin --host="$arch-apple-darwin"
      --with-appletls --without-openssl --without-libssh2 --without-libgmp
      --without-libcares --with-libxml2 --with-libz --with-sqlite3)
    ;;
  windows-*|android-*)
    sudo apt-get update
    sudo apt-get install -y autoconf automake libtool autopoint gettext pkg-config cmake
    prefix="$PWD/deps-release"
    export PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig"
    export CPPFLAGS="-I$prefix/include" LDFLAGS="-L$prefix/lib"
    args+=(--build=x86_64-linux-gnu --without-sqlite3 --without-libxml2
      --without-libssh2 --with-libexpat --with-libcares --with-libz)
    if [[ $TARGET == windows-* ]]; then
      sudo apt-get install -y "g++-mingw-w64-${arch//_/-}-posix"
      host=$arch-w64-mingw32
      export CC=$host-gcc-posix CXX=$host-g++-posix ARIA2_STATIC=yes
      binary=aria2c.exe
      strip_tool=$host-strip
      toolchain=(-DCMAKE_SYSTEM_NAME=Windows -DCMAKE_C_COMPILER="$CC")
      args+=(--with-wintls --without-openssl --without-libgmp)
      # zlib 1.3.2
      source_tree madler/zlib da607da739fa6047df13e66a2af6b8bec7c2a498 zlib-src
      build_dependency zlib-src -DZLIB_BUILD_EXAMPLES=OFF -DZLIB_BUILD_SHARED=OFF
      export ZLIB_CFLAGS="-I$prefix/include" ZLIB_LIBS="$prefix/lib/libzs.a"
    else
      case "$arch" in
        arm64) host=aarch64-linux-android; abi=arm64-v8a; ssl=android-arm64 ;;
        armv7) host=armv7a-linux-androideabi; abi=armeabi-v7a; ssl=android-arm ;;
        x86_64) host=x86_64-linux-android; abi=x86_64; ssl=android-x86_64 ;;
        x86) host=i686-linux-android; abi=x86; ssl=android-x86 ;;
      esac
      export PATH="$ANDROID_NDK_HOME/toolchains/llvm/prebuilt/linux-x86_64/bin:$PATH"
      # OpenSSL 3.5.10
      source_tree openssl/openssl 938b2b47eb2a7c2d12fd0f23aa14b560249883ca ssl-src
      (cd ssl-src
       unset CPPFLAGS LDFLAGS CFLAGS CXXFLAGS
       ./Configure "$ssl" -D__ANDROID_API__=29 no-shared no-tests no-module \
         --prefix="$prefix" --libdir=lib
       make -s -j"$jobs" build_libs
       make -s install_dev)
      export CC=${host}29-clang CXX=${host}29-clang++ AR=llvm-ar RANLIB=llvm-ranlib
      export STRIP=llvm-strip LDFLAGS="$LDFLAGS -static-libstdc++ -pie"
      export ZLIB_CFLAGS="-I$prefix/include" ZLIB_LIBS="-lz"
      strip_tool=llvm-strip
      toolchain=(-DCMAKE_TOOLCHAIN_FILE="$ANDROID_NDK_HOME/build/cmake/android.toolchain.cmake"
        -DANDROID_ABI="$abi" -DANDROID_PLATFORM=android-29)
      args+=(--with-openssl)
    fi
    args+=(--host="$host")
    # Expat 2.11.0 and c-ares 1.34.9
    source_tree libexpat/libexpat bbdb35e85b68284cb20ad8876c56e9b80175babb expat-src
    build_dependency expat-src/expat -DEXPAT_SHARED_LIBS=OFF -DEXPAT_BUILD_TOOLS=OFF \
      -DEXPAT_BUILD_TESTS=OFF -DEXPAT_BUILD_EXAMPLES=OFF
    source_tree c-ares/c-ares bc91829cce983a35ec01f5dbc05465858a3df469 cares-src
    build_dependency cares-src -DCARES_STATIC=ON -DCARES_SHARED=OFF -DCARES_BUILD_TOOLS=OFF
    ;;
  *) exit 1 ;;
esac

autoreconf -fi
mkdir build
cd build
../configure "${args[@]}"
make -j"$jobs" V=0
"$strip_tool" "src/$binary"
file "src/$binary"
if [[ $TARGET == linux-* ]]; then
  if readelf -d src/aria2c | grep NEEDED; then exit 1; fi
elif [[ $TARGET == android-* ]]; then
  llvm-readelf -d src/aria2c | grep NEEDED
elif [[ $TARGET == windows-* ]]; then
  "$host-objdump" -p src/aria2c.exe | grep 'DLL Name'
fi
if [[ $TARGET == linux-amd64 ]]; then
  # 模拟没有安装 OpenSSL 插件的目标系统，避免静态版意外依赖构建机。
  export OPENSSL_MODULES="$PWD/no-openssl-modules"
  src/aria2c --no-conf --version
  ARIA2C="$PWD/src/aria2c" python3 -B ../test/bt_file_selection_test.py -v
  ARIA2C="$PWD/src/aria2c" python3 -B ../test/download_options_test.py
  ARIA2C="$PWD/src/aria2c" python3 -B ../test/tracker_proxy_test.py
elif [[ $TARGET == macos-* ]]; then
  lipo src/aria2c -verify_arch "$arch"
  otool -L src/aria2c
  codesign --force --sign - src/aria2c
  if [[ $arch == "$(uname -m)" ]]; then src/aria2c --no-conf --version; fi
fi
cd ..
mkdir dist package
cp "build/src/$binary" COPYING LICENSE.OpenSSL package/
case "$TARGET" in
  linux-*)
    for dep in libgpg-error-dev libzstd-dev libssl-dev libc-ares-dev zlib1g-dev libexpat1-dev libsqlite3-dev libssh2-1-dev libc6-dev; do
      cp "/usr/share/doc/$dep/copyright" "package/LICENSE.$dep"
    done
    ;;
  android-*|windows-*)
    cp cares-src/LICENSE.md package/LICENSE.c-ares
    cp expat-src/expat/COPYING package/LICENSE.expat
    if [[ $TARGET == android-* ]]; then
      cp ssl-src/LICENSE.txt package/LICENSE.openssl-library
    else
      cp zlib-src/LICENSE package/LICENSE.zlib
    fi
    ;;
esac
sed -n '/^\.\. option:: --bt-tracker-proxy=/,/^\.\. option:: --bt-tracker-timeout=/p' \
  doc/manual-src/en/aria2c.rst | sed '$d' >package/tracker.txt
if [[ $TARGET == windows-* ]]; then
  zip -j "dist/aria2-$TARGET.zip" package/*
else
  tar -czf "dist/aria2-$TARGET.tar.gz" -C package .
fi
