#!/usr/bin/env python3
"""Takes axon-server, desktop, and axon-tui .deb packages from matrix-axon's releases.

  releases.py changed --record published.json
      Print "true" if the packages to publish differ from the record, else
      "false". Reads only GitHub's release list.

  releases.py fetch --pool-dir pool --record out.json
      Download them, check each one, and write the record of what was taken.

  releases.py check-archive --site _site --record out.json
      Fail unless the archive lists exactly the packages in the record and
      the files on disk match the hashes those lists claim.

A package whose name, version, or architecture does not match its release
fails the whole run, so the site keeps serving the last good archive.

GITHUB_TOKEN, if set, is sent to the API only, for its rate limit. Downloads
follow GitHub's redirect without it.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

SOURCE_REPO = "matrix-axon/matrix-axon"
# Pages sites are limited to 1 GB. A release is about 100 MB for both server
# architectures and the desktop package. axon-tui adds about 8 MB per
# architecture when the release has it, so five releases stay under the cap.
KEEP = 5
SERVER_PACKAGE = "axon-server"
DESKTOP_PACKAGE = "axon"
TUI_PACKAGE = "axon-tui"
SERVER_ARCHES = ("amd64", "arm64")
DESKTOP_ARCHES = ("amd64",)
TUI_ARCHES = ("amd64", "arm64")
FILENAME = {
    SERVER_PACKAGE: re.compile(r"^axon-server_(\d+\.\d+\.\d+(?:-\d+)?)_(amd64|arm64)\.deb$"),
    DESKTOP_PACKAGE: re.compile(r"^Axon_(\d+\.\d+\.\d+(?:-\d+)?)_(amd64)\.deb$"),
    TUI_PACKAGE: re.compile(r"^axon-tui_(\d+\.\d+\.\d+(?:-\d+)?)_(amd64|arm64)\.deb$"),
}

API = f"https://api.github.com/repos/{SOURCE_REPO}/releases?per_page=100"
USER_AGENT = "matrix-axon-apt"


class Refused(Exception):
    """Something that must stop a publish."""


def version_of(tag):
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag or "")
    return tuple(int(part) for part in match.groups()) if match else None


def tag_version(tag):
    version = version_of(tag)
    if version is None:
        raise Refused(f"{tag} is not a stable version")
    return "%d.%d.%d" % version


def upstream(version):
    """The upstream part of a Debian version, which is what the git tag names."""
    if ":" in version:
        raise Refused(f"version {version} has an epoch")
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:-\d+)?", version)
    if not match:
        raise Refused(f"version {version} is not X.Y.Z or X.Y.Z-N")
    return match.group(1)


def matching(release, tag, pattern, package, arches, want):
    """Assets of one package whose filename version is this release's version."""
    found = {}
    for asset in release.get("assets") or []:
        if asset.get("state") != "uploaded":
            continue
        match = pattern.fullmatch(asset.get("name") or "")
        if not match or upstream(match.group(1)) != want or match.group(2) not in arches:
            continue
        arch = match.group(2)
        if arch in found:
            raise Refused(f"{tag}: two {package} packages for {arch}")
        found[arch] = asset
    return found


def candidate(release):
    """Packages to publish from one release, or None when it is not eligible.

    axon-server has to be present for both architectures. The desktop package
    and axon-tui are included for each architecture this release has, and a
    release that lacks them still publishes the server.
    """
    tag = release.get("tag_name", "")
    version = version_of(tag)
    if release.get("draft") or release.get("prerelease") or version is None:
        return None
    want = "%d.%d.%d" % version
    server = matching(release, tag, FILENAME[SERVER_PACKAGE], SERVER_PACKAGE, SERVER_ARCHES, want)
    if set(server) != set(SERVER_ARCHES):
        return None
    desktop = matching(release, tag, FILENAME[DESKTOP_PACKAGE], DESKTOP_PACKAGE, DESKTOP_ARCHES, want)
    tui = matching(release, tag, FILENAME[TUI_PACKAGE], TUI_PACKAGE, TUI_ARCHES, want)
    chosen = [(SERVER_PACKAGE, arch, server[arch]) for arch in SERVER_ARCHES]
    chosen.extend((DESKTOP_PACKAGE, arch, desktop[arch]) for arch in DESKTOP_ARCHES if arch in desktop)
    chosen.extend((TUI_PACKAGE, arch, tui[arch]) for arch in TUI_ARCHES if arch in tui)
    return chosen


