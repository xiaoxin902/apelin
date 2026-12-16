"""Plan builds for reviewed, published upstream releases."""

import hashlib
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

UPSTREAM = "owngoal-dev/Apelin"
MINIMUM = (0, 4, 10)
ROOT = Path(__file__).resolve().parent.parent
TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
SHA = re.compile(r"[0-9a-f]{40}")


def version(tag):
    match = TAG.fullmatch(tag)
    return tuple(map(int, match.groups())) if match else None


def published(stable_release):
    tag = stable_release["tag_name"]
    number = version(tag)
    return (number is not None and number >= MINIMUM
            and stable_release.get("draft") is False
            and stable_release.get("prerelease") is False
            and bool(stable_release.get("published_at")))


def api_public(path):
    url = f"https://api.github.com/repos/{UPSTREAM}/{path}"
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "apelin-private-rootless-ci",
    })
    if token := os.environ.get("GH_TOKEN"):
        # Use the Actions rate limit for this public metadata request; do not
        # forward the repository token if GitHub redirects the request.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response), response.headers.get("Link", "")


def stable_tags(requested):
    if requested:
        if version(requested) is None or version(requested) < MINIMUM:
            raise ValueError("use a stable tag vX.Y.Z at or after v0.4.10")
        release, _ = api_public("releases/tags/" + urllib.parse.quote(requested, safe=""))
        if release["tag_name"] != requested or not published(release):
            raise ValueError(f"{requested} is not a published stable release")
        return [requested]

    page = 1
    tags = set()
    while True:
        releases, link = api_public(f"releases?per_page=100&page={page}")
        if not isinstance(releases, list):
            raise ValueError("upstream returned an invalid release list")
        tags.update(release["tag_name"] for release in releases if published(release))
        if 'rel="next"' not in link:
            return sorted(tags, key=version)
        page += 1


def tag_commit(tag):
    ref = f"refs/tags/{tag}"
    # Upstream is public; do not pass this workflow's repository token to Git.
    env = {key: val for key, val in os.environ.items() if key != "GH_TOKEN"}
    result = subprocess.run([
        "git", "ls-remote", "--exit-code", f"https://github.com/{UPSTREAM}.git", ref, ref + "^{}",
    ], text=True, stdout=subprocess.PIPE, env=env, timeout=30)
    if result.returncode == 2:  # The release still exists but its tag is gone.
        return None
    result.check_returncode()
    refs = {name: oid for oid, name in (line.split("\t") for line in result.stdout.splitlines())}
    return refs.get(ref + "^{}", refs.get(ref))


def has_artifact(prefix):
    # Query only this key's artifacts to avoid an ever-growing repository-wide scan.
    query = urllib.parse.urlencode({"name": prefix, "per_page": 100})
    path = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/artifacts?{query}"
    pages = subprocess.check_output(["gh", "api", "--paginate", "--slurp", path], text=True, timeout=60)
    return any(artifact["name"] == prefix and not artifact["expired"]
               for page in json.loads(pages) for artifact in page["artifacts"])


def plan(tags, pinned, manual, fingerprint):
    if not tags:
        raise ValueError("no stable upstream releases found at or after v0.4.10")
    fallback = ROOT / "apelin-0.4.10-instructions-20k.patch"
    jobs, problems = [], []
    for tag in tags:
        patch = ROOT / f"apelin-{tag[1:]}-instructions-20k.patch"
        if not patch.is_file():
            patch = fallback
        if not patch.is_file():
            problems.append(f"{tag}: no version-specific or fallback patch is available")
            continue
        actual = tag_commit(tag)
        if not isinstance(actual, str) or not SHA.fullmatch(actual):
            problems.append(f"{tag}: upstream tag does not resolve to a commit SHA")
            continue
        if tag in pinned and actual != pinned[tag]:
            problems.append(f"{tag}: upstream tag does not resolve to the pinned commit {pinned[tag]}")
            continue
        digest = hashlib.sha256(patch.read_bytes()).hexdigest()
        key_input = json.dumps([actual, patch.name, digest, fingerprint], separators=(",", ":"))
        key = hashlib.sha256(key_input.encode()).hexdigest()
        name = f"apelin-{tag}-rootless-{key}"
        if not manual and has_artifact(name):
            print(f"{tag}: valid artifact already exists")
            continue
        print(f"{tag}: plan {actual} with {patch.name}")
        jobs.append({"tag": tag, "commit": actual, "patch": patch.name,
                     "patch_sha256": digest, "artifact": name})
    if len(jobs) > 256:
        raise ValueError("more than 256 builds pending; dispatch individual releases, then try again")
    return jobs, problems


def main():
    requested = os.environ.get("REQUESTED_TAG", "")
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if manual and not requested:
        raise ValueError("manual runs require a stable tag")
    pinned = json.loads((ROOT / "ci/versions.json").read_text(encoding="utf-8"))
    fingerprint = "\n".join(os.environ[key] for key in ("PIPELINE_DIGEST", "MACOS_RUNNER", "XCODE_DIR"))
    jobs, problems = plan(stable_tags(requested), pinned, manual, fingerprint)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        for key, value in (("matrix", {"include": jobs}), ("problems", problems), ("pending", bool(jobs))):
            print(f"{key}={json.dumps(value, separators=(',', ':'))}", file=out)
    print(f"{len(jobs)} build(s) planned; {len(problems)} release(s) need attention.")


if __name__ == "__main__":
    main()
