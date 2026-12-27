"""What the measuring machine saved is copied to a branch others can read, as it is made, and nothing already there
is ever changed. Every test runs against a repository made here, with a bare repository standing in for the public one."""
import contextlib
import fcntl
import hashlib
import io
import json
import lzma
import os
import shutil
import subprocess
import tempfile
import unittest

from unittest import mock

from provbench import publish, run, verify
from tests.test_verify import PROTOCOL, hour_line, write_slot

H = ["2027-01-11T%02d" % i for i in range(3, 9)]     # six hours in a row; H[2] is the slot the other tests write
SLOT = H[2]
QUIET = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")


def git(repo, *args, ok=True):
    done = subprocess.run(("git", "-C", repo) + args, env=QUIET, capture_output=True, text=True)
    if ok and done.returncode:
        raise AssertionError("git %s: %s" % (" ".join(args), done.stderr))
    return done.stdout.strip()


def add_line(data, line):
    os.makedirs(data, exist_ok=True)
    with open(os.path.join(data, "hours.jsonl"), "a") as f:
        f.write(json.dumps(line) + "\n")


def begun(data, slot):
    """A slot in progress: its line in the log says it started, its folder holds the rows written so far, and it has no closing line yet."""
    folder = write_slot(data, slot=slot, log=False)
    os.remove(os.path.join(folder, "manifest.json"))
    add_line(data, dict(hour_line(slot), started=True))
    return folder