def select(releases):
    """The newest KEEP eligible releases, newest first."""
    found = []
    for release in releases:
        chosen = candidate(release)
        if chosen is None:
            continue
        found.append((version_of(release["tag_name"]), release["tag_name"], chosen))
    found.sort(key=lambda item: item[0], reverse=True)
    return [(tag, assets) for _, tag, assets in found[:KEEP]]


def listed(selected):
    return [
        {
            "tag": tag,
            "package": package,
            "arch": arch,
            "assetId": asset["id"],
            "assetUpdated": asset["updated_at"],
        }
        for tag, assets in selected
        for package, arch, asset in assets
    ]


def identity(entries):
    """What has to differ for there to be something new to publish."""
    return [
        (entry["tag"], entry["package"], entry["arch"], entry["assetId"], entry["assetUpdated"])
        for entry in entries
    ]


def changed(selected, record):
    return identity(listed(selected)) != identity(record)


def next_link(header):
    if not header:
        return None
    for part in header.split(","):
        match = re.search(r'<([^>]+)>;\s*rel="next"', part.strip())
        if match:
            return match.group(1)
    return None


def get_json(url):
    request = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
    )
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response), next_link(response.headers.get("Link"))
    except urllib.error.URLError as error:
        raise Refused(f"GitHub: {error}") from error


def list_releases():
    url = API
    found = []
    for _ in range(10):
        if not url:
            return found
        payload, url = get_json(url)
        if not isinstance(payload, list):
            raise Refused("GitHub did not return a release list")
        found.extend(payload)
    if url:
        raise Refused("too many release pages")
    return found


def download(url, destination):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(request, timeout=600) as response, open(destination, "wb") as out:
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                size += len(chunk)
                out.write(chunk)
    except urllib.error.URLError as error:
        raise Refused(f"download: {error}") from error
    return size, digest.hexdigest()


def run(*command):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise Refused(f"{Path(command[0]).name} failed: {result.stderr.strip()}")
    return result.stdout


def control_fields(text):
    fields = {}
    for line in text.splitlines():
        if not line or line[0] in " \t" or ":" not in line:
            continue
        name, value = line.split(":", 1)
        fields[name] = value.strip()
    return fields


def deb_control(path):
    text = run("dpkg-deb", "-f", str(path), "Package", "Version", "Architecture")
    fields = control_fields(text)
    missing = [name for name in ("Package", "Version", "Architecture") if not fields.get(name)]
    if missing:
        raise Refused(f"{path.name}: control is missing {', '.join(missing)}")
    return fields["Package"], fields["Version"], fields["Architecture"]


def inspect(path, tag, package, arch, asset_name):
    """Check a downloaded .deb against the release it claims to come from."""
    match = FILENAME[package].fullmatch(asset_name)
    if not match:
        raise Refused(f"{tag}: {asset_name} is not a {package} package name")
    file_version, file_arch = match.group(1), match.group(2)
    got_package, got_version, got_arch = deb_control(path)
    if (got_package, got_version, got_arch) != (package, file_version, file_arch):
        raise Refused(f"{tag}: {asset_name} control is {got_package} {got_version} {got_arch}")
    if file_arch != arch or upstream(got_version) != tag_version(tag):
        raise Refused(f"{tag}: {asset_name} does not match the release")
    return got_version


def pool_rel(package, version, arch):
    if package not in FILENAME or arch not in ("amd64", "arm64"):
        raise Refused(f"unexpected package {package} {arch}")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-\d+)?", version):
        raise Refused(f"version {version} cannot go in the pool")
    return Path("main") / package[0] / package / f"{package}_{version}_{arch}.deb"


