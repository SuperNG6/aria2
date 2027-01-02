"""Build per-archive metadata and render dependency tables for a release."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import zipfile

PLATFORMS = {
    "linux": ("amd64", "i386", "arm64", "armv7", "riscv64"),
    "windows": ("x86_64", "i686"),
    "macos": ("arm64", "x86_64"),
    "android": ("arm64", "armv7", "x86_64", "x86"),
}


def matrix(linux_only):
    result = {"target": []}
    for platform, arches in PLATFORMS.items():
        if linux_only and platform != "linux":
            continue
        for arch in arches:
            target = f"{platform}-{arch}"
            if platform == "macos":
                result.setdefault("include", []).append(
                    {"target": target, "runner": "macos-15"})
            else:
                result["target"].append(target)
    return result


def macro(path, name):
    match = re.search(rf'^#\s*define\s+{name}\s+"?([\d.]+)"?\s*$',
                      Path(path).read_text(), re.M)
    if not match:
        raise ValueError(f"Missing {name} in {path}")
    return match[1]


def embedded_versions(platform):
    """Read pinned cross-build headers. System libraries vary by device."""
    if platform == "macos":
        return {}
    versions = {
        "expat": ".".join(macro("expat-src/expat/lib/expat.h", f"XML_{part}_VERSION")
                          for part in ("MAJOR", "MINOR", "MICRO")),
        "c-ares": macro("cares-src/include/ares_version.h", "ARES_VERSION_STR"),
    }
    if platform == "windows":
        versions["zlib"] = macro("zlib-src/zlib.h", "ZLIB_VERSION")
    else:
        versions["openssl"] = macro("ssl-src/include/openssl/opensslv.h", "OPENSSL_VERSION_STR")
    return versions


def write_manifest(binary):
    target = os.environ["TARGET"]
    platform = target.split("-")[0]
    info = {
        "target": target,
        "commit": os.environ["GITHUB_SHA"],
        "aria2c_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
    }
    if platform == "linux":
        from linux.verify import linux_info
        info.update(linux_info(binary.resolve(), target))
    else:
        info["libraries"] = embedded_versions(platform)
    if "#define ENABLE_WEBSOCKET 1" not in Path("build/config.h").read_text():
        raise ValueError("WebSocket support required")
    info["libraries"]["wslay"] = macro(
        "build/deps/wslay/lib/includes/wslay/wslayver.h", "WSLAY_VERSION")
    Path("package/build-info.json").write_text(json.dumps(info, indent=2) + "\n")


def read_manifest(blob, target):
    """Read just the manifest and executable. Never unpack or run an old release."""
    if target.startswith("windows-"):
        with zipfile.ZipFile(blob) as archive:
            info = json.loads(archive.read("build-info.json"))
            binary = archive.read("aria2c.exe")
    else:
        with tarfile.open(fileobj=blob, mode="r:gz") as archive:
            def read(name, limit):
                entry = archive.getmember("./" + name)
                if not entry.isfile() or entry.size > limit:
                    raise ValueError(f"Invalid archive member: {name}")
                return archive.extractfile(entry).read()
            info = json.loads(read("build-info.json", 128 * 1024))
            binary = read("aria2c", 128 * 1024 * 1024)
    if info["target"] != target:
        raise ValueError(f"Not a {target} package")
    if hashlib.sha256(binary).hexdigest() != info["aria2c_sha256"]:
        raise ValueError(f"Incorrect aria2c SHA-256 for {target}")
    return info


def collect(directory, commit):
    result = {}
    for platform, arches in PLATFORMS.items():
        suffix = "zip" if platform == "windows" else "tar.gz"
        for arch in arches:
            target = f"{platform}-{arch}"
            with (directory / f"aria2-{target}.{suffix}").open("rb") as blob:
                info = read_manifest(blob, target)
            if info["commit"] != commit:
                raise ValueError(f"Wrong source commit for {target}")
            result[target] = info
    for key in ("base_image", "snapshot"):
        if len({m[key] for t, m in result.items() if t.startswith("linux-")}) != 1:
            raise ValueError(f"Linux builds disagree on {key}")
    return result


def rows(platform, libs):
    return {
        "TLS": {"windows": "系统 WinTLS", "macos": "系统 AppleTLS"}.get(platform)
               or "OpenSSL " + libs["openssl"],
        "XML": "系统 libxml2" if platform == "macos" else "Expat " + libs["expat"],
        "DNS": "系统解析器" if platform == "macos" else "c-ares " + libs["c-ares"],
        "zlib": "系统提供" if platform in ("macos", "android") else libs["zlib"],
        "SQLite": "系统提供" if platform == "macos" else libs.get("sqlite3", "未启用"),
        "libssh2": libs.get("libssh2", "未启用"),
        "wslay": libs["wslay"],
    }


def group_versions(records, field):
    """Keep identical cells short without concealing per-CPU differences."""
    values = {}
    for arch, record in records.items():
        values.setdefault(record[field], []).append(arch)
    if len(values) == 1:
        return next(iter(values))
    return "<br>".join(f"{'/'.join(arches)} {val}" for val, arches in values.items())


def render(infos):
    tables = {}
    for platform, arches in PLATFORMS.items():
        tables[platform] = {a: rows(platform, infos[f"{platform}-{a}"]["libraries"])
                            for a in arches}
    print("<details>\n<summary>各平台依赖版本</summary>\n")
    print("| 组件 | Linux | Windows | macOS | Android |")
    print("| --- | --- | --- | --- | --- |")
    for name in tables["linux"]["amd64"]:
        cells = [group_versions(table, name) for table in tables.values()]
        print("|", name, "|", " | ".join(cells), "|")
    print("\n系统组件的运行时版本随操作系统变化。\n\n</details>\n")
    print("<details>\n<summary>Linux 五种架构的 Debian 13 构建包完整版本</summary>\n")
    print("| Debian 软件包 | 完整版本（含发行版修订号） |\n| --- | --- |")
    packages = {a: infos[f"linux-{a}"]["packages"] for a in PLATFORMS["linux"]}
    for name in sorted(packages["amd64"]):
        print(f"| {name} | {group_versions(packages, name)} |")
    print(f"\nDebian 软件包快照为 `{infos['linux-amd64']['snapshot']}`。\n\n</details>")


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "matrix":
        print(json.dumps(matrix(os.environ["GITHUB_EVENT_NAME"] == "schedule")))
    elif command == "manifest":
        write_manifest(Path(sys.argv[2]))
    elif command == "notes":
        render(collect(Path(sys.argv[2]), os.environ["GITHUB_SHA"]))
    else:
        raise SystemExit(f"Unknown command {command}")
