"""Run the pull request summary on small temporary Git repositories."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from pull_request import main, report

OLD = "impl A {\n    pub fn f(&self) -> u8\n        ensures { result ≡ 1 }\n    { 1 }\n}\n"


class PullRequestTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.git("init", "-q")
        (self.repo / "a.rt").write_text(OLD, encoding="utf-8")
        (self.repo / "gone.rt").write_text("fn g() requires { ⊤ } {}\n", encoding="utf-8")
        self.base = self.commit()

    def git(self, *args):
        command = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        command += ["-c", "commit.gpgsign=false", *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def write(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8")

    def test_body_edits_and_plain_helpers_need_no_review(self):
        self.write("a.rt", OLD.replace("{ 1 }\n}", "{ 2 - 1 }\n    fn helper() {}\n}"))
        text, changed, unreadable = report(self.repo, self.base, self.commit())
        self.assertEqual((changed, unreadable), (0, 0))
        self.assertIn("No contract changes in 1 changed", text)

    def test_lost_guarantees_and_deleted_files_are_shown(self):
        self.write("a.rt", OLD.replace("        ensures { result ≡ 1 }\n", ""))
        (self.repo / "gone.rt").unlink()
        text, changed, _ = report(self.repo, self.base, self.commit())
        self.assertEqual(changed, 2)
        self.assertIn("-    3  ensures { result ≡ 1 }", text)
        self.assertIn("@@ g removed @@", text)

    def test_renames_are_followed(self):
        (self.repo / "a.rt").rename(self.repo / "b c.rt")
        _, changed, unreadable = report(self.repo, self.base, self.commit())
        self.assertEqual((changed, unreadable), (0, 0))

    def test_changes_on_the_base_branch_are_left_out(self):
        self.write("a.rt", OLD.replace("≡ 1", "≡ 2"))
        newer_base = self.commit()
        self.git("checkout", "-q", "-b", "topic", self.base)
        self.write("new.rt", "fn n() ensures { ⊤ } {}\n")
        text, changed, _ = report(self.repo, newer_base, self.commit())
        self.assertEqual(changed, 1)
        self.assertNotIn("≡ 2", text)

    def test_unreadable_files_are_never_a_pass(self):
        self.write("a.rt", "fn broken( {\n")
        head = self.commit()
        text, changed, unreadable = report(self.repo, self.base, head)
        self.assertEqual((changed, unreadable), (0, 1))
        self.assertIn("could not be read", text)
        self.assertEqual(main([self.base, head, "--repo", str(self.repo)]), 0)
        self.assertEqual(main([self.base, head, "--repo", str(self.repo), "--fail-on-change"]), 1)

    def test_source_text_cannot_close_the_code_block(self):
        self.write("a.rt", OLD.replace("≡ 1", "≡ 2 -- ```\n"))
        text, _, _ = report(self.repo, self.base, self.commit())
        self.assertIn("````diff", text)

    def test_unknown_commits_are_errors(self):
        self.assertEqual(main([self.base, "0" * 40, "--repo", str(self.repo)]), 2)


if __name__ == "__main__":
    unittest.main()
