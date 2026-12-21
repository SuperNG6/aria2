"""Compare each tested Linux archive with the latest published package."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess

from release_info import read_manifest


def previous(repo, filename, target):
    releases = json.loads(subprocess.check_output([
        "gh", "release", "list", "-R", repo, "--json", "isLatest,tagName",
    ]))
    tag = next((r["tagName"] for r in releases if r["isLatest"]), None)
    if not tag:
        return "首次构建", {}
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+-superng6\.[0-9]+", tag):
        return "无可比较的正式版", {}

    # The last release before manifests were added. All five Linux builds
    # used the same Debian package revisions, as recorded in their logs.
    old = json.loads((Path(__file__).parent / "linux" / "baseline.json").read_text())
    if repo == old["repository"] and tag == old["tag"]:
        return f"[{tag} 构建日志]({old['source']})", old["packages"]

    release = json.loads(subprocess.check_output([
        "gh", "api", f"repos/{repo}/releases/tags/{tag}",
    ]))
    asset = next(a for a in release["assets"] if a["name"] == filename)
    archive = subprocess.check_output([
        "gh", "release", "download", tag, "-R", repo, "-p", filename, "-O", "-",
    ])
    if asset["digest"] != "sha256:" + hashlib.sha256(archive).hexdigest():
        raise ValueError("Release asset SHA-256 mismatch")
    return tag, read_manifest(io.BytesIO(archive), target)["packages"]


def summary(current, label, old):
    packages = current["packages"]
    print(f"### {current['target']} · Debian 13")
    print(f"\n快照 `{current['snapshot']}`，对照版本 {label}。\n")
    print("| 依赖 | 上次修订号 | 本次修订号 |")
    print("| --- | --- | --- |")
    for name in sorted(old.keys() | packages.keys()):
        before, after = old.get(name, "—"), packages.get(name, "—")
        highlight = "**" if before != after else ""
        print(f"| {name} | `{before}` | {highlight}`{after}`{highlight} |")
    print(f"\n程序 SHA-256 为 `{current['aria2c_sha256']}`。")


def main():
    target = os.environ["TARGET"]
    name = f"aria2-{target}.tar.gz"
    with (Path("dist") / name).open("rb") as archive:
        current = read_manifest(archive, target)
    label, old = previous(os.environ["GITHUB_REPOSITORY"], name, target)
    summary(current, label, old)


if __name__ == "__main__":
    main()
