"""Build, version and publish the HACS integration (run from the repository root)."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import zipfile


DOMAIN = "nimly_access_manager"
COMPONENT = Path("custom_components", DOMAIN)
ARCHIVE = f"{DOMAIN}.zip"
REPO = "quietcircuit27/nimly-access-manager"
MANIFEST = COMPONENT / "manifest.json"
MARKERS = {
    MANIFEST: r'"version"\s*:\s*"([^"\n]+)"',
    COMPONENT / "__init__.py": r'module_url\s*=\s*"/api/nimly_access_manager/panel\.js\?v=([^"\n]+)"',
    COMPONENT / "frontend/panel.js": r'<h1>Nimly Access Manager</h1><p class="muted">([^<\n]+)</p>',
    Path("README.md"): r'(?m)^Current packaged version: \*\*([^*\n]+)\*\*\r?$',
}
NUMBER = r"(0|[1-9][0-9]*)"
VERSION = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}(?:b{NUMBER})?")
SUBDIRS = {"frontend": ".js", "translations": ".json", "brand": ".png"}
CACHES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def version_key(version):
    match = VERSION.fullmatch(version) if isinstance(version, str) else None
    require(match, f"Invalid version: {version!r}")
    major, minor, patch, beta = match.groups()
    return int(major), int(minor), int(patch), beta is None, int(beta or 0)


def parse_json(data):
    def pairs(items):
        result = dict(items)
        require(len(result) == len(items), "Duplicate JSON object key")
        return result

    def invalid(value):
        raise ValueError(f"Invalid JSON literal: {value}")

    return json.loads(data, object_pairs_hook=pairs, parse_constant=invalid)


def regular(path):
    require(not path.is_symlink() and path.is_file(), f"Expected regular file: {path}")
    return path.read_bytes()


def metadata():
    for path in (COMPONENT.parent, COMPONENT, COMPONENT / "frontend"):
        require(not path.is_symlink() and path.is_dir(), f"Expected directory: {path}")
    texts = {path: regular(path).decode("utf-8") for path in MARKERS}
    manifest = parse_json(texts[MANIFEST])
    require(isinstance(manifest, dict) and manifest.get("domain") == DOMAIN, "Wrong manifest domain")
    version = manifest.get("version")
    version_key(version)
    for path, pattern in MARKERS.items():
        require(re.findall(pattern, texts[path]) == [version], f"Missing, ambiguous or inconsistent version in {path}")
    hacs = parse_json(regular(Path("hacs.json")))
    require(isinstance(hacs, dict) and hacs.get("zip_release") is True and hacs.get("filename") == ARCHIVE,
            "Incorrect HACS archive settings")
    return version, texts


def bump(version):
    current, texts = metadata()
    require(version_key(version) > version_key(current), f"Version must increase from {current}")
    # Prepare every edit before replacing anything; preserve original modes and line endings.
    staged = {}
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        for index, (path, text) in enumerate(texts.items()):
            match = re.search(MARKERS[path], text)
            before, after = match.span(1)
            original = Path(tmp, f"{index}.orig")
            replacement = Path(tmp, str(index))
            mode = stat.S_IMODE(path.stat().st_mode)
            original.write_bytes(text.encode())
            original.chmod(mode)
            replacement.write_bytes((text[:before] + version + text[after:]).encode())
            replacement.chmod(mode)
            staged[path] = original, replacement
        replaced = []
        try:
            for path, (_, replacement) in staged.items():
                replacement.replace(path)
                replaced.append(path)
        except BaseException:
            for path in reversed(replaced):
                staged[path][0].replace(path)
            raise


def package_files():
    files = {}

    def collect(directory):
        for path in directory.iterdir():
            name = path.name
            require(not path.is_symlink(), f"Symlink in component: {path}")
            if path.is_dir():
                if name in CACHES:
                    continue
                require(directory == COMPONENT and name in SUBDIRS, f"Unexpected directory: {path}")
                collect(path)
                continue
            require(path.is_file(), f"Not a regular file: {path}")
            if path.suffix in {".pyc", ".pyo"}:
                continue
            suffixes = {".py", ".json"} if directory == COMPONENT else {SUBDIRS[directory.name]}
            require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", path.stem) and path.suffix in suffixes
                    and not re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])", path.stem),
                    f"Unsafe or unsupported filename: {path}")
            data = path.read_bytes()
            if path.suffix == ".json":
                parse_json(data)
            files[path.relative_to(COMPONENT).as_posix()] = data

    collect(COMPONENT)
    require(len({name.casefold() for name in files}) == len(files), "Case-colliding archive entries")
    return files


def git(*args):
    return subprocess.check_output(["git", *args])


def tree(revision):
    require(re.fullmatch(r"[0-9a-f]{7,40}", revision), "Expected a Git commit SHA")
    entries = git("ls-tree", "-rz", revision, "--", str(COMPONENT)).split(b"\0")
    result = {}
    for entry in filter(None, entries):
        info, raw_path = entry.split(b"\t", 1)
        mode, _, oid = info.split()
        path = Path(os.fsdecode(raw_path)).relative_to(COMPONENT)
        if set(path.parts[:-1]) & CACHES or path.suffix in {".pyc", ".pyo"}:
            continue
        result[path.as_posix()] = (mode in {b"100644", b"100755"}, oid.decode())
    return result


def blob_ids(files):
    # GitHub repositories use Git's SHA-1 object format; modes in the ZIP are normalized.
    result = {}
    for name, data in files.items():
        digest = hashlib.sha1(f"blob {len(data)}\0".encode())
        digest.update(data)
        result[name] = (True, digest.hexdigest())
    return result


def archive(files, output):
    output.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        staged = Path(tmp, ARCHIVE)
        with zipfile.ZipFile(staged, "w") as package:
            for name in sorted(files):
                # Stored entries, a fixed DOS epoch, regular Unix modes, no directory entries.
                entry = zipfile.ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                package.writestr(entry, files[name])
        staged.replace(output)


def build(base=None):
    version, _ = metadata()
    files = package_files()
    if base:
        previous = tree(base)
        if previous and previous != blob_ids(files):
            old = json.loads(git("show", f"{base}:{MANIFEST}"))["version"]
            require(version_key(version) > version_key(old), f"Component changed: version must increase from {old}")
    archive(files, Path("dist", ARCHIVE))
    return version


def gh(*args):
    return subprocess.check_output(["gh", *args])


def api(path, *args):
    return gh("api", "--hostname", "github.com", f"repos/{REPO}/{path}", *args)


def api_json(path, *args):
    return json.loads(api(path, *args))


def main_tip(sha):
    require(api_json("git/ref/heads/main")["object"]["sha"] == sha, "Stale checkout: main moved")


def tag_commit(tag):
    refs = api_json(f"git/matching-refs/tags/{tag}")
    for ref in refs:
        if ref["ref"] == f"refs/tags/{tag}":
            obj = ref["object"]
            while obj["type"] == "tag":
                obj = api_json(f"git/tags/{obj['sha']}")["object"]
            require(obj["type"] == "commit", "Tag does not refer to a commit")
            return obj["sha"]
    return None


def find_release(tag):
    # Include drafts; do not treat authorization, network or pagination errors as absence.
    pages = api_json("releases?per_page=100", "--paginate", "--slurp")
    matches = [item for page in pages for item in page if item["tag_name"] == tag]
    require(len(matches) <= 1, "Ambiguous releases")
    return matches[0] if matches else None


def check_asset(item, package):
    assets = api_json(f"releases/{item['id']}/assets?per_page=100", "--paginate", "--slurp")
    assets = [asset for page in assets for asset in page]
    if not assets:
        return False
    require(len(assets) == 1 and assets[0]["name"] == ARCHIVE, "Unexpected release assets")
    asset = assets[0]
    require(asset["state"] == "uploaded" and asset["size"] == package.stat().st_size,
            "Incomplete or mismatched release asset; refusing to replace it")
    data = api(f"releases/assets/{asset['id']}", "-H", "Accept: application/octet-stream")
    require(data == package.read_bytes(), "Release asset differs; refusing to replace it")
    return True


def publish():
    sha = os.environ.get("GITHUB_SHA", "")
    require(os.environ.get("GITHUB_REPOSITORY") == REPO and os.environ.get("GH_TOKEN"), "Unexpected repository or missing GH_TOKEN")
    require(re.fullmatch(r"[0-9a-f]{40}", sha) and git("rev-parse", "HEAD").decode().strip() == sha, "Wrong checkout")
    require(not git("status", "--porcelain", "--untracked-files=all"), "Publish requires a clean checkout")
    version, _ = metadata()
    files = package_files()
    ids = blob_ids(files)
    require(ids == tree(sha), "Package does not match the tested Git tree")
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp, ARCHIVE)
        archive(files, package)
        require(hashlib.sha256(package.read_bytes()).hexdigest() == os.environ.get("TESTED_SHA256"),
                "ZIP differs from the tested SHA-256 or TESTED_SHA256 is missing")
        publish_package(sha, version, ids, package)
    return version


def publish_package(sha, version, ids, package):
    tag = "v" + version
    beta = "b" in version
    main_tip(sha)
    target = tag_commit(tag)
    item = find_release(tag)
    if target and target != sha:
        # Only an existing release may keep an older tag across documentation-only commits.
        require(item and git("merge-base", "--is-ancestor", target, sha) == b"" and tree(target) == ids,
                "Tag does not identify this package on main")
    if item:
        require(item["prerelease"] == beta, "Release channel mismatch")
        if item["draft"]:
            require(item["target_commitish"] == (target or sha), "Draft targets a different revision")
        else:
            require(target, "Published release lacks its tag")

    ready = item is not None and check_asset(item, package)
    if item and not item["draft"]:
        require(ready, "Published release lacks the expected asset")
        return

    main_tip(sha)
    if not target:
        api("git/refs", "-X", "POST", "-f", f"ref=refs/tags/{tag}", "-f", f"sha={sha}")
        target = sha
    if not item:
        item = api_json("releases", "-X", "POST", "-f", f"tag_name={tag}", "-f", f"target_commitish={sha}",
                        "-f", f"name={tag}", "-F", "draft=true", "-F", f"prerelease={str(beta).lower()}")
    if not ready:
        gh("release", "upload", tag, str(package), "--repo", "github.com/" + REPO)
    item = api_json(f"releases/{item['id']}")
    require(item["draft"] and item["tag_name"] == tag and item["prerelease"] == beta
            and item["target_commitish"] == target and tag_commit(tag) == target,
            "Release changed during publication")
    require(check_asset(item, package), "Missing uploaded asset")
    main_tip(sha)
    api(f"releases/{item['id']}", "-X", "PATCH", "-F", "draft=false")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build").add_argument("--base", metavar="GIT_SHA")
    sub.add_parser("bump").add_argument("version", metavar="VERSION")
    sub.add_parser("publish")
    args = parser.parse_args()
    try:
        if args.command == "build":
            print(f"Built dist/{ARCHIVE} ({build(args.base)})")
        elif args.command == "bump":
            bump(args.version)
            print(f"Updated package version to {args.version}")
        else:
            print(f"Published or verified v{publish()}")
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"release: {error}")


if __name__ == "__main__":
    main()
