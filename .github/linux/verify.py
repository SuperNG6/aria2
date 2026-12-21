"""Check a stripped Linux executable, then create its build manifest."""
import hashlib
import os
from pathlib import Path
import re
import subprocess

ARCH = {
    "amd64": ("ELF64", "Advanced Micro Devices X86-64", None),
    "arm64": ("ELF64", "AArch64", "aarch64"),
    "armv7": ("ELF32", "ARM", "arm"),
    "i386": ("ELF32", "Intel 80386", "i386"),
    "riscv64": ("ELF64", "RISC-V", "riscv64"),
}
FEATURES = {"Async DNS", "BitTorrent", "Firefox3 Cookie", "GZip", "HTTPS",
            "Message Digest", "Metalink", "XML-RPC", "SFTP"}


def run(*args):
    return subprocess.check_output(args, text=True, timeout=60).strip()


def check_elf(binary, target):
    kind, machine, emulator = ARCH[target]
    header = run("readelf", "-hW", binary)
    for label, expected in (("Class", kind), ("Machine", machine)):
        if not re.search(rf"^\s*{label}:\s+{re.escape(expected)}$", header, re.M):
            raise ValueError(f"Wrong {label} for {target}")
    if target == "armv7" and "hard-float ABI" not in header:
        raise ValueError("Expected armhf")
    if "INTERP" in run("readelf", "-lW", binary) or "NEEDED" in run("readelf", "-dW", binary):
        raise ValueError("Not a self-contained ELF")
    return ["qemu-" + emulator] if emulator else []


def static_inputs(link_map):
    # The cross compiler can select a separate sysroot for libc and
    # libstdc++. Report the actual linker inputs, not just installed packages.
    paths = {Path(line[5:]).resolve() for line in link_map.read_text().splitlines()
             if line.startswith("LOAD /") and line.endswith(".a")}
    expected = {"libc.a", "libstdc++.a", "libcrypto.a", "libssl.a", "libexpat.a",
                "libz.a", "libcares.a", "libsqlite3.a", "libssh2.a"}
    missing = expected - {p.name for p in paths}
    if missing:
        raise ValueError(f"Missing static linker inputs: {sorted(missing)}")
    owners = {}
    for line in run("dpkg-query", "-S", *sorted(paths)).splitlines():
        package, path = line.split(": ", 1)
        owners[Path(path)] = package
    versions = {p: run("dpkg-query", "-W", "-f=${Version}", p)
                for p in set(owners.values())}
    return {str(p): {"package": owners[p], "version": versions[owners[p]],
                     "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
            for p in sorted(paths)}


def linux_info(binary, target):
    target = target.removeprefix("linux-")
    cmd = check_elf(binary, target) + [binary, "--no-conf"]
    os.environ["OPENSSL_MODULES"] = "/nonexistent"
    version = run(*cmd, "--version")
    print(version)
    features = next(s.split(": ", 1)[1] for s in version.splitlines()
                    if s.startswith("Enabled Features: "))
    missing = FEATURES - set(features.split(", "))
    if missing:
        raise ValueError(f"Missing features: {missing}")
    for option in ("bt-remove-unselected-file-immediately", "bt-tracker-proxy", "retry-on-403"):
        if "--" + option not in run(*cmd, "--help=" + option):
            raise ValueError(f"Missing {option}")
    arch = "armhf" if target == "armv7" else target
    packages = ["libc6-dev", "libgpg-error-dev", "libzstd-dev", "libssl-dev",
                "libc-ares-dev", "zlib1g-dev", "libexpat1-dev", "libsqlite3-dev",
                "libssh2-1-dev"]
    versions = {}
    for name in packages:
        versions[name] = run("dpkg-query", "-W", "-f=${Version}", f"{name}:{arch}")
    host = run("dpkg-architecture", "-a" + arch, "-qDEB_HOST_GNU_TYPE")
    components = {
        "openssl": "OpenSSL", "libcares": "c-ares", "zlib": "zlib",
        "expat": "expat", "sqlite3": "sqlite3", "libssh2": "libssh2",
    }
    libraries = {}
    for module, name in components.items():
        value = run("pkg-config", "--modversion", module)
        if f"{name}/{value}" not in version.split():
            raise ValueError(f"Expected {name}/{value} in --version")
        libraries[name.lower()] = value
    return {
        "base_image": os.environ["DEBIAN_IMAGE"],
        "snapshot": os.environ["DEBIAN_SNAPSHOT"],
        "compiler": run(host + "-g++", "--version").splitlines()[0],
        "packages": versions,
        "static_inputs": static_inputs(Path("build/aria2c.map")),
        "tools": {name: run("dpkg-query", "-W", "-f=${Version}", name)
                  for name in ("ccache", "qemu-user", "autoconf", "automake", "libtool", "binutils")},
        "libraries": libraries,
        "version_output": version.splitlines(),
    }