class Published(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.remote = os.path.join(self.root, "public.git")
        subprocess.run(("git", "init", "-q", "--bare", "-b", "main", self.remote), env=QUIET, check=True)
        self.repo = os.path.join(self.root, "box")
        subprocess.run(("git", "init", "-q", "-b", "main", self.repo), env=QUIET, check=True)
        os.makedirs(os.path.join(self.repo, "provbench"))
        for name, text in (("provbench/code.py", "FROZEN = True\n"), (".gitignore", "data/slots/*/rows.jsonl\ndata/slots/*/*.tmp\n"), ("PROTOCOL.md", "the method\n")):
            with open(os.path.join(self.repo, name), "w") as f:
                f.write(text)
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=someone", "-c", "user.email=someone@example.invalid", "commit", "-q", "-m", "the frozen code")
        git(self.repo, "remote", "add", "origin", self.remote)
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "checkout", "-q", "-b", "slots")
        self.frozen = git(self.repo, "rev-parse", "HEAD")
        self.data = os.path.join(self.repo, "data", "slots")

    def push(self, **more):
        return publish.publish(self.repo, self.data, **more)

    def public(self, ref="slots"):
        """The paths the public branch holds, as a set; empty when the branch does not exist."""
        listed = git(self.remote, "ls-tree", "-r", "--name-only", ref, ok=False)
        return set(listed.splitlines()) if listed else set()

    def shown(self, path, ref="slots"):
        return subprocess.run(("git", "-C", self.remote, "show", "%s:%s" % (ref, path)), env=QUIET, capture_output=True, check=True).stdout

    def history(self, ref="slots"):
        return git(self.remote, "log", "--reverse", "--format=%s", "%s..%s" % (self.frozen, ref)).splitlines()

    def test_an_hour_that_is_no_slot_publishes_its_line_of_the_log_and_nothing_else(self):
        add_line(self.data, hour_line(H[0], due=False))
        got = self.push()
        self.assertEqual((got["pushed"], got["error"]), (True, None))
        self.assertEqual(self.public() - self.public("main"), {"data/slots/hours.jsonl"})
        self.assertEqual(json.loads(self.shown("data/slots/hours.jsonl").decode())["hour"], H[0])
        self.assertEqual(self.history(), ["hours log to %s" % H[0]])
        self.assertEqual(git(self.remote, "rev-parse", "slots"), git(self.repo, "rev-parse", "HEAD"))

    def test_the_branch_grows_from_the_commit_of_the_code_that_measured(self):
        add_line(self.data, hour_line(H[0], due=False))
        self.push()
        self.assertEqual(git(self.remote, "merge-base", "main", "slots"), self.frozen)
        self.assertEqual(self.shown("provbench/code.py"), b"FROZEN = True\n")
        self.assertEqual(git(self.remote, "rev-parse", "main"), self.frozen)        # the branch of the documents is never pushed to

    def test_a_slot_that_has_begun_publishes_its_line_and_none_of_its_folder(self):
        begun(self.data, SLOT)
        got = self.push()
        self.assertEqual((got["pushed"], got["slots"]), (True, []))
        self.assertEqual(self.public() - self.public("main"), {"data/slots/hours.jsonl"})
        self.assertFalse(os.path.exists(os.path.join(self.data, SLOT, publish.PACKED)))      # nothing is packed while the rows are still being written
        self.assertEqual(self.history(), ["hours log to %s" % SLOT])

    def test_a_slot_that_has_ended_publishes_its_manifest_its_listings_and_its_rows_packed(self):
        folder = write_slot(self.data, slot=SLOT)
        got = self.push()
        self.assertEqual((got["pushed"], got["slots"], got["error"]), (True, [SLOT], None))
        there = "data/slots/%s/" % SLOT
        self.assertEqual(self.public() - self.public("main"),
                         {"data/slots/hours.jsonl", there + "manifest.json", there + "listings/a__m.json", there + publish.PACKED})
        with open(os.path.join(folder, "manifest.json"), "rb") as f:
            self.assertEqual(self.shown(there + "manifest.json"), f.read())                 # byte for byte: the closing line states this file's digest
        with open(os.path.join(folder, "rows.jsonl"), "rb") as f:
            raw = f.read()
        self.assertEqual(lzma.decompress(self.shown(there + publish.PACKED)), raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), json.loads(self.shown(there + "manifest.json"))["rows_sha256"])
        self.assertEqual(self.history(), ["hours log to %s; slot %s" % (SLOT, SLOT)])

    def test_a_copy_fetched_from_the_branch_and_unpacked_passes_every_check(self):
        write_slot(self.data, slot=SLOT)
        self.push()
        copy = os.path.join(self.root, "reader")
        subprocess.run(("git", "clone", "-q", "-b", "slots", self.remote, copy), env=QUIET, check=True)
        data = os.path.join(copy, "data", "slots")
        self.assertFalse(os.path.exists(os.path.join(data, SLOT, "rows.jsonl")))
        self.assertTrue(verify.slot(os.path.join(data, SLOT), PROTOCOL, verify.read_hours(data))["rows"].startswith("failed: the folder holds no rows file"))
        self.assertEqual(publish.unpack(data), [SLOT])
        got = verify.slot(os.path.join(data, SLOT), PROTOCOL, verify.read_hours(data))
        for check in verify.CHECKS:
            self.assertTrue(got[check].startswith("ok"), (check, got[check]))
        self.assertEqual(verify.objections(got, pilot=False), [])
        self.assertEqual(publish.unpack(data), [])                                          # rows already unpacked are left as they are

    def test_nothing_but_the_log_and_the_files_of_slots_is_ever_published(self):
        write_slot(self.data, slot=SLOT)
        for name, text in (("provbench/code.py", "FROZEN = False\n"), ("env", "OPENROUTER_API_KEY=not-a-real-key\n"), ("data/slots/notes.txt", "by hand\n"),
                           ("data/slots/%s/extra.json" % SLOT, "{}\n"), ("data/pilot/x/rows.jsonl", "{}\n")):
            os.makedirs(os.path.dirname(os.path.join(self.repo, name)), exist_ok=True)
            with open(os.path.join(self.repo, name), "w") as f:
                f.write(text)
        self.assertTrue(self.push()["pushed"])
        there = "data/slots/%s/" % SLOT
        self.assertEqual(self.public() - self.public("main"),
                         {"data/slots/hours.jsonl", there + "manifest.json", there + "listings/a__m.json", there + publish.PACKED})
        self.assertEqual(self.shown("provbench/code.py"), b"FROZEN = True\n")               # a file of the code changed on the machine is not published as the code
        self.assertNotIn(b"not-a-real-key", subprocess.run(("git", "-C", self.remote, "log", "-p", "slots"), env=QUIET, capture_output=True).stdout)

    def test_the_rows_as_the_runner_wrote_them_are_never_published_unpacked(self):
        """A full slot's rows are about 70 MB, and the host refuses a file over 100 MB: the packed copy is the one published."""
        write_slot(self.data, slot=SLOT)
        os.remove(os.path.join(self.repo, ".gitignore"))
        self.push()
        self.assertNotIn("data/slots/%s/rows.jsonl" % SLOT, self.public())

    def test_a_push_that_fails_keeps_what_was_committed_and_the_next_hour_sends_both(self):
        add_line(self.data, hour_line(H[0], due=False))
        os.rename(self.remote, self.remote + ".away")
        got = self.push()
        self.assertEqual((got["pushed"], got["committed"] is not None), (False, True))
        self.assertTrue(got["error"].startswith("push failed: "), got["error"])
        os.rename(self.remote + ".away", self.remote)
        self.assertEqual(self.public(), set())
        write_slot(self.data, slot=H[1])
        got = self.push()
        self.assertEqual((got["pushed"], got["error"]), (True, None))
        self.assertEqual(self.history(), ["hours log to %s" % H[0], "hours log to %s; slot %s" % (H[1], H[1])])

    def test_a_push_that_failed_is_sent_by_the_next_run_even_when_nothing_new_was_saved(self):
        add_line(self.data, hour_line(H[0], due=False))
        os.rename(self.remote, self.remote + ".away")
        self.assertFalse(self.push()["pushed"])
        os.rename(self.remote + ".away", self.remote)
        got = self.push()
        self.assertEqual((got["committed"], got["pushed"], got["error"]), (None, True, None))
        self.assertEqual(self.history(), ["hours log to %s" % H[0]])

    def test_a_run_with_nothing_new_makes_no_commit_and_no_push(self):
        write_slot(self.data, slot=SLOT)
        self.push()
        head = git(self.repo, "rev-parse", "HEAD")
        os.rename(self.remote, self.remote + ".away")       # a push would fail: none is tried
        got = self.push()
        self.assertEqual((got["committed"], got["pushed"], got["error"]), (None, False, None))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)

    def test_a_branch_someone_else_pushed_to_is_never_overwritten(self):
        add_line(self.data, hour_line(H[0], due=False))
        self.push()
        other = os.path.join(self.root, "other")
        subprocess.run(("git", "clone", "-q", "-b", "slots", self.remote, other), env=QUIET, check=True)
        with open(os.path.join(other, "by-hand.txt"), "w") as f:
            f.write("x\n")
        git(other, "add", "by-hand.txt")
        git(other, "-c", "user.name=someone", "-c", "user.email=someone@example.invalid", "commit", "-q", "-m", "by hand")
        git(other, "push", "-q", "origin", "slots")
        theirs = git(self.remote, "rev-parse", "slots")
        add_line(self.data, hour_line(H[1], due=False))
        got = self.push()
        self.assertEqual(got["pushed"], False)
        self.assertTrue(got["error"].startswith("push failed: "), got["error"])
        self.assertEqual(git(self.remote, "rev-parse", "slots"), theirs)                    # nothing was forced
        self.assertEqual(git(self.repo, "log", "--format=%s", "-1"), "hours log to %s" % H[1])     # and nothing of this machine's was dropped or rewritten

    def test_no_command_it_runs_can_rewrite_what_is_public(self):
        ran = []
        real = publish._git

        def watch(repo, *args, **more):
            ran.append(args)
            return real(repo, *args, **more)
        write_slot(self.data, slot=SLOT)
        with mock.patch.object(publish, "_git", watch):
            self.push()
        words = [w for args in ran for w in args]
        self.assertIn("push", words)
        for banned in ("--force", "-f", "--force-with-lease", "--amend", "rebase", "reset", "pull", "fetch", "merge", "checkout", "--delete", "-A", "--all", "-a"):
            self.assertNotIn(banned, words)
        self.assertFalse([w for w in words if w.startswith("+") or w.startswith(":")])       # no forced and no deleting refspec
        self.assertIn("HEAD:refs/heads/slots", words)

    def test_a_file_once_published_is_never_packed_or_committed_again(self):
        folder = write_slot(self.data, slot=SLOT)
        self.push()
        first = self.shown("data/slots/%s/%s" % (SLOT, publish.PACKED))
        with open(os.path.join(folder, "rows.jsonl"), "a") as f:
            f.write("{}\n")                                # the machine's own copy changed afterwards
        add_line(self.data, hour_line(H[3], due=False))
        self.push()
        self.assertEqual(self.shown("data/slots/%s/%s" % (SLOT, publish.PACKED)), first)
        self.assertEqual(self.history()[-1], "hours log to %s" % H[3])

    def test_a_slot_that_died_is_published_as_it_lies_once_a_later_hour_is_in_the_log(self):
        folder = begun(self.data, SLOT)
        self.push()
        add_line(self.data, hour_line(H[3], due=False))     # the next hour was checked: the slot's hour is over and it left no closing line
        got = self.push()
        self.assertEqual(got["slots"], [SLOT])
        there = "data/slots/%s/" % SLOT
        self.assertEqual(self.public() - self.public("main"), {"data/slots/hours.jsonl", there + "listings/a__m.json", there + publish.PACKED})
        with open(os.path.join(folder, "rows.jsonl"), "rb") as f:
            self.assertEqual(lzma.decompress(self.shown(there + publish.PACKED)), f.read())
        self.assertEqual(self.history()[-1], "hours log to %s; slot %s" % (H[3], SLOT))

    def test_a_log_changed_anywhere_but_at_its_end_is_published_and_the_commit_says_so(self):
        add_line(self.data, hour_line(H[0], due=False))
        add_line(self.data, hour_line(H[1], due=False))
        self.push()
        with open(os.path.join(self.data, "hours.jsonl")) as f:
            lines = f.read().splitlines()
        with open(os.path.join(self.data, "hours.jsonl"), "w") as f:
            f.write(lines[1] + "\n" + json.dumps(hour_line(H[2], due=False)) + "\n")       # the first hour's line was taken out
        got = self.push()
        self.assertEqual(got["pushed"], True)
        self.assertEqual(self.history()[-1], "hours log to %s; THE LOG WAS CHANGED OTHER THAN AT ITS END" % H[2])
        self.assertIn(H[0], git(self.remote, "show", "slots~1:data/slots/hours.jsonl"))     # what was public stays in the branch's history

    def test_it_refuses_to_publish_from_another_branch_than_the_one_it_pushes_to(self):
        add_line(self.data, hour_line(H[0], due=False))
        git(self.repo, "checkout", "-q", "main")
        with self.assertRaises(publish.Refused) as refused:
            self.push()
        self.assertIn("is on the branch main", str(refused.exception))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.frozen)
        self.assertEqual(self.public(), set())

    def test_the_commits_are_the_machines_own_and_name_nobody(self):
        write_slot(self.data, slot=SLOT)
        self.push()
        self.assertEqual(git(self.remote, "log", "-1", "--format=%an <%ae> | %cn <%ce>", "slots"),
                         "provbench server <server@provbench.invalid> | provbench server <server@provbench.invalid>")
        body = git(self.remote, "log", "-1", "--format=%B", "slots")
        self.assertEqual(body.splitlines()[0], "hours log to %s; slot %s" % (SLOT, SLOT))
        for word in (os.path.basename(os.path.expanduser("~")), self.root, "@"):
            self.assertNotIn(word, body)

    def test_a_second_run_waits_for_the_first_instead_of_running_beside_it(self):
        add_line(self.data, hour_line(H[0], due=False))
        with open(publish.lock_path(self.repo), "a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.assertRaises(publish.Refused) as refused:
                self.push(wait=0.2)
            self.assertIn("another run", str(refused.exception))
        self.assertTrue(self.push(wait=0.2)["pushed"])

    def test_the_command_says_what_it_did_and_ends_with_a_code_the_scheduler_can_read(self):
        def command(*argv):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = publish.main(list(argv))
            return code, out.getvalue() + err.getvalue()
        add_line(self.data, hour_line(H[0], due=False))
        code, said = command("push", "--repo", self.repo)
        self.assertEqual((code, said.strip()), (0, "published: hours log to %s" % H[0]))
        code, said = command("push", "--repo", self.repo)
        self.assertEqual((code, said.strip()), (0, "nothing new to publish"))
        add_line(self.data, hour_line(H[1], due=False))
        os.rename(self.remote, self.remote + ".away")
        code, said = command("push", "--repo", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("push failed: ", said)
        self.assertIn("kept on this machine and sent by the next run", said)
        os.rename(self.remote + ".away", self.remote)
        git(self.repo, "checkout", "-q", "main")
        code, said = command("push", "--repo", self.repo)
        self.assertEqual(code, 2)
        self.assertIn("refused: ", said)
        git(self.repo, "checkout", "-q", "slots")
        write_slot(self.data, slot=SLOT)
        self.assertEqual(command("push", "--repo", self.repo)[0], 0)
        copy = os.path.join(self.root, "reader")
        subprocess.run(("git", "clone", "-q", "-b", "slots", self.remote, copy), env=QUIET, check=True)
        code, said = command("unpack", os.path.join(copy, "data", "slots"))
        self.assertEqual((code, said.strip()), (0, "unpacked the rows of 1 slot: %s" % SLOT))
        self.assertTrue(os.path.exists(os.path.join(copy, "data", "slots", SLOT, "rows.jsonl")))


class Packed(unittest.TestCase):
    def test_a_packed_file_cut_short_is_never_left_under_the_published_name(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        folder = write_slot(root, slot=SLOT)

        def dies(*a, **k):
            raise OSError("the disk is full")
        with mock.patch.object(publish.os, "replace", dies):
            with self.assertRaises(OSError):
                publish.pack(folder)
        self.assertFalse(os.path.exists(os.path.join(folder, publish.PACKED)))
        self.assertTrue(publish.pack(folder))
        self.assertFalse(publish.pack(folder))               # packed once
        self.assertEqual([n for n in os.listdir(folder) if n.endswith(".tmp")], [])

    def test_a_folder_with_no_rows_is_packed_as_nothing(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        os.makedirs(os.path.join(root, SLOT))
        self.assertFalse(publish.pack(os.path.join(root, SLOT)))
        self.assertEqual(os.listdir(os.path.join(root, SLOT)), [])

    def test_publishing_code_is_in_neither_fingerprint_and_reads_no_key(self):
        """It makes no request and no table, so neither the measuring nor the analysis fingerprint covers it; and it
        must never see the paying account's key."""
        self.assertNotIn("publish.py", run.MEASURING + run.ANALYSIS)
        with open(publish.__file__) as f:
            text = f.read()
        self.assertNotIn("OPENROUTER", text)
        self.assertNotIn("urllib", text)


if __name__ == "__main__":
    unittest.main()
