#!/usr/bin/env python3
"""Static test of the GitHub Actions workflow, .github/workflows/build.yml.

    python3 -I tools/tests/test_workflow_static.py -v

Not packaged. Runs on Linux, WSL and Windows with Python 3.10 or newer; needs
no network and runs nothing of the workflow. It reads the file as text (and,
when PyYAML is importable, also parses it; without it that one case is
skipped) and checks:

  * it holds no secret and can write nothing: none of "secrets.", "pages",
    "id-token", "gh release", "tag -f", "git push", "push -f", "docker", a
    signing key or abuild-sign; one permissions block, "contents: read";
  * it runs on push (documents-only pushes ignored) and by hand, with one run
    per ref (older ones cancelled);
  * every `uses:` names owner/repository@ a 40-hex commit id. A PLACEHOLDER
    (all zeros) is reported as a skipped case, and fails when
    WORKFLOW_PINS_REQUIRED=1 (set it once the ids are filled in);
  * the checkout keeps no credentials; the build step is
    `sh tools/ci/build.sh packages` with ALLOW_ANY_BUILD_USER=1; the feed step
    is tools/ci/feed.sh --no-notes; the artifact is named
    "packages, unsigned, not for release";
  * the compiler cache key covers the kernel folder, tools/ci/build.sh,
    tools/ci/lib.sh and base-pmaports/**;
  * the file has LF line ends and .gitattributes keeps it so.
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
WF = os.path.join(REPO, ".github", "workflows", "build.yml")

with open(WF, "rb") as _f:
    RAW = _f.read()
TEXT = RAW.decode("utf-8")
# The lines that are not comments, for the checks of what the workflow does.
CODE = "\n".join(l for l in TEXT.splitlines() if not l.lstrip().startswith("#"))
USES = re.findall(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$", TEXT, re.M)
PIN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_./-]+)?@([0-9a-f]{40})$")


class WorkflowStatic(unittest.TestCase):
    def test_no_secret_and_no_write(self):
        for word in ("secrets.", "pages", "id-token", "gh release", "tag -f", "git push", "push -f",
                     "docker", "APK_SIGNING_KEY", "abuild-sign", "GH_TOKEN", "github.token", "write"):
            with self.subTest(word=word):
                self.assertNotIn(word, TEXT.lower() if word.islower() else TEXT)

    def test_read_only_permissions(self):
        self.assertEqual(len(re.findall(r"^\s*permissions:", TEXT, re.M)), 1)
        self.assertRegex(TEXT, r"(?m)^permissions:\n  contents: read\n\n")

    def test_triggers(self):
        on = re.search(r"(?ms)^on:\n(.*?)\n\S", TEXT).group(1)
        self.assertEqual(re.findall(r"(?m)^  (\S+):", on), ["push", "workflow_dispatch"])
        self.assertIn("paths-ignore:", on)
        self.assertIn('"**.md"', on)

    def test_concurrency_per_ref(self):
        self.assertRegex(TEXT, r"(?m)^concurrency:\n  group: build-\$\{\{ github\.ref \}\}\n  cancel-in-progress: true$")

    def test_uses_pinned_by_commit(self):
        self.assertGreaterEqual(len(USES), 4)
        placeholders = []
        for ref, rest in USES:
            with self.subTest(uses=ref):
                m = PIN.match(ref)
                self.assertIsNotNone(m, "%s is not owner/repository@<40-hex commit>" % ref)
                if m.group(1) == "0" * 40:
                    self.assertIn("PLACEHOLDER", rest)
                    placeholders.append(ref.split("@")[0])
        if placeholders:
            if os.environ.get("WORKFLOW_PINS_REQUIRED") == "1":
                self.fail("not pinned yet: %s" % ", ".join(placeholders))
            self.skipTest("PLACEHOLDER pins to fill in at the merge: %s" % ", ".join(placeholders))

    def test_checkout_keeps_no_credentials(self):
        self.assertRegex(TEXT, r"uses: actions/checkout@\S+.*\n\s+with:\n\s+persist-credentials: false")

    def test_build_step(self):
        self.assertRegex(CODE, r"(?m)^\s+run: sh tools/ci/build\.sh packages$")
        self.assertRegex(CODE, r'ALLOW_ANY_BUILD_USER: "1"')
        self.assertNotIn("build.sh full", CODE)

    def test_feed_step_unsigned(self):
        self.assertRegex(CODE, r"(?m)^\s+run: sh tools/ci/feed\.sh --no-notes ")

    def test_artifact_name(self):
        self.assertRegex(CODE, r"(?m)^\s+name: packages, unsigned, not for release$")

    def test_ccache_key(self):
        keys = re.findall(r"key: ccache-\$\{\{ hashFiles\((.*?)\) \}\}", CODE)
        self.assertEqual(len(keys), 2)
        for k in keys:
            with self.subTest(key=k):
                for part in ("'device/testing/linux-amazon-biscuit/**'", "'tools/ci/build.sh'",
                             "'tools/ci/lib.sh'", "'base-pmaports/**'"):
                    self.assertIn(part, k)

    def test_lf_and_gitattributes(self):
        self.assertEqual(RAW.count(b"\r"), 0)
        with open(os.path.join(REPO, ".gitattributes"), encoding="utf-8") as f:
            self.assertIn(".github/workflows/*.yml text eol=lf", f.read().splitlines())

    def test_parses_as_yaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed here")
        doc = yaml.safe_load(TEXT)
        # PyYAML reads the key "on" as True (YAML 1.1).
        self.assertEqual(set(doc.get("on", doc.get(True))), {"push", "workflow_dispatch"})
        self.assertEqual(doc["permissions"], {"contents": "read"})
        steps = doc["jobs"]["packages"]["steps"]
        self.assertTrue(all("permissions" not in s for s in steps))


if __name__ == "__main__":
    unittest.main()
