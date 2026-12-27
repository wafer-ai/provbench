"""Copies what the hourly command saved to a branch others can read, as it is made.

    python3 -m provbench.publish push                 # on the measuring machine, after every line the hours log gains
    python3 -m provbench.publish unpack data/slots    # for a reader: the rows of every fetched slot, as the runner wrote them

`push` commits the hours log and the files of every slot whose hour is over, and pushes the commit to one branch of
the public repository. It adds; it never changes or removes what the branch already holds: it does not force a push,
amend a commit, fetch or merge, and a push the host refuses is left refused. What a push could not send stays
committed on the machine and goes with the next run.

A slot's line in the log is written before its first request, so the line is public while the slot is still running.
The slot's own files follow when its closing line is in the log, or, for a slot that died and left none, when the log
has a later hour. The rows are published packed (`rows.jsonl.xz`): a full slot's rows are about 70 MB as written and
the host refuses a file over 100 MB. The manifest and the closing line state the digest of the rows as written, so
`unpack` gives back the file every check reads.

This file makes no request to the router, reads no key, and builds no table. It is in neither fingerprint: the
measuring fingerprint covers the files that make the rows and the analysis fingerprint the files that read them."""
import argparse
import fcntl
import lzma
import os
import subprocess
import sys
import time

from . import run

PACKED = "rows.jsonl.xz"
BRANCH = "slots"
REMOTE = "origin"
NAME, EMAIL = "provbench server", "server@provbench.invalid"   # the machine's own name on its commits: no person's, and no address that exists
PUSH_SECONDS = 300       # a push still running after this long is given up; the commit stays and the next run sends it
LOCK_SECONDS = 600       # how long a run waits for one already in progress (packing a full slot's rows takes under a minute)
CHANGED = "THE LOG WAS CHANGED OTHER THAN AT ITS END"


class Refused(Exception):
    pass


