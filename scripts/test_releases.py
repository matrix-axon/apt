#!/usr/bin/env python3
"""Tests for releases.py that need neither the network nor a signing key."""

import hashlib
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

import releases

ROOT = Path(__file__).resolve().parents[1]


def asset(name, ident, size=1):
    return {
        "name": name,
        "state": "uploaded",
        "id": ident,
        "updated_at": "2026-12-01T00:00:00Z",
        "size": size,
    }


def release(tag, ident=1, *, draft=False, prerelease=False, desktop=True, arm64=True, extra=()):
    version = tag[1:] if tag.startswith("v") else "0.0.0"
    assets = [asset(f"axon-server_{version}-1_amd64.deb", ident), asset(f"axon-server_amd64.deb", ident + 50)]
    if arm64:
        assets.append(asset(f"axon-server_{version}-1_arm64.deb", ident + 1))
    if desktop:
        assets.append(asset(f"Axon_{version}_amd64.deb", ident + 2))
    assets.extend(extra)
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": assets}


def tags(selected):
    return [tag for tag, _ in selected]


class Select(unittest.TestCase):
    def test_keeps_the_newest_five_by_version(self):
        listing = [release(f"v0.3.{n}", ident=n * 10) for n in (1, 4, 0, 2, 5, 3)]
        self.assertEqual(tags(releases.select(listing)), [f"v0.3.{n}" for n in (5, 4, 3, 2, 1)])

    def test_a_release_without_the_desktop_package_still_counts(self):
        chosen = releases.select([release("v0.3.4", desktop=False)])
        packages = [(package, arch) for package, arch, _ in chosen[0][1]]
        self.assertEqual(packages, [("axon-server", "amd64"), ("axon-server", "arm64")])

    def test_passes_over_what_is_not_a_published_stable_server_release(self):
        mismatched = {
            "tag_name": "v0.0.16",
            "draft": False,
            "prerelease": False,
            "assets": [
                asset("axon-server_0.1.0-1_amd64.deb", 9),
                asset("axon-server_0.1.0-1_arm64.deb", 10),
            ],
        }
        listing = [
            release("v0.3.0", draft=True),
            release("v0.3.1", prerelease=True),
            release("beta-2026-10-22"),
            release("v0.3.2", arm64=False),
            mismatched,
            release("v0.3.4", extra=(asset("axon-server-mas_0.3.4-1_amd64.deb", 11),)),
        ]
        self.assertEqual(tags(releases.select(listing)), ["v0.3.4"])

    def test_two_packages_for_one_architecture_are_refused(self):
        broken = release(
            "v0.3.4",
            extra=(asset("axon-server_0.3.4-2_amd64.deb", 99),),
        )
        with self.assertRaises(releases.Refused):
            releases.select([broken])


class Changed(unittest.TestCase):
    def setUp(self):
        self.selected = releases.select([release("v0.3.4")])
        self.record = releases.listed(self.selected)

    def test_the_same_packages_are_not_a_change(self):
        self.assertFalse(releases.changed(self.selected, self.record))

    def test_nothing_published_yet_is_a_change(self):
        self.assertTrue(releases.changed(self.selected, []))

    def test_a_replaced_file_is_a_change(self):
        again = releases.select([release("v0.3.4", ident=100)])
        self.assertTrue(releases.changed(again, self.record))

    def test_adding_the_desktop_package_is_a_change(self):
        servers = releases.select([release("v0.3.4", desktop=False)])
        self.assertTrue(releases.changed(self.selected, releases.listed(servers)))

    def test_extra_record_fields_are_not_a_change(self):
        recorded = [dict(entry, sha256="abc") for entry in self.record]
        self.assertFalse(releases.changed(self.selected, recorded))


class Versions(unittest.TestCase):
    def test_upstream_strips_a_debian_revision(self):
        self.assertEqual(releases.upstream("0.3.4-1"), "0.3.4")
        self.assertEqual(releases.upstream("0.3.4"), "0.3.4")

    def test_an_epoch_is_refused(self):
        with self.assertRaises(releases.Refused):
            releases.upstream("1:0.3.4-1")

    def test_next_link(self):
        self.assertEqual(
            releases.next_link('<https://example.test/p2>; rel="next", <https://example.test/p1>; rel="prev"'),
            "https://example.test/p2",
        )
        self.assertIsNone(releases.next_link(None))


class Packages(unittest.TestCase):
    def build_deb(self, root, package, version, arch):
        stage = root / package
        (stage / "DEBIAN").mkdir(parents=True)
        (stage / "DEBIAN" / "control").write_text(
            textwrap.dedent(
                f"""\
                Package: {package}
                Version: {version}
                Architecture: {arch}
                Maintainer: Test <test@example.com>
                Description: test package
                """
            )
        )
        binary = stage / "usr" / "bin" / package
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        deb = root / f"{package}_{version}_{arch}.deb"
        subprocess.run(
            ["dpkg-deb", "--root-owner-group", "--build", str(stage), str(deb)],
            check=True,
            capture_output=True,
        )
        return deb

    def test_inspect_accepts_a_package_that_matches_its_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            deb = self.build_deb(Path(tmp), "axon-server", "0.3.4-1", "amd64")
            self.assertEqual(
                releases.inspect(deb, "v0.3.4", "axon-server", "amd64", "axon-server_0.3.4-1_amd64.deb"),
                "0.3.4-1",
            )

    def test_inspect_refuses_a_package_from_another_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            deb = self.build_deb(Path(tmp), "axon", "0.3.4", "amd64")
            with self.assertRaises(releases.Refused):
                releases.inspect(deb, "v0.3.5", "axon", "amd64", "Axon_0.3.4_amd64.deb")

    def test_archive_check_rejects_a_changed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            body = b"not-really-a-deb"
            filename = "pool/main/a/axon-server/axon-server_0.3.4-1_amd64.deb"
            blob = site / filename
            blob.parent.mkdir(parents=True)
            blob.write_bytes(body)
            digest = hashlib.sha256(body).hexdigest()
            stanza = textwrap.dedent(
                f"""\
                Package: axon-server
                Version: 0.3.4-1
                Architecture: amd64
                Filename: {filename}
                Size: {len(body)}
                SHA256: {digest}
                """
            )
            for arch, text in (("amd64", stanza), ("arm64", "")):
                path = site / "dists" / "stable" / "main" / f"binary-{arch}" / "Packages"
                path.parent.mkdir(parents=True)
                path.write_text(text)
            record = [
                {
                    "filename": filename,
                    "package": "axon-server",
                    "version": "0.3.4-1",
                    "arch": "amd64",
                    "sha256": digest,
                    "size": len(body),
                }
            ]
            releases.check_archive(site, record)
            blob.write_bytes(b"tampered")
            with self.assertRaises(releases.Refused):
                releases.check_archive(site, record)


class Readme(unittest.TestCase):
    def test_readme_names_the_committed_fingerprint(self):
        fingerprint = (ROOT / "archive-key.fingerprint").read_text().strip()
        text = (ROOT / "README.md").read_text().replace(" ", "").lower()
        self.assertIn(fingerprint, text)
