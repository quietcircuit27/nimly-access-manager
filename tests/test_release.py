"""Exercise the local packager and release lifecycle without contacting GitHub."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile


spec = importlib.util.spec_from_file_location("nimly_release", Path(__file__).resolve().parents[1] / "scripts/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
P = release.COMPONENT
ZIP = Path("dist", release.ARCHIVE)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.enter_env = patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.enter_env.start()
        self.addCleanup(self.enter_env.stop)
        for path, data in {
            P / "manifest.json": '{"domain":"nimly_access_manager","version":"1.0.0b9"}',
            P / "__init__.py": 'module_url="/api/nimly_access_manager/panel.js?v=1.0.0b9"',
            P / "frontend/panel.js": '<h1>Nimly Access Manager</h1><p class="muted">1.0.0b9</p>',
            P / "translations/en.json": '{"test": "OK"}',
            P / "brand/icon.png": 'icon', P / "__pycache__/test.pyc": 'tracked bytecode',
            Path("hacs.json"): '{"zip_release":true,"filename":"nimly_access_manager.zip"}',
            Path("README.md"): 'Current packaged version: **1.0.0b9**\nHistorical version: 1.0.0b9\n',
            Path(".gitignore"): '/dist/\n',
        }.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data.encode())
        release.git("init", "-q", "-b", "main")
        self.sha = self.revision()

    def revision(self):
        release.git("add", ".")
        release.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        return release.git("rev-parse", "HEAD").decode().strip()

    def test_reproducible_flat_zip_ignores_tracked_cache(self):
        release.build(self.sha)
        data = ZIP.read_bytes()
        (P / "__pycache__/test.pyc").write_bytes(b"new bytecode")
        os.utime(P / "manifest.json", (1, 1))
        (P / "__init__.py").chmod(0o755)
        release.build(self.sha)
        self.assertEqual(data, ZIP.read_bytes())
        with zipfile.ZipFile(ZIP) as z:
            self.assertEqual(z.namelist(), ["__init__.py", "brand/icon.png", "frontend/panel.js", "manifest.json", "translations/en.json"])
            self.assertEqual(z.read("manifest.json"), (P / "manifest.json").read_bytes())

    def test_unsafe_inputs_leave_good_archive_intact(self):
        release.build()
        good = ZIP.read_bytes()
        for filename, contents in [("link.py", None), ("evil\\file.py", b"x"), ("CON.py", b"x"),
                                   ("bad.json", b"{bad"), ("x.json", b"{\"x\":NaN}"), ("frontend/panel.py", b"x")]:
            with self.subTest(filename=filename):
                path = P / filename
                if contents is None:
                    path.symlink_to(Path("manifest.json"))
                else:
                    path.write_bytes(contents)
                with self.assertRaises(ValueError):
                    release.build()
                path.unlink()
                self.assertEqual(ZIP.read_bytes(), good)

    def test_base_detects_untracked_code_and_regression_but_not_docs(self):
        Path("other.txt").write_text("docs")
        release.build(self.sha)
        (P / "new.py").write_text("# new")
        with self.assertRaisesRegex(ValueError, "must increase"):
            release.build(self.sha)
        release.bump("1.0.0b10")
        release.build(self.sha)
        newer = self.revision()
        release.git("checkout", self.sha, "--", str(P), "README.md")
        with self.assertRaisesRegex(ValueError, "must increase"):
            release.build(newer)

    def test_wrong_hacs_contract_and_component_domain_rejected(self):
        hacs = Path("hacs.json")
        original = hacs.read_bytes()
        for config in ({"filename": release.ARCHIVE}, {"zip_release": True, "filename": "other.zip"}):
            hacs.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "HACS"):
                release.build()
        hacs.write_bytes(original)
        manifest = P / "manifest.json"
        manifest.write_text(manifest.read_text().replace(release.DOMAIN, "other"))
        with self.assertRaisesRegex(ValueError, "domain"):
            release.build()

    def test_bump_preserves_history_and_rejects_bad_order_or_marker(self):
        for value in ("1.0.0b9", "1.0.0b8", "1.0.0b010", "01.0.0", "1.0.00", "1.0.0rc1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                release.bump(value)
        release.bump("1.0.0")
        self.assertEqual(release.build(self.sha), "1.0.0")
        self.assertIn("Historical version: 1.0.0b9", Path("README.md").read_text())
        with self.assertRaises(ValueError):
            release.bump("1.0.0b20")
        panel = P / "frontend/panel.js"
        panel.write_text(panel.read_text() * 2)
        before = {path: path.read_bytes() for path in release.MARKERS}
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            release.bump("1.0.1")
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def publish_env(self, sha):
        release.build()
        return patch.dict(os.environ, GITHUB_SHA=sha, GITHUB_REPOSITORY=release.REPO, GH_TOKEN="local-test",
                          TESTED_SHA256=hashlib.sha256(ZIP.read_bytes()).hexdigest())

    def test_publish_requires_tested_digest_before_remote_call(self):
        with self.publish_env(self.sha), patch.dict(os.environ, TESTED_SHA256="0" * 64), patch.object(release, "gh") as gh:
            with self.assertRaisesRegex(ValueError, "tested SHA-256"):
                release.publish()
            gh.assert_not_called()

    def test_partial_draft_resume_docs_idempotence_and_mismatch(self):
        remote = LocalGitHub(self.sha)
        with patch.object(release, "gh", remote), self.publish_env(self.sha):
            remote.interrupt = True
            with self.assertRaises(ConnectionError):
                release.publish()
            self.assertTrue(remote.item["draft"])
            self.assertEqual(remote.tag, self.sha)
            self.assertEqual(remote.item["target_commitish"], self.sha)
            self.assertTrue(remote.item["prerelease"])
            remote.interrupt = False
            release.publish()
            self.assertFalse(remote.item["draft"])
            self.assertEqual(remote.mutations, ["tag", "draft", "upload", "publish"])
            self.assertEqual(remote.data, ZIP.read_bytes())
            Path("other.txt").write_text("documentation only")
            remote.tip = self.revision()
            with self.publish_env(remote.tip):
                release.publish()
                self.assertEqual(remote.tag, self.sha)
                remote.data = b"!" + remote.data[1:]
                with self.assertRaisesRegex(ValueError, "differs"):
                    release.publish()
                remote.data = None
                with self.assertRaisesRegex(ValueError, "lacks the expected asset"):
                    release.publish()
            (P / "new.py").write_text("# changed without bump")
            remote.tip = self.revision()
            with self.publish_env(remote.tip), self.assertRaisesRegex(ValueError, "Tag does not identify"):
                release.publish()
            self.assertEqual(remote.mutations, ["tag", "draft", "upload", "publish"])

    def test_missing_draft_asset_is_uploaded_but_stale_main_never_publishes(self):
        remote = LocalGitHub(self.sha)
        remote.tag = self.sha
        remote.item = remote.draft(self.sha)
        remote.move_after_upload = True
        with patch.object(release, "gh", remote), self.publish_env(self.sha):
            with self.assertRaisesRegex(ValueError, "main moved"):
                release.publish()
            self.assertTrue(remote.item["draft"])
            self.assertEqual(remote.mutations, ["upload"])


class LocalGitHub:
    """Only the GitHub operations used here, with controllable failure boundaries."""
    def __init__(self, tip):
        self.tip = tip
        self.tag = self.item = self.data = None
        self.mutations = []
        self.interrupt = self.move_after_upload = False

    @staticmethod
    def draft(target):
        return dict(id=1, tag_name="v1.0.0b9", target_commitish=target, draft=True, prerelease=True)

    def __call__(self, *args):
        if args[:2] == ("release", "upload"):
            assert self.item["draft"] and self.data is None
            self.data = Path(args[3]).read_bytes()
            self.mutations.append("upload")
            if self.interrupt:
                raise ConnectionError("lost response after upload")
            if self.move_after_upload:
                self.tip = "0" * 40
            return b""
        assert args[:3] == ("api", "--hostname", "github.com")
        path = args[3].removeprefix("repos/" + release.REPO + "/")
        if path == "git/ref/heads/main":
            value = {"object": {"sha": self.tip}}
        elif path.startswith("git/matching-refs/"):
            value = [{"ref": "refs/tags/v1.0.0b9", "object": {"type": "commit", "sha": self.tag}}] if self.tag else []
        elif path == "releases?per_page=100":
            value = [[self.item]] if self.item else [[]]
        elif path == "git/refs" and "POST" in args:
            assert not self.tag and "ref=refs/tags/v1.0.0b9" in args
            self.tag = args[-1].removeprefix("sha=")
            self.mutations.append("tag")
            value = {}
        elif path == "releases" and "POST" in args:
            assert not self.item and "draft=true" in args and "prerelease=true" in args
            self.item = self.draft(next(arg.split("=")[1] for arg in args if arg.startswith("target_commitish=")))
            self.mutations.append("draft")
            value = self.item
        elif path == "releases/1/assets?per_page=100":
            value = [[dict(id=2, name=release.ARCHIVE, state="uploaded", size=len(self.data))]] if self.data else [[]]
        elif path == "releases/assets/2":
            return self.data
        elif path == "releases/1":
            if "PATCH" in args:
                assert self.item["draft"] and "draft=false" in args
                self.item["draft"] = False
                self.mutations.append("publish")
            value = self.item
        else:
            raise AssertionError(args)
        return json.dumps(value).encode()
