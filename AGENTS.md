# Repository Guidelines

## Project Structure & Module Organization

- `src/` contains the C++ implementation. Start at `main.cc` for CLI startup, `DownloadEngine.cc` for event scheduling, and `RequestGroup.cc` for download lifecycles. Keep network operations nonblocking within the event loop.
- `src/includes/aria2/aria2.h` defines the public libaria2 API. Register new implementation files in `src/Makefile.am`.
- `test/` contains CppUnit suites, fixtures, and Python integration tests. `examples/` contains sample clients. User manuals live in `doc/manual-src/`, translations in `po/`, and bundled dependencies in `deps/`.

## Build, Test, and Development Commands

Install a C++11-capable compiler, Autotools, gettext, pkg-config, and CppUnit. See `README.rst` for platform dependencies. From the repository root, use an out-of-tree build.

```sh
autoreconf -i
mkdir -p build
(cd build && ../configure)
make -C build -j4
build/src/aria2c --no-conf --version
make -C build check
```

`autoreconf` generates build scripts. Inspect the configure summary for optional features. The version command verifies the local binary without loading personal settings. Confirm that `make check` actually runs CppUnit.

## Coding Style & Naming Conventions

Follow `.clang-format` with two-space indentation, no tabs, and an 80-column limit. Format changed C++ code with `clang-format`. Pair class files such as `Socks5Session.h` and `Socks5Session.cc`. Use PascalCase for classes, lowerCamelCase for methods, and trailing underscores for private data members.

## Testing Guidelines

Name CppUnit suites `<ClassName>Test.cc` and register them in `test/Makefile.am`. Cover successful operations, failures, and unchanged default behavior. For tracker or proxy changes, run the loopback suite separately with Python 3 and the OpenSSL CLI.

```sh
ARIA2C="$PWD/build/src/aria2c" python3 -B test/tracker_proxy_test.py
```

Verify that tracker requests never silently fall back to direct connections and that Peer traffic stays direct. Keep credentials out of logs and RPC responses.

## Commit & Pull Request Guidelines

Use short imperative subjects. History includes subsystem prefixes such as `gnutls:` and scoped messages such as `feat(bt): support tracker-only SOCKS5 proxy`. Keep commits focused.

Target `SuperNG6/aria2` on `master`. Describe the behavior change, link relevant issues, and list build options and test results. Update CLI help and the manual when options change. Reserve `upstream` for syncing official aria2 changes.