def fetch(selected, pool_dir):
    if not selected:
        raise Refused("no stable release has axon-server for amd64 and arm64")
    pool_dir.mkdir(parents=True, exist_ok=True)
    record = []
    with tempfile.TemporaryDirectory(dir=pool_dir.parent) as staging:
        for tag, assets in selected:
            for package, arch, asset in assets:
                blob = Path(staging) / f"{asset['id']}.deb"
                size, sha256 = download(asset["browser_download_url"], blob)
                if size != asset["size"]:
                    raise Refused(f"{tag}: downloaded {size} bytes, GitHub lists {asset['size']}")
                digest = asset.get("digest")
                if digest and digest != f"sha256:{sha256}":
                    raise Refused(f"{tag}: SHA-256 {sha256} does not match GitHub's {digest}")
                version = inspect(blob, tag, package, arch, asset["name"])
                rel = pool_rel(package, version, arch)
                final = pool_dir / rel
                if final.exists():
                    raise Refused(f"{tag}: {final} is already in the pool")
                final.parent.mkdir(parents=True, exist_ok=True)
                blob.replace(final)
                filename = "pool/" + rel.as_posix()
                record.append(
                    {
                        "tag": tag,
                        "package": package,
                        "version": version,
                        "arch": arch,
                        "assetId": asset["id"],
                        "assetUpdated": asset["updated_at"],
                        "asset": asset["name"],
                        "size": size,
                        "sha256": sha256,
                        "filename": filename,
                    }
                )
                print(f"{tag}: {filename} sha256 {sha256}", file=sys.stderr)
    return record


def package_stanzas(text):
    stanzas = []
    for block in re.split(r"\n\n+", text.strip()):
        if not block.strip():
            continue
        stanzas.append(control_fields(block))
    return stanzas


def check_archive(site, record):
    """The package lists, the record, and the files in the pool all name the same bytes."""
    listed = []
    for arch in ("amd64", "arm64"):
        path = site / "dists" / "stable" / "main" / f"binary-{arch}" / "Packages"
        if not path.is_file():
            raise Refused(f"missing {path}")
        for fields in package_stanzas(path.read_text()):
            fields["_arch_dir"] = arch
            listed.append(fields)
    by_name = {}
    for fields in listed:
        filename = fields.get("Filename")
        if filename in by_name:
            raise Refused(f"{filename} is listed twice")
        by_name[filename] = fields
    want = {entry["filename"] for entry in record}
    if set(by_name) != want:
        raise Refused(f"package lists name {sorted(by_name)}, expected {sorted(want)}")
    for entry in record:
        fields = by_name[entry["filename"]]
        if fields["_arch_dir"] != entry["arch"] or fields.get("Architecture") != entry["arch"]:
            raise Refused(f"{entry['filename']} is listed under the wrong architecture")
        if fields.get("Package") != entry["package"] or fields.get("Version") != entry["version"]:
            raise Refused(
                f"{entry['filename']} is listed as {fields.get('Package')} {fields.get('Version')}"
            )
        if fields.get("SHA256", "").lower() != entry["sha256"]:
            raise Refused(f"{entry['filename']} hash does not match the downloaded file")
        blob = site / entry["filename"]
        if not blob.is_file():
            raise Refused(f"{entry['filename']} is not in the archive")
        data = blob.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"] or str(len(data)) != fields.get("Size"):
            raise Refused(f"{entry['filename']} does not match the package list")
        if entry.get("size") != len(data):
            raise Refused(f"{entry['filename']} size does not match the download")


def read_record(path):
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    if not isinstance(data, list):
        raise Refused(f"{path} is not a list")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("changed").add_argument("--record", type=Path, required=True)
    fetching = commands.add_parser("fetch")
    fetching.add_argument("--pool-dir", type=Path, required=True)
    fetching.add_argument("--record", type=Path, required=True)
    checking = commands.add_parser("check-archive")
    checking.add_argument("--site", type=Path, required=True)
    checking.add_argument("--record", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "changed":
            print("true" if changed(select(list_releases()), read_record(args.record)) else "false")
        elif args.command == "fetch":
            record = fetch(select(list_releases()), args.pool_dir.resolve())
            args.record.write_text(json.dumps(record, indent=2) + "\n")
        else:
            check_archive(args.site.resolve(), json.loads(args.record.read_text()))
    except Refused as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
