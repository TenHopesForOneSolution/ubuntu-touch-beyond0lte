"""Exercise the real publication script against a disposable, offline gh command."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


FILES = ("boot.img", "ubuntu.img.zst", "build-info.json", "inputs.sha256", "kernel.sha256",
         "images.json", "device_beyond0lte.tar.xz", "device_beyond0lte.tar.build", "beyond0lte.yml")
SHA = "a" * 40
TAG = "ut-24.04-42.1"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def github(args):
    db = Path(os.environ["RUNNER_TEMP"]) / "state.json"
    state = json.loads(db.read_text())
    release = state.get("release")
    endpoint = "repos/example/os/releases"
    if args == ["api", "--paginate", endpoint + "?per_page=100"]:
        print(json.dumps(state.get("other", [])))
        print(json.dumps([release] if release else []))
        return
    if args == ["api", endpoint + "/21"] and release:
        print(json.dumps(release))
        return
    if args == ["api", "repos/example/os/commits/main", "--jq", ".sha"]:
        print(state.get("main", SHA))
        return
    state.setdefault("writes", []).append(args[:4])
    if args[:4] == ["api", endpoint, "-X", "POST"]:
        assert not release and "draft=true" in args and "tag_name=" + TAG in args
        assert "target_commitish=" + SHA in args
        name = next(a[5:] for a in args if a.startswith("name="))
        state["release"] = {"id": 21, "draft": True, "name": name, "assets": [], "tag_name": TAG,
                            "target_commitish": SHA, "html_url": "https://example.invalid/release"}
        print(21)
    elif args[:6] == ["release", "upload", TAG, "--repo", "example/os", "--clobber"]:
        assert release["draft"] and args[6:]
        state["uploads"] = args[6:]
        assets = release["assets"]
        for name in args[6:]:
            checksum = "sha256:" + digest(Path(name))
            assets[:] = [a for a in assets if a["name"] != name]
            asset = {"name": name, "state": "uploaded", "digest": checksum}
            assets.append(asset)
            if name == state.get("interrupt"):
                asset.update(state="starter", digest=None)
                db.write_text(json.dumps(state))
                sys.exit(1)
            if name == state.get("corrupt"):
                asset["digest"] = "sha256:" + "0" * 64
    elif args[:4] == ["api", endpoint + "/21", "-X", "PATCH"]:
        assert release["draft"] and "draft=false" in args
        assert len(release["assets"]) == len(FILES) + 1
        release.update(draft=False, prerelease="prerelease=true" in args)
        assert ("make_latest=false" if release["prerelease"] else "make_latest=true") in args
        print(release["html_url"])
    else:
        raise ValueError(args)
    db.write_text(json.dumps(state))


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        self.out.mkdir()
        script = self.root / "gh"
        script.write_text('#!/bin/sh\nexec python3 -B "$FAKE_GH" --gh "$@"\n')
        script.chmod(0o755)
        self.env = dict(PATH=f"{self.root}:/usr/bin:/bin", RUNNER_TEMP=str(self.root),
                        GITHUB_REF="refs/heads/main", GITHUB_RUN_NUMBER="42", GITHUB_RUN_ATTEMPT="1",
                        GITHUB_SHA=SHA, GITHUB_RUN_ID="10", GITHUB_REPOSITORY="example/os",
                        GITHUB_STEP_SUMMARY=str(self.root / "summary"), KERNEL_TAG="build-5",
                        FAKE_GH=str(Path(__file__).resolve()))
        for name in FILES:
            (self.out / name).write_bytes(b"{}")
        self.env["KERNEL_MANIFEST"] = digest(self.out / "kernel.sha256")
        self.images()

    def images(self, **changes):
        info = dict(format=1, device="beyond0lte", commit=SHA, tag=TAG, kernel="build-5")
        (self.out / "images.json").write_text(json.dumps({**info, **changes}))
        (self.out / "SHA256SUMS").write_text("".join(
            f"{digest(self.out / name)}  {name}\n" for name in FILES))

    def publish(self, ok=True, **state):
        db = self.root / "state.json"
        db.write_text(json.dumps(state))
        proc = subprocess.run(["bash", Path(__file__).resolve().with_name("release.sh")],
                              cwd=self.root, env=self.env, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode == 0, ok, proc.stderr)
        if ok:
            self.assertIn("https://example.invalid/release", (self.root / "summary").read_text())
        return json.loads(db.read_text())

    def test_release_only_retry(self):
        first = self.publish(False, interrupt="boot.img")
        draft = first["release"]
        self.assertTrue(draft["draft"])
        complete = {a["name"] for a in draft["assets"] if a["state"] == "uploaded"}
        self.assertTrue(complete)
        self.env["GITHUB_RUN_ATTEMPT"] = "2"
        second = self.publish(release=draft)
        self.assertEqual(set(second["uploads"]), {*FILES, "SHA256SUMS"} - complete)
        release = second["release"]
        self.assertFalse(release["draft"] or release["prerelease"])
        self.assertEqual(release["tag_name"], TAG)
        self.assertNotIn("writes", self.publish(release=release))
        release["assets"].pop()
        self.assertNotIn("writes", self.publish(False, release=release))

    def test_wrong_upload_or_foreign_draft(self):
        draft = self.publish(False, corrupt="ubuntu.img.zst")["release"]
        self.assertTrue(draft["draft"])
        for change in ({"target_commitish": "b" * 40}, {"name": "unrelated"}):
            self.assertNotIn("writes", self.publish(False, release={**draft, **change}))
        repaired = self.publish(release=draft)
        self.assertEqual(repaired["uploads"], ["ubuntu.img.zst"])

    def test_artifact_identity(self):
        for changes in ({"tag": "ut-24.04-43.1"}, {"tag": "ut-24.04-42.2"}, {"tag": "other"},
                        {"kernel": "build-4"}, {"commit": "b" * 40}, {"device": "other"}):
            self.images(**changes)
            self.assertNotIn("writes", self.publish(False))
        self.images()
        # A self-consistent artifact must also agree with the image job.
        original = self.env["KERNEL_MANIFEST"]
        for value in ("", "a" * 64, "invalid"):
            self.env["KERNEL_MANIFEST"] = value
            self.assertNotIn("writes", self.publish(False))
        self.env["KERNEL_MANIFEST"] = original
        (self.out / "ubuntu.img.zst").write_bytes(b"corrupt")
        self.assertNotIn("writes", self.publish(False))

    def test_latest(self):
        newer = {"tag_name": "ut-24.04-100.1", "target_commitish": SHA, "draft": False, "prerelease": False}
        self.assertTrue(self.publish(other=[newer])["release"]["prerelease"])
        self.assertTrue(self.publish(main="b" * 40)["release"]["prerelease"])
        self.assertFalse(self.publish(other=[{**newer, "draft": True}, {**newer, "tag_name": "unrelated"},
                                              {**newer, "tag_name": "ut-24.04-9.2"}])["release"]["prerelease"])
        self.env["PINNED_KERNEL"] = "build-5"
        self.assertTrue(self.publish()["release"]["prerelease"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--gh"]:
        github(sys.argv[2:])
    else:
        unittest.main()
