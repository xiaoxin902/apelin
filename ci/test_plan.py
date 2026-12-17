"""Offline regression tests for the published-release build matrix."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ci import plan


class PlanTests(unittest.TestCase):
    sha = "a" * 40
    versions = ["v0.4.10", "v0.4.11", "v0.5.0", "v0.5.1"]
    fallback = "apelin-0.4.10-instructions-20k.patch"

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        scoped = patch.multiple(plan, ROOT=self.root)
        scoped.start()
        self.addCleanup(scoped.stop)
        git = patch.object(plan, "tag_commit", return_value=self.sha)
        git.start()
        self.addCleanup(git.stop)
        artifacts = patch.object(plan, "has_artifact", return_value=False)
        self.artifacts = artifacts.start()
        self.addCleanup(artifacts.stop)
        self.put(self.fallback)

    def put(self, name, text="fixture"):
        (self.root / name).write_text(text, encoding="utf-8")

    def plan(self, tags=None, *, manual=False, pinned=None, fingerprint="pipeline\nrunner\nxcode"):
        with contextlib.redirect_stdout(io.StringIO()):
            return plan.plan(self.versions if tags is None else tags, pinned or {}, manual, fingerprint)

    def test_only_latest_version_is_planned(self):
        self.put("apelin-0.5.0-instructions-20k.patch")
        self.put("apelin-0.5.1-instructions-20k.patch")
        jobs, problems = self.plan(list(reversed(self.versions)))
        self.assertEqual(problems, [])
        self.assertEqual([(job["tag"], job["patch"]) for job in jobs],
                         [("v0.5.1", "apelin-0.5.1-instructions-20k.patch")])
        plan.tag_commit.assert_called_once_with("v0.5.1")

    def test_missing_latest_patch_never_builds_older_patched_version(self):
        self.put("apelin-0.5.0-instructions-20k.patch")
        jobs, problems = self.plan()
        self.assertEqual(jobs, [])
        self.assertEqual(len(problems), 1)
        self.assertIn("apelin-0.5.1-instructions-20k.patch", problems[0])
        plan.tag_commit.assert_not_called()
        self.artifacts.assert_not_called()

    def test_scheduled_dedupe_manual_rebuild_and_digest_changes(self):
        original, _ = self.plan(["v0.4.10"])
        key = original[0]["artifact"]
        self.artifacts.side_effect = lambda name: name == key
        self.assertEqual(self.plan(["v0.4.10"]), ([], []))
        self.artifacts.reset_mock()
        self.assertEqual(self.plan(["v0.4.10"], manual=True), (original, []))
        self.artifacts.assert_not_called()
        self.put(self.fallback, "revised 20k")
        changed, _ = self.plan(["v0.4.10"])
        self.assertNotEqual(changed[0]["artifact"], key)
        self.assertNotEqual(changed[0]["patch_sha256"], original[0]["patch_sha256"])
        self.assertNotEqual(self.plan(["v0.4.10"], fingerprint="new runner")[0][0]["artifact"],
                            changed[0]["artifact"])

    def test_moved_latest_pin_does_not_build_or_check_artifacts(self):
        self.put("apelin-0.5.1-instructions-20k.patch")
        jobs, problems = self.plan(pinned={"v0.5.1": "b" * 40})
        self.assertEqual(jobs, [])
        self.assertEqual(len(problems), 1)
        self.assertIn("pinned commit", problems[0])
        self.artifacts.assert_not_called()

    def test_stable_release_filter_is_not_changed_by_optional_patches(self):
        release = {"tag_name": "v0.4.10", "draft": False, "prerelease": False, "published_at": "now"}
        self.assertTrue(plan.published(release))
        for changes in ({"tag_name": "v0.4.9"}, {"tag_name": "v0.4.11-rc.1"},
                        {"draft": True}, {"prerelease": True}, {"published_at": None}):
            self.assertFalse(plan.published({**release, **changes}))


class ReleaseAPITests(unittest.TestCase):
    def test_manual_release_lookup_uses_the_actions_token(self):
        release = {"tag_name": "v0.4.17", "draft": False, "prerelease": False, "published_at": "now"}
        response = io.BytesIO(plan.json.dumps([release]).encode())
        response.headers = {}

        def open_release(request, *, timeout):
            self.assertEqual(request.full_url, "https://api.github.com/repos/owngoal-dev/Apelin/releases?per_page=100&page=1")
            self.assertEqual(timeout, 30)
            if request.get_header("Authorization") != "Bearer test-actions-token":
                raise plan.urllib.error.HTTPError(request.full_url, 403, "rate limit exceeded", {}, None)
            self.assertNotIn("Authorization", request.headers)  # must not be forwarded on redirects
            return response

        with patch.dict(plan.os.environ, {"GH_TOKEN": "test-actions-token"}), patch.object(
            plan.urllib.request, "urlopen", side_effect=open_release
        ):
            self.assertEqual(plan.stable_tags("v0.4.17"), ["v0.4.17"])

    def test_latest_stable_uses_numeric_order_across_pages(self):
        def release(tag, **fields):
            return {"tag_name": tag, "draft": False, "prerelease": False, "published_at": "now", **fields}

        pages = [([release("v0.4.99", prerelease=True), release("v0.4.17")], 'rel="next"'),
                 ([release("v0.5.2"), release("v0.5.10"), release("v1.0.0", draft=True)], "")]
        with patch.object(plan, "api_public", side_effect=pages) as api:
            self.assertEqual(plan.stable_tags(""), ["v0.5.10"])
            self.assertEqual(api.call_count, 2)
        with patch.object(plan, "api_public", side_effect=pages):
            with self.assertRaisesRegex(ValueError, "latest: v0.5.10"):
                plan.stable_tags("v0.4.17")

    def test_release_lookup_remains_usable_without_a_token(self):
        response = io.BytesIO(b"[]")
        response.headers = {"Link": '<https://api.github.com/next>; rel="next"'}
        with patch.dict(plan.os.environ, clear=True), patch.object(
            plan.urllib.request, "urlopen", return_value=response
        ) as request:
            self.assertEqual(plan.api_public("releases?per_page=100&page=1"), ([], response.headers["Link"]))
            self.assertFalse(request.call_args.args[0].has_header("Authorization"))


class ArtifactTests(unittest.TestCase):
    def test_only_an_unexpired_artifact_with_the_exact_key_counts(self):
        with patch.dict(plan.os.environ, {"GITHUB_REPOSITORY": "owner/private"}), patch.object(
            plan.subprocess, "check_output"
        ) as gh:
            gh.return_value = '[{"artifacts":[{"name":"a","expired":true},{"name":"a-old","expired":false}]}]'
            self.assertFalse(plan.has_artifact("a"))
            gh.return_value = '[{"artifacts":[]},{"artifacts":[{"name":"a","expired":false}]}]'
            self.assertTrue(plan.has_artifact("a"))
            self.assertIn("name=a", gh.call_args.args[0][-1])


if __name__ == "__main__":
    unittest.main()