def _git(repo, *args, timeout=60, data=False):
    """Runs git in `repo` and returns (exit code, what it printed, what it complained of). It never asks at a terminal,
    and it reads nobody's own git settings: what it does is the same on every machine."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    try:
        done = subprocess.run(("git", "-C", repo) + args, env=env, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, b"" if data else "", "no answer within %d seconds" % timeout
    except OSError as e:
        return 127, b"" if data else "", str(e)
    return done.returncode, done.stdout if data else done.stdout.decode("utf-8", "replace").strip(), done.stderr.decode("utf-8", "replace").strip()


def _must(repo, *args, **more):
    code, out, err = _git(repo, *args, **more)
    if code:
        raise Refused("git %s: %s" % (args[0], err or out or "exit %d" % code))
    return out


def lock_path(repo):
    return os.path.join(_must(repo, "rev-parse", "--absolute-git-dir"), "provbench-publish.lock")


def pack(folder):
    """Writes the packed copy of a slot's rows beside them, once. True when it wrote one. A copy that exists is left as
    it is, whatever has happened to the rows since: what was published is not made again. The copy is written under
    another name and renamed, so a run that dies leaves no half-written file under the published name."""
    raw, packed = os.path.join(folder, "rows.jsonl"), os.path.join(folder, PACKED)
    if os.path.exists(packed) or not os.path.exists(raw):
        return False
    tmp = packed + ".tmp"
    try:
        with open(raw, "rb") as src, lzma.open(tmp, "wb", preset=6) as dst:
            for piece in iter(lambda: src.read(1 << 20), b""):
                dst.write(piece)
        os.replace(tmp, packed)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return True


def unpack(data):
    """For a reader of the public branch: writes `rows.jsonl` in every slot folder under `data` (or in `data`, when it
    is one slot's folder) that holds the packed rows and not the rows. Returns the slots it unpacked. Rows that are
    there are left alone; whether they are the rows the slot wrote is the checks' to say (`python3 -m provbench.verify`)."""
    folders = [data] if os.path.exists(os.path.join(data, PACKED)) else sorted(
        os.path.join(data, name) for name in os.listdir(data) if os.path.exists(os.path.join(data, name, PACKED)))
    done = []
    for folder in folders:
        raw = os.path.join(folder, "rows.jsonl")
        if os.path.exists(raw):
            continue
        tmp = raw + ".tmp"
        try:
            with lzma.open(os.path.join(folder, PACKED), "rb") as src, open(tmp, "wb") as dst:
                for piece in iter(lambda: src.read(1 << 20), b""):
                    dst.write(piece)
            os.replace(tmp, raw)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        done.append(os.path.basename(os.path.normpath(folder)))
    return done


def over(data):
    """The slots under `data` whose hour is over, oldest first: the log has their closing line, or it has a later hour
    (a slot ends within its hour, so one with no closing line by then died). A slot still running is not among them."""
    lines = run.hours(data)
    last = max([line["hour"] for line in lines if isinstance(line.get("hour"), str)] or [""])
    closed = {line.get("hour") for line in lines if line.get("finished")}
    try:
        names = sorted(os.listdir(data))
    except FileNotFoundError:
        return []
    return [name for name in names if os.path.isdir(os.path.join(data, name)) and (name in closed or name < last)]


def _paths(data, slots):
    """What may be published, and nothing else on the machine ever is: the hours log, and of each slot that is over its
    manifest, its saved listings and its packed rows."""
    found = [os.path.join(data, run.HOURS)] if os.path.exists(os.path.join(data, run.HOURS)) else []
    for slot in slots:
        for name in ("manifest.json", "listings", PACKED):
            if os.path.exists(os.path.join(data, slot, name)):
                found.append(os.path.join(data, slot, name))
    return found


def _log_grew(repo, data):
    """False when the log committed last is not the beginning of the log as it now is: a line was changed or taken
    out. True when it only grew, and when none was committed yet."""
    path = os.path.join(data, run.HOURS)
    inside = os.path.relpath(os.path.realpath(path), os.path.realpath(_must(repo, "rev-parse", "--show-toplevel"))).replace(os.sep, "/")
    code, before, _ = _git(repo, "show", "HEAD:" + inside, data=True)
    if code:
        return True
    try:
        with open(path, "rb") as f:
            return f.read().startswith(before)
    except OSError:
        return False


def publish(repo, data=None, remote=REMOTE, branch=BRANCH, wait=LOCK_SECONDS):
    """Commits what is new of the hours log and of the slots that are over, and pushes the branch. Returns what it did:
    `committed` (the commit, or None when nothing was new), `subject` (its first line), `slots` (the slots whose files
    the commit added), `pushed`, and `error` (why a push did not go through, or None). Refused, with nothing done, when
    the repository is not on `branch` (what is committed here must be what is pushed there) and when another run is in
    progress for longer than `wait` seconds."""
    data = os.path.realpath(data or os.path.join(repo, "data", "slots"))     # as git names it, whatever links lead to it
    on = _must(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if on != branch:
        raise Refused("the repository is on the branch %s and this publishes to %s: nothing was committed or pushed" % (on, branch))
    with open(lock_path(repo), "a+") as held:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= until:
                    raise Refused("another run is publishing from this repository and did not end within %s seconds" % wait)
                time.sleep(0.05)
        slots = over(data)
        for slot in slots:
            pack(os.path.join(data, slot))
        grew = _log_grew(repo, data)
        paths = _paths(data, slots)
        if paths:
            _must(repo, "add", "--", *paths)                 # by name: nothing else in the folder or on the machine is ever staged
        staged = _must(repo, "diff", "--cached", "--name-only").splitlines()
        top = os.path.realpath(_must(repo, "rev-parse", "--show-toplevel"))
        inside = os.path.relpath(data, top).replace(os.sep, "/")
        added = sorted({name[len(inside) + 1:].split("/")[0] for name in staged if name.startswith(inside + "/") and name != inside + "/" + run.HOURS})
        committed = subject = None
        if staged:
            lines = run.hours(data)
            last = max([line["hour"] for line in lines if isinstance(line.get("hour"), str)] or ["nothing"])
            subject = "hours log to %s%s%s" % (last, "".join("; slot %s" % slot for slot in added), "" if grew else "; " + CHANGED)
            _must(repo, "-c", "user.name=" + NAME, "-c", "user.email=" + EMAIL, "-c", "commit.gpgsign=false", "commit", "--quiet", "--no-verify", "-m", subject,
                  "--", *staged)
            committed = _must(repo, "rev-parse", "HEAD")
        head = _must(repo, "rev-parse", "HEAD")
        code, sent, _ = _git(repo, "rev-parse", "--verify", "--quiet", "refs/remotes/%s/%s" % (remote, branch))
        if not committed and code == 0 and sent == head:
            return {"committed": None, "subject": None, "slots": [], "pushed": False, "error": None}
        code, out, err = _git(repo, "push", "--quiet", remote, "HEAD:refs/heads/" + branch, timeout=PUSH_SECONDS)
        if code:
            return {"committed": committed, "subject": subject, "slots": added, "pushed": False,
                    "error": "push failed: %s" % " ".join((err or out or "exit %d" % code).split())}
        _must(repo, "update-ref", "refs/remotes/%s/%s" % (remote, branch), head)
        return {"committed": committed, "subject": subject, "slots": added, "pushed": True, "error": None}


def main(argv=None):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = argparse.ArgumentParser(prog="provbench.publish")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("push", help="on the measuring machine: commit what is new and push it")
    s.add_argument("--repo", default=here)
    s.add_argument("--data", default=None, help="default: data/slots in the repository")
    s.add_argument("--remote", default=REMOTE)
    s.add_argument("--branch", default=BRANCH)
    u = sub.add_parser("unpack", help="for a reader: write rows.jsonl beside every packed rows file")
    u.add_argument("data", help="a folder of slots, or one slot's folder")
    a = p.parse_args(argv)
    if a.cmd == "unpack":
        done = unpack(a.data)
        print("unpacked the rows of %d slot%s%s" % (len(done), "" if len(done) == 1 else "s", ": " + ", ".join(done) if done else ""))
        return 0
    try:
        got = publish(a.repo, a.data, a.remote, a.branch)
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    if got["error"]:
        print("%s. What was committed is kept on this machine and sent by the next run." % got["error"], file=sys.stderr)
        return 1
    print("published: %s" % (got["subject"] or "what an earlier run could not send") if got["pushed"] else "nothing new to publish")
    return 0


if __name__ == "__main__":
    sys.exit(main())
