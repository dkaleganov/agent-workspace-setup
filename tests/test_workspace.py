"""Offline unit tests for workspace.py. Standard library only.

Every test builds its own workspace in a temporary folder and points HOME there,
so nothing outside that folder is ever read or written.
"""
import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO / "skills" / "agent-workspace-setup"
SCRIPT = SKILL_DIR / "scripts" / "workspace.py"

spec = importlib.util.spec_from_file_location("workspace", SCRIPT)
ws = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ws)


def run(*argv):
    """Run one command in-process. Returns (exit code, output)."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        try:
            code = ws.main([str(arg) for arg in argv])
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 2
    return code, buffer.getvalue()


def manifest(root):
    """Every file's hash and every folder's name under root."""
    found = {}
    for current, folders, files in os.walk(str(root)):
        for name in folders:
            found[os.path.relpath(os.path.join(current, name), str(root)) + "/"] = "dir"
        for name in files:
            path = os.path.join(current, name)
            with open(path, "rb") as handle:
                found[os.path.relpath(path, str(root))] = hashlib.sha256(handle.read()).hexdigest()
    return found


class Blind:
    """A module as the script sees it, with some names changed. Everything else is the real thing."""

    def __init__(self, real, **changed):
        self.__dict__.update(changed, real=real)

    def __getattr__(self, name):
        return getattr(self.real, name)


class Short:
    """A file that takes only the start of what is written to it: a write that comes up short, with no error."""

    def __init__(self, handle):
        self.handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.handle.close()
        return False

    def write(self, body):
        self.handle.write(body[:20])


def no_link_shows():
    """The os module for the script, with no link showing as one: the way a junction on Windows doesn't."""
    return Blind(os, path=Blind(os.path, islink=lambda path: False))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aws-test-")).resolve()
        self.drive = self.tmp / "Drive"
        self.fake_home = self.tmp / "userhome"
        self.drive.mkdir()
        self.fake_home.mkdir()
        names = ("HOME", "USERPROFILE", "AGENT_WORKSPACE_HOST", "CLAUDE_CONFIG_DIR", "CODEX_HOME")
        self.saved = {name: os.environ.get(name) for name in names}
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("CODEX_HOME", None)
        os.environ["HOME"] = str(self.fake_home)
        os.environ["USERPROFILE"] = str(self.fake_home)
        os.environ["AGENT_WORKSPACE_HOST"] = "testbox"
        self.cwd = os.getcwd()
        os.chdir(str(self.tmp))
        self.home = self.drive / "90_AI-Agents"

    def tearDown(self):
        os.chdir(self.cwd)
        for name, value in self.saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def answers(self, **extra):
        data = {
            "location": str(self.drive),
            "owner": "Ana Lopez",
            "work": [
                {"title": "Website relaunch", "kind": "project", "purpose": "Relaunch the company website."},
                {"title": "Bookkeeping", "kind": "area"},
            ],
        }
        data.update(extra)
        path = self.tmp / "answers.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def build(self, **extra):
        code, output = run("setup", "--answers", self.answers(**extra))
        self.assertEqual(code, 0, output)
        return output

    def check(self, home=None):
        code, output = run("check", "--json", "--home", home or self.home)
        data = json.loads(output)
        return code, data

    def rules(self, home=None):
        return sorted({finding["rule"] for finding in self.check(home)[1]["findings"]})

    def ledger(self, home=None):
        path = (home or self.home) / "_workspace" / "ledger.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def key_of(self, folder):
        text = (folder / "HANDOFF.md").read_text(encoding="utf-8")
        return re.search(r"\*\*Key:\*\* ([0-9a-f]{6})", text).group(1)

    def project(self):
        return self.home / "91_Projects" / "91.01_Website-relaunch"


class SetupTests(Base):
    def test_dry_run_writes_nothing(self):
        answers = self.answers()
        before = manifest(self.tmp)
        code, output = run("setup", "--answers", answers, "--dry-run")
        after = manifest(self.tmp)
        self.assertEqual(code, 0, output)
        self.assertEqual(before, after)
        self.assertIn("nothing was written", output)
        self.assertIn("91.01_Website-relaunch/", output)
        self.assertIn("92.01_Bookkeeping/", output)

    def test_setup_builds_a_clean_workspace(self):
        self.build()
        for rel in ("AGENTS.md", "CLAUDE.md", "README.md", "_workspace/settings.json", "_workspace/ledger.jsonl",
                    "90_Inbox", "91_Projects/AGENTS.md", "92_Areas/AGENTS.md", "95_Data/AGENTS.md",
                    "91_Projects/91.01_Website-relaunch/AGENTS.md", "91_Projects/91.01_Website-relaunch/HANDOFF.md",
                    "92_Areas/92.01_Bookkeeping/HANDOFF.md"):
            self.assertTrue((self.home / rel).exists(), rel)
        self.assertFalse((self.home / "99_Archive").exists())  # each group keeps its own archive, made on first use
        self.assertEqual([path for path in self.home.rglob("_Archive")], [])
        code, data = self.check()
        self.assertEqual(code, 0)
        self.assertEqual(data["summary"]["error"], 0, data["findings"])
        self.assertEqual(data["summary"]["warn"], 0, data["findings"])
        self.assertEqual(len(data["work"]), 2)
        for path in self.home.rglob("*.md"):
            self.assertNotIn("{{", path.read_text(encoding="utf-8"), str(path))

    def test_work_folder_starts_with_the_six_standard_files(self):
        self.build()
        project = self.project()
        self.assertEqual(sorted(p.name for p in project.iterdir()),
                         ["AGENTS.md", "AGENT_SYNC.md", "CLAUDE.md", "DECISIONS.md", "HANDOFF.md", "README.md"])
        self.assertTrue((project / "CLAUDE.md").read_text(encoding="utf-8").startswith("@AGENTS.md\n"))
        self.assertTrue((self.home / "91_Projects" / "CLAUDE.md").is_file())
        readme = (project / "README.md").read_text(encoding="utf-8")
        self.assertIn("**Number:** " + project.name.split("_")[0], readme)
        self.assertIn("](../../README.md)", readme)
        self.assertIn("](../../AGENTS.md)", readme)
        self.assertTrue((project / "DECISIONS.md").read_text(encoding="utf-8").startswith("# Decisions: "))
        self.assertTrue((project / "AGENT_SYNC.md").read_text(encoding="utf-8").startswith("# Agent sync: "))
        agents = (project / "AGENTS.md").read_text(encoding="utf-8")
        for name in ("../../AGENTS.md", "README.md", "HANDOFF.md", "DECISIONS.md", "AGENT_SYNC.md"):
            self.assertIn(name, agents)

    def test_the_preview_lists_the_six_standard_files(self):
        code, output = run("setup", "--answers", self.answers(), "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("the six standard files  · Active  (new)", output)
        self.assertIn("README.md, HANDOFF.md, DECISIONS.md, AGENT_SYNC.md, AGENTS.md, CLAUDE.md.", output)
        self.assertEqual(output.count("```"), 2)

    def test_check_says_when_the_map_is_out_of_date_and_map_fixes_it(self):
        self.build()
        handoff = self.project() / "HANDOFF.md"
        text = handoff.read_text(encoding="utf-8")
        handoff.write_text(re.sub(r"\*\*Purpose:\*\* [^·]*·", "**Purpose:** Finish with the old site switched off. ·", text, count=1),
                           encoding="utf-8")
        readme = self.project() / "README.md"
        readme.write_text(re.sub(r"(?m)^\*\*Purpose:\*\* .*$", "**Purpose:** Finish with the old site switched off.",
                                 readme.read_text(encoding="utf-8"), count=1), encoding="utf-8")
        code, data = self.check()
        hits = [finding for finding in data["findings"] if finding["rule"] == "MAP003"]
        self.assertEqual(len(hits), 1, data["findings"])
        self.assertEqual(hits[0]["severity"], "info")
        code, output = run("map", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("Finish with the old site switched off.", (self.home / "README.md").read_text(encoding="utf-8"))
        code, data = self.check()
        self.assertEqual([finding["rule"] for finding in data["findings"]], [])

    def test_a_private_folder_given_as_a_full_path_is_recorded_the_portable_way(self):
        private = self.home.parent / "Private"
        private.mkdir()
        self.build(private=[str(private)])
        settings = json.loads((self.home / "_workspace" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["private"], ["../Private"])
        self.assertIn("`../Private`", (self.home / "AGENTS.md").read_text(encoding="utf-8"))

    def test_a_private_folder_given_as_a_session_path_is_refused(self):
        code, output = run("setup", "--answers", self.answers(private=["/sessions/abc/mnt/Drive/Private"]), "--dry-run")
        self.assertNotEqual(code, 0, output)
        self.assertIn("only inside this session", output)

    def test_check_names_a_missing_standard_file(self):
        self.build()
        (self.project() / "DECISIONS.md").unlink()
        (self.project() / "README.md").unlink()
        code, data = self.check()
        hits = [finding for finding in data["findings"] if finding["rule"] == "WRK005"]
        self.assertEqual(len(hits), 1, data["findings"])
        self.assertIn("README.md", hits[0]["message"])
        self.assertIn("DECISIONS.md", hits[0]["message"])
        self.assertEqual(hits[0]["severity"], "info")
        self.assertEqual(data["summary"]["error"], 0, data["findings"])

    def test_second_run_adds_nothing_and_keeps_edits(self):
        self.build()
        handoff = self.project() / "HANDOFF.md"
        handoff.write_text(handoff.read_text(encoding="utf-8") + "\nOwner's note.\n", encoding="utf-8")
        before = manifest(self.home)
        output = self.build()
        self.assertEqual(before, manifest(self.home))
        self.assertIn("Nothing new was needed", output)
        self.assertIn("Owner's note.", handoff.read_text(encoding="utf-8"))

    def test_a_place_with_a_workspace_is_reused_not_doubled(self):
        self.build()
        self.build()
        self.assertEqual([p.name for p in self.drive.iterdir() if p.is_dir()], ["90_AI-Agents"])
        code, output = run("init", "--path", self.drive)
        self.assertIn("already in", output)

    def test_second_run_adds_only_new_work(self):
        self.build()
        self.build(home=str(self.home), work=[{"title": "Website relaunch"}, {"title": "Roof repair"}])
        self.assertTrue((self.home / "91_Projects" / "91.02_Roof-repair" / "HANDOFF.md").is_file())
        self.assertEqual(len(list((self.home / "91_Projects").glob("91.*"))), 2)

    def test_home_number_is_the_owners_choice(self):
        self.build(home_number=10, home_name="AI")
        home = self.drive / "10_AI"
        for name in ("10_Inbox", "11_Projects", "12_Areas", "15_Data"):
            self.assertTrue((home / name).is_dir(), name)
        self.assertFalse((home / "19_Archive").exists())
        self.assertTrue((home / "11_Projects" / "11.01_Website-relaunch").is_dir())
        self.assertTrue((home / "12_Areas" / "12.01_Bookkeeping").is_dir())
        code, data = self.check(home)
        self.assertEqual((code, data["summary"]["error"], data["summary"]["warn"]), (0, 0, 0), data["findings"])

    def test_suggested_number_fits_the_folders_around(self):
        self.assertEqual(ws.suggest_number(self.drive)[0], 90)
        (self.drive / "10_Business").mkdir()
        self.assertEqual(ws.suggest_number(self.drive)[0], 90)
        (self.drive / "90_Old").mkdir()
        self.assertEqual(ws.suggest_number(self.drive)[0], 80)

    def test_invalid_answers_change_nothing_and_say_why(self):
        before = manifest(self.tmp)
        path = self.tmp / "bad.json"
        path.write_text(json.dumps({"location": str(self.drive), "home_number": 95,
                                    "work": [{"kind": "project"}]}), encoding="utf-8")
        code, output = run("setup", "--answers", path)
        self.assertEqual(code, 1)
        self.assertIn("home_number", output)
        self.assertIn("**Next:**", output)
        path.unlink()
        self.assertEqual(before, manifest(self.tmp))

    def test_documents_stay_untouched_and_are_recorded_by_path(self):
        papers = self.drive / "Website files"
        papers.mkdir()
        (papers / "brief.pdf").write_bytes(b"%PDF canary")
        before = manifest(papers)
        self.build(work=[{"title": "Website relaunch", "documents": [str(papers)]}])
        self.assertEqual(before, manifest(papers))
        settings = json.loads((self.home / "_workspace" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["documents"], ["../Website files"])
        self.assertIn("../Website files", (self.project() / "HANDOFF.md").read_text(encoding="utf-8"))


class SessionPathTests(Base):
    def test_a_session_only_path_is_never_recorded(self):
        home = ws.Home(self.drive / "90_AI-Agents", dict(ws.DEFAULT_SETTINGS, owner="Ana Lopez"))
        self.assertIsNone(ws.record_location(home, "/sessions/abc123/mnt/Other/Papers"))
        self.assertEqual(ws.record_location(home, str(self.drive / "Papers")), "../Papers")
        path = self.tmp / "session.json"
        path.write_text(json.dumps({"location": str(self.drive), "owner": "Ana Lopez", "work": [
            {"title": "Website relaunch", "documents": ["/sessions/abc123/mnt/Other/Papers"]}]}), encoding="utf-8")
        code, output = run("setup", "--answers", path, "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("only inside this session", output)


class NumberingTests(Base):
    def setUp(self):
        super().setUp()
        self.build()

    def new(self, title, kind="project"):
        code, output = run("new", "--home", self.home, "--title", title, "--kind", kind)
        self.assertEqual(code, 0, output)
        return output

    def test_new_takes_the_next_number_and_a_fresh_key(self):
        self.new("Roof repair")
        folder = self.home / "91_Projects" / "91.02_Roof-repair"
        self.assertTrue(folder.is_dir())
        self.assertNotEqual(self.key_of(folder), self.key_of(self.project()))
        self.assertIn("91.02", (self.home / "README.md").read_text(encoding="utf-8"))

    def test_new_dry_run_writes_nothing(self):
        before = manifest(self.home)
        code, output = run("new", "--home", self.home, "--title", "Roof repair", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(before, manifest(self.home))

    def test_numbers_are_never_reused(self):
        self.new("Roof repair")
        shutil.rmtree(str(self.home / "91_Projects" / "91.02_Roof-repair"))  # the owner deletes it by hand
        self.new("Flyer")
        self.assertTrue((self.home / "91_Projects" / "91.03_Flyer").is_dir())
        run("archive", "--home", self.home, "91.03")
        self.new("Gate")
        self.assertTrue((self.home / "91_Projects" / "91.04_Gate").is_dir())

    def test_new_stops_when_a_folder_is_not_in_the_ledger(self):
        (self.home / "91_Projects" / "91.07_Made-by-hand").mkdir()
        before = manifest(self.home)
        code, output = run("new", "--home", self.home, "--title", "Roof repair")
        self.assertEqual(code, 1)
        self.assertIn("NUM002", output)
        self.assertEqual(before, manifest(self.home))

    def test_new_stops_when_the_ledger_is_missing(self):
        (self.home / "_workspace" / "ledger.jsonl").rename(self.home / "_workspace" / "gone.txt")
        code, output = run("new", "--home", self.home, "--title", "Roof repair")
        self.assertEqual(code, 1)
        self.assertIn("LED001", output)

    def test_reconcile_adopts_a_folder_and_rebuilds_a_lost_ledger(self):
        (self.home / "_workspace" / "ledger.jsonl").rename(self.home / "_workspace" / "gone.txt")
        before = manifest(self.home)
        code, output = run("reconcile", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("nothing was changed", output)
        self.assertEqual(before, manifest(self.home))
        code, output = run("reconcile", "--home", self.home, "--apply")
        self.assertEqual(code, 0, output)
        events = self.ledger()
        self.assertEqual(events[0]["event"], "rebuilt")
        self.assertEqual({e["number"] for e in events if e["event"] == "adopted"}, {"91.01", "92.01"})
        self.assertEqual(self.check()[1]["summary"]["error"], 0)
        self.new("Roof repair")
        self.assertTrue((self.home / "91_Projects" / "91.02_Roof-repair").is_dir())

    def test_floor_continues_above_a_number_the_owner_gives(self):
        code, output = run("reconcile", "--home", self.home, "--apply", "--floor", "91=7")
        self.assertEqual(code, 0, output)
        self.new("Roof repair")
        self.assertTrue((self.home / "91_Projects" / "91.08_Roof-repair").is_dir())

    def test_two_computers_gave_out_the_same_number(self):
        self.new("Roof repair")
        first = self.home / "91_Projects" / "91.02_Roof-repair"
        # A second computer, not yet synced, also gave out 91.02.
        second = self.home / "91_Projects" / "91.02_Flyer"
        shutil.copytree(str(first), str(second))
        handoff = second / "HANDOFF.md"
        handoff.write_text(handoff.read_text(encoding="utf-8").replace(self.key_of(first), "abc123"), encoding="utf-8")
        ws.append_line(self.home / "_workspace" / "ledger.jsonl", {
            "event": "issued", "number": "91.02", "key": "abc123", "name": "Flyer", "kind": "project", "group_now": 91})
        self.assertIn("NUM001", self.rules())
        code, output = run("new", "--home", self.home, "--title", "Gate")
        self.assertEqual(code, 1, output)
        code, output = run("reconcile", "--home", self.home)
        self.assertIn("The owner picks which keeps it", output)
        self.assertIn("abc123", output)
        keep = self.key_of(first)
        code, output = run("reconcile", "--home", self.home, "--apply", "--keep", "91.02=" + keep)
        self.assertEqual(code, 0, output)
        self.assertTrue(first.is_dir())
        moved = self.home / "91_Projects" / "91.03_Flyer"
        self.assertTrue(moved.is_dir())
        self.assertEqual(self.key_of(moved), "abc123")
        self.assertEqual(self.check()[1]["summary"]["error"], 0, self.check()[1]["findings"])
        self.new("Gate")
        self.assertTrue((self.home / "91_Projects" / "91.04_Gate").is_dir())

    def test_a_second_copy_of_the_ledger_is_merged_and_kept(self):
        copy = self.home / "_workspace" / "ledger (1).jsonl"
        shutil.copy(str(self.home / "_workspace" / "ledger.jsonl"), str(copy))
        ws.append_line(copy, {"event": "issued", "number": "91.02", "key": "abc123", "name": "Flyer",
                              "kind": "project", "group_now": 91})
        self.assertIn("LED003", self.rules())
        code, output = run("reconcile", "--home", self.home, "--apply")
        self.assertEqual(code, 0, output)
        self.assertFalse(copy.exists())
        self.assertTrue((self.home / "_workspace" / "merged-ledger (1).jsonl").is_file())
        self.assertIn("abc123", {event.get("key") for event in self.ledger()})
        self.new("Gate")
        self.assertTrue((self.home / "91_Projects" / "91.03_Gate").is_dir())

    def test_a_group_stops_at_99(self):
        run("reconcile", "--home", self.home, "--apply", "--floor", "91=99")
        code, output = run("new", "--home", self.home, "--title", "One too many")
        self.assertEqual(code, 1)
        self.assertIn("full", output)

    def test_a_fresh_lock_refuses_and_a_stale_one_is_taken_over(self):
        lock = self.home / "_workspace" / "lock-testbox"
        lock.write_text("123\n", encoding="utf-8")
        code, output = run("new", "--home", self.home, "--title", "Roof repair")
        self.assertEqual(code, 1)
        self.assertIn("Another session", output)
        old = time.time() - 3600
        os.utime(str(lock), (old, old))
        self.new("Roof repair")
        self.assertFalse(lock.exists())


class MoveTests(Base):
    def setUp(self):
        super().setUp()
        self.build()

    def test_rename_keeps_the_number_and_undo_puts_it_back(self):
        code, output = run("rename", "--home", self.home, "91.01", "Company site relaunch")
        self.assertEqual(code, 0, output)
        renamed = self.home / "91_Projects" / "91.01_Company-site-relaunch"
        self.assertTrue(renamed.is_dir())
        self.assertFalse(self.project().exists())
        self.assertEqual(self.check()[1]["summary"]["error"], 0)
        code, output = run("undo", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue(self.project().is_dir())
        self.assertEqual(ws.replay(self.ledger())[0][self.key_of(self.project())]["name"], "Website-relaunch")

    def test_dry_runs_change_nothing(self):
        before = manifest(self.home)
        for argv in (["rename", "91.01", "Other"], ["move", "91.01", "--to", "area"], ["archive", "91.01"]):
            code, output = run(argv[0], "--home", self.home, *argv[1:], "--dry-run")
            self.assertEqual(code, 0, output)
            self.assertIn("nothing was changed", output)
        self.assertEqual(before, manifest(self.home))

    def test_a_project_that_becomes_ongoing_keeps_its_number(self):
        key = self.key_of(self.project())
        code, output = run("move", "--home", self.home, "91.01", "--to", "area")
        self.assertEqual(code, 0, output)
        moved = self.home / "92_Areas" / "91.01_Website-relaunch"
        self.assertTrue(moved.is_dir())
        self.assertEqual(self.key_of(moved), key)
        code, data = self.check()
        self.assertEqual(data["summary"]["error"], 0, data["findings"])
        code, output = run("new", "--home", self.home, "--title", "Roof repair")
        self.assertTrue((self.home / "91_Projects" / "91.02_Roof-repair").is_dir(), output)

    def test_archive_and_restore_keep_number_and_key(self):
        key = self.key_of(self.project())
        code, output = run("archive", "--home", self.home, "91.01")
        self.assertEqual(code, 0, output)
        archived = self.home / "91_Projects" / "_Archive" / "91.01_Website-relaunch"
        self.assertEqual(self.key_of(archived), key)
        self.assertEqual(ws.replay(self.ledger())[0][key]["state"], "archived")
        code, output = run("restore", "--home", self.home, "91.01")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.key_of(self.project()), key)
        self.assertEqual(ws.replay(self.ledger())[0][key]["state"], "active")

    def test_restore_returns_to_the_group_it_was_in(self):
        run("move", "--home", self.home, "91.01", "--to", "area")
        run("archive", "--home", self.home, "91.01")
        self.assertTrue((self.home / "92_Areas" / "_Archive" / "91.01_Website-relaunch").is_dir())
        code, output = run("restore", "--home", self.home, "91.01")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "92_Areas" / "91.01_Website-relaunch").is_dir())

    def test_undo_refuses_and_leaves_both_folders_when_the_old_place_is_taken(self):
        run("rename", "--home", self.home, "91.01", "Company site relaunch")
        self.project().mkdir()  # something took the old place
        before = manifest(self.home)
        code, output = run("undo", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("left where they are", output)
        self.assertEqual(before, manifest(self.home))

    def test_undo_refuses_when_the_folder_is_not_the_one_that_moved(self):
        run("rename", "--home", self.home, "91.01", "Company site relaunch")
        handoff = self.home / "91_Projects" / "91.01_Company-site-relaunch" / "HANDOFF.md"
        text = handoff.read_text(encoding="utf-8")
        handoff.write_text(re.sub(r"\*\*Key:\*\* [0-9a-f]{6}", "**Key:** ffffff", text), encoding="utf-8")
        code, output = run("undo", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("key is different", output)

    def test_moves_refuse_existing_targets_and_unknown_numbers(self):
        (self.home / "91_Projects" / "91.01_Taken").mkdir()
        code, output = run("rename", "--home", self.home, "91.01", "Taken")
        self.assertEqual(code, 1)  # two folders now carry 91.01, so the script stops
        shutil.rmtree(str(self.home / "91_Projects" / "91.01_Taken"))
        (self.home / "91_Projects" / "_Archive" / "91.01_Website-relaunch").mkdir(parents=True)
        code, output = run("archive", "--home", self.home, "91.01")
        self.assertEqual(code, 1)
        code, output = run("archive", "--home", self.home, "91.55")
        self.assertEqual(code, 1)
        self.assertIn("**Next:**", output)

    def test_an_interrupted_move_is_settled_from_what_is_on_disk(self):
        key = self.key_of(self.project())
        target = self.home / "91_Projects" / "_Archive" / "91.01_Website-relaunch"
        target.parent.mkdir()
        ws.append_line(self.home / "_workspace" / "moves.jsonl", {
            "id": 1, "op": "archive", "number": "91.01", "key": key, "state": "pending",
            "from": "91_Projects/91.01_Website-relaunch", "to": "91_Projects/_Archive/91.01_Website-relaunch",
            "ledger": {"event": "archived", "key": key, "number": "91.01"}})
        os.rename(str(self.project()), str(target))  # the move happened, then the session died
        self.assertIn("MOV001", self.rules())
        before = manifest(self.home)
        run("check", "--home", self.home)
        self.assertEqual(before, manifest(self.home))  # a read-only run settles nothing
        code, output = run("rename", "--home", self.home, "92.01", "Books")
        self.assertEqual(code, 0, output)
        self.assertNotIn("MOV001", self.rules())
        self.assertEqual(ws.replay(self.ledger())[0][key]["state"], "archived")

    def test_private_folders_cannot_be_moved(self):
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["private"] = ["91_Projects/_Archive"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        code, output = run("archive", "--home", self.home, "91.01")
        self.assertEqual(code, 1)
        self.assertTrue(self.project().is_dir())


class MapAndCheckTests(Base):
    def setUp(self):
        super().setUp()
        self.build()

    def test_map_rewrites_only_its_own_tables(self):
        readme = self.home / "README.md"
        text = readme.read_text(encoding="utf-8")
        readme.write_text(text + "\n## My notes\n\nKeep this line.\n", encoding="utf-8")
        run("new", "--home", self.home, "--title", "Roof repair")
        after = readme.read_text(encoding="utf-8")
        self.assertIn("Keep this line.", after)
        self.assertIn("91.02", after)
        outside = lambda body: re.sub(ws.MARK_RE, "", body)
        self.assertEqual(outside(text + "\n## My notes\n\nKeep this line.\n"), outside(after))

    def test_map_refuses_a_table_edited_by_hand(self):
        readme = self.home / "README.md"
        text = readme.read_text(encoding="utf-8")
        readme.write_text(text.replace("| Active |", "| Active, edited by hand |"), encoding="utf-8")
        before = readme.read_text(encoding="utf-8")
        code, output = run("map", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("edited by hand", output)
        self.assertEqual(before, readme.read_text(encoding="utf-8"))
        self.assertIn("MAP002", self.rules())

    def test_check_finds_seeded_problems(self):
        project = self.project()
        area = self.home / "92_Areas" / "92.01_Bookkeeping"
        handoff = project / "HANDOFF.md"
        text = handoff.read_text(encoding="utf-8")
        text = text.replace("## Current state", "## TEMP").replace("## Next actions", "## Current state").replace("## TEMP", "## Next actions")
        text = re.sub(r"\*\*Status:\*\* \w+", "**Status:** Whenever", text)
        text = re.sub(r"\*\*Last updated:\*\* \S+", "**Last updated:** last week", text)
        handoff.write_text(text + "\n[gone](missing-file.md)\n" + ("x" * 21000), encoding="utf-8")
        (area / "HANDOFF.md").rename(area / "notes.txt")
        (self.home / "91_Projects" / "Loose folder").mkdir()
        (self.home / "90_Inbox" / "scan.pdf").write_bytes(b"x")
        (self.home / "AGENTS (conflicted copy).md").write_text("x", encoding="utf-8")
        rules = self.rules()
        for rule in ("HND001", "HND003", "HND004", "HND008", "LNK001", "WRK001", "NUM005", "INB001", "SYNC001"):
            self.assertIn(rule, rules)
        self.assertEqual(self.check()[0], 1)

    def test_check_flags_documents_and_stale_hand_offs(self):
        papers = self.drive / "Papers"
        papers.mkdir()
        (papers / "HANDOFF.md").write_text("stray", encoding="utf-8")
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["documents"] = ["../Papers", "../Not here"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        handoff = self.project() / "HANDOFF.md"
        text = re.sub(r"\*\*Last updated:\*\* \S+", "**Last updated:** 2020-01-01T09:00-08:00", handoff.read_text(encoding="utf-8"))
        handoff.write_text(text, encoding="utf-8")
        (self.project() / "draft_v1.md").write_text("new work", encoding="utf-8")
        rules = self.rules()
        for rule in ("DOC001", "DOC002", "HND005", "HND006"):
            self.assertIn(rule, rules)
        self.assertEqual((papers / "HANDOFF.md").read_text(encoding="utf-8"), "stray")

    def test_a_key_that_does_not_match_the_ledger_is_an_error(self):
        handoff = self.project() / "HANDOFF.md"
        text = handoff.read_text(encoding="utf-8")
        handoff.write_text(re.sub(r"\*\*Key:\*\* [0-9a-f]{6}", "**Key:** ffffff", text), encoding="utf-8")
        self.assertIn("NUM003", self.rules())

    def test_a_link_broken_by_a_move_gets_its_new_target(self):
        area_handoff = self.home / "92_Areas" / "92.01_Bookkeeping" / "HANDOFF.md"
        area_handoff.write_text(area_handoff.read_text(encoding="utf-8") +
                                "\nSee [the website](../../91_Projects/91.01_Website-relaunch/HANDOFF.md).\n", encoding="utf-8")
        self.assertNotIn("LNK001", self.rules())
        run("rename", "--home", self.home, "91.01", "Company site relaunch")
        findings = [f for f in self.check()[1]["findings"] if f["rule"] == "LNK001"]
        self.assertEqual(len(findings), 1)
        self.assertIn("91_Projects/91.01_Company-site-relaunch/HANDOFF.md", findings[0]["fix"])
        self.assertIn("91.01_Website-relaunch", area_handoff.read_text(encoding="utf-8"))  # never rewritten

    def test_a_suppress_entry_quiets_a_finding(self):
        (self.home / "90_Inbox" / "scan.pdf").write_bytes(b"x")
        self.assertIn("INB001", self.rules())
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["suppress"] = ["INB001:*"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        self.assertNotIn("INB001", self.rules())

    def test_brief_shows_each_next_action(self):
        code, output = run("check", "--brief", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("Ask Ana for the goal and the first task", output)
        self.assertIn("| 92.01 |", output)


class ReadOnlyAndPrivacyTests(Base):
    def setUp(self):
        super().setUp()
        self.build(private=["95_Data"])
        secret = self.home / "95_Data" / "95.01_Private-library"
        secret.mkdir()
        (secret / "canary-7f3a.md").write_text("CANARY-7F3A-PRIVATE", encoding="utf-8")

    def test_private_folders_are_never_listed_or_counted(self):
        for argv in (["scan"], ["check"], ["check", "--brief"], ["check", "--json"], ["reconcile"], ["map", "--dry-run"]):
            code, output = run(argv[0], "--home", self.home, *argv[1:])
            self.assertNotIn("canary", output.lower(), argv)
            self.assertNotIn("Private-library", output, argv)
        code, output = run("scan", "--home", self.home)
        self.assertIn("private, not opened", output)

    def test_scan_marks_a_folder_the_owner_calls_private(self):
        outside = self.drive / "Old stuff"
        (outside / "Personal").mkdir(parents=True)
        (outside / "Personal" / "canary-7f3a.md").write_text("CANARY", encoding="utf-8")
        (outside / "Taxes").mkdir()
        (outside / "Taxes" / "2025.pdf").write_bytes(b"12345")
        before = manifest(outside)
        code, output = run("scan", outside, "--private", "Personal")
        self.assertEqual(code, 0, output)
        self.assertIn("| `Personal/` | private, not opened | | | |", output)
        self.assertIn("`Taxes/` | folder | 1 |", output)
        self.assertNotIn("canary", output.lower())
        self.assertEqual(before, manifest(outside))

    def test_read_only_commands_write_nothing(self):
        before = manifest(self.tmp)
        commands = (["check"], ["check", "--brief"], ["check", "--json"], ["scan"], ["map", "--dry-run"],
                    ["reconcile"], ["undo", "--dry-run"], ["new", "--title", "X", "--dry-run"],
                    ["archive", "91.01", "--dry-run"], ["rename", "91.01", "Y", "--dry-run"])
        for argv in commands:
            run(argv[0], "--home", self.home, *argv[1:])
        run("init")
        run("init", "--path", self.drive)
        run("setup", "--answers", self.answers(), "--dry-run")
        after = manifest(self.tmp)
        after.pop("answers.json", None)
        before.pop("answers.json", None)
        self.assertEqual(before, after)


class ContractTests(Base):
    def test_every_command_ends_with_a_next_line(self):
        answers = self.answers()
        commands = [
            ["init"], ["init", "--path", self.drive], ["init", "--path", self.tmp / "nowhere"],
            ["setup", "--answers", answers, "--dry-run"], ["setup", "--answers", answers],
            ["setup", "--answers", self.tmp / "missing.json"],
            ["new", "--home", self.home, "--title", "Roof repair", "--dry-run"],
            ["new", "--home", self.home, "--title", "Roof repair"],
            ["new", "--home", self.home, "--title", "Roof repair"],
            ["scan", "--home", self.home], ["check", "--home", self.home], ["check", "--brief", "--home", self.home],
            ["map", "--home", self.home], ["map", "--home", self.home, "--dry-run"],
            ["rename", "--home", self.home, "91.01", "Site relaunch"], ["rename", "--home", self.home, "91.01", "Site relaunch"],
            ["move", "--home", self.home, "91.02", "--to", "area"], ["move", "--home", self.home, "91.02", "--to", "nowhere"],
            ["archive", "--home", self.home, "91.02"], ["archive", "--home", self.home, "91.02"],
            ["restore", "--home", self.home, "91.02"], ["restore", "--home", self.home, "91.02"],
            ["undo", "--home", self.home], ["undo", "--home", self.home, "--dry-run"],
            ["reconcile", "--home", self.home], ["reconcile", "--home", self.home, "--apply"],
            ["check", "--home", self.tmp / "not-a-workspace"], ["archive", "--home", self.home, "abc"],
            ["adopt", "--home", self.home, "nothing-here"], ["install"], ["install", "--tool", "claude", "--dry-run"],
            ["install", "--tool", "claude"], ["install", "--tool", "nope"],
            ["connect", "--home", self.home, "--tool", "claude", "--dry-run"], ["connect", "--home", self.home, "--tool", "claude"],
            ["connect", "--home", self.home, "--tool", "claude", "--remove"], ["connect", "--home", self.home, "--tool", "agents"],
            ["kit", "--answers", answers, "--out", self.tmp / "k.zip"], ["kit", "--answers", answers, "--out", self.tmp / "k.zip"],
        ]
        for argv in commands:
            code, output = run(*argv)
            self.assertIn(code, (0, 1), argv)
            last = [line for line in output.strip().splitlines() if line.strip()][-1]
            self.assertTrue(last.startswith("**Next:** "), "%s ended with: %s" % (argv, last))

    def test_json_output_parses_and_carries_next(self):
        self.build()
        code, output = run("check", "--json", "--home", self.home)
        data = json.loads(output)
        self.assertTrue(data["next"])
        self.assertEqual(set(data["summary"]), {"error", "warn", "info"})

    def test_the_home_is_found_from_a_work_folder(self):
        self.build()
        os.chdir(str(self.project()))
        code, output = run("check")
        self.assertEqual(code, 0, output)

    def test_the_script_parses_as_python_3_9(self):
        ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 9))

    def test_every_rule_has_a_severity(self):
        for rule, (severity, text) in ws.RULES.items():
            self.assertIn(severity, ("error", "warn", "info"), rule)
            self.assertTrue(text, rule)

    def test_the_skill_holds_no_personal_data(self):
        real_home = self.saved["HOME"] or ""
        for path in SKILL_DIR.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if real_home:
                self.assertNotIn(real_home, text, str(path))
            for hit in re.findall(r"/Users/[A-Za-z0-9._-]+", text):
                self.assertEqual(hit, "/Users/ana", "%s names a real-looking user folder: %s" % (path, hit))
            self.assertNotIn("@gmail.com", text, str(path))

    def test_templates_have_no_em_dashes(self):
        for path in (SKILL_DIR / "assets" / "templates").glob("*.md"):
            self.assertNotIn("—", path.read_text(encoding="utf-8"), str(path))


class AdoptAndKitTests(Base):
    def setUp(self):
        super().setUp()
        self.build()
        self.old = self.home / "Product launch"
        (self.old / "quotes").mkdir(parents=True)
        (self.old / "quotes" / "bid.pdf").write_bytes(b"%PDF bid")
        (self.old / "notes.md").write_text("call the printer", encoding="utf-8")

    def test_adopt_moves_a_folder_into_a_numbered_group_and_keeps_its_files(self):
        before = manifest(self.old)
        code, output = run("adopt", "--home", self.home, "Product launch", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.old.is_dir())
        code, output = run("adopt", "--home", self.home, "Product launch")
        self.assertEqual(code, 0, output)
        adopted = self.home / "91_Projects" / "91.02_Product-launch"
        self.assertFalse(self.old.exists())
        after = manifest(adopted)
        for path, digest in before.items():
            self.assertEqual(after[path], digest, path)
        for name in ("README.md", "HANDOFF.md", "DECISIONS.md", "AGENT_SYNC.md", "AGENTS.md", "CLAUDE.md"):
            self.assertTrue((adopted / name).is_file(), name)
        code, data = self.check()
        self.assertEqual(data["summary"]["error"], 0, data["findings"])
        self.assertEqual([f for f in data["findings"] if f["rule"] == "WRK005"], [])

    def test_adopt_keeps_a_readme_the_folder_already_had(self):
        (self.old / "README.md").write_text("# My launch notes\n", encoding="utf-8")
        code, output = run("adopt", "--home", self.home, "Product launch")
        self.assertEqual(code, 0, output)
        adopted = self.home / "91_Projects" / "91.02_Product-launch"
        self.assertEqual((adopted / "README.md").read_text(encoding="utf-8"), "# My launch notes\n")
        self.assertNotIn("README.md", output.split("New files in it:")[1].splitlines()[0])
        for name in ("DECISIONS.md", "AGENT_SYNC.md"):
            self.assertTrue((adopted / name).is_file(), name)

    def test_adopt_keeps_an_existing_hand_off_and_asks_for_the_key_line(self):
        (self.old / "HANDOFF.md").write_text("# Handoff: Launch\n\nMy own notes.\n", encoding="utf-8")
        code, output = run("adopt", "--home", self.home, "Product launch", "--kind", "area")
        self.assertEqual(code, 0, output)
        adopted = self.home / "92_Areas" / "92.02_Product-launch"
        self.assertEqual((adopted / "HANDOFF.md").read_text(encoding="utf-8"), "# Handoff: Launch\n\nMy own notes.\n")
        self.assertIn("**Key:**", output)

    def test_undoing_an_adoption_puts_the_folder_back_and_retires_the_number(self):
        run("adopt", "--home", self.home, "Product launch")
        code, output = run("undo", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue((self.old / "quotes" / "bid.pdf").is_file())
        run("new", "--home", self.home, "--title", "Roof repair")
        self.assertTrue((self.home / "91_Projects" / "91.03_Roof-repair").is_dir())

    def test_adopt_refuses_folders_outside_the_home_and_the_homes_own_parts(self):
        outside = self.drive / "Elsewhere"
        outside.mkdir()
        for target in (outside, "91_Projects", "_workspace", "91_Projects/91.01_Website-relaunch"):
            code, output = run("adopt", "--home", self.home, target)
            self.assertEqual(code, 1, target)
            self.assertIn("**Next:**", output)
        self.assertTrue(outside.is_dir())

    def test_kit_builds_a_starter_zip_and_nothing_else(self):
        import zipfile
        answers = self.tmp / "kit.json"
        answers.write_text(json.dumps({"owner": "Ana Lopez", "work": [
            {"title": "Website relaunch", "documents": ["a folder called Website files in my Drive"]}]}), encoding="utf-8")
        out = self.tmp / "starter.zip"
        before = manifest(self.tmp)
        code, output = run("kit", "--answers", answers, "--out", out)
        self.assertEqual(code, 0, output)
        after = manifest(self.tmp)
        self.assertEqual(set(after) - set(before), {"starter.zip"})
        with zipfile.ZipFile(str(out)) as archive:
            names = set(archive.namelist())
            handoff = archive.read("90_AI-Agents/91_Projects/91.01_Website-relaunch/HANDOFF.md").decode("utf-8")
            settings = json.loads(archive.read("90_AI-Agents/_workspace/settings.json").decode("utf-8"))
        for name in ("90_AI-Agents/AGENTS.md", "90_AI-Agents/README.md", "90_AI-Agents/_workspace/ledger.jsonl",
                     "90_AI-Agents/90_Inbox/"):
            self.assertIn(name, names)
        self.assertNotIn("90_AI-Agents/99_Archive/", names)
        self.assertFalse([name for name in names if "lock-" in name])
        self.assertIn("Website files in my Drive", handoff)
        self.assertEqual(settings["documents"], [])
        self.assertNotIn(str(self.tmp), handoff)
        code, output = run("kit", "--answers", answers, "--out", out)
        self.assertEqual(code, 1)


class ToolTests(Base):
    def setUp(self):
        super().setUp()
        self.build()
        self.claude = self.fake_home / ".claude" / "skills" / "agent-workspace-setup"
        self.agents = self.fake_home / ".agents" / "skills" / "agent-workspace-setup"

    def test_tool_folders_resolve_inside_the_test_home(self):
        for tool in ("claude", "codex", "agents"):
            info = ws.tool_info(tool)
            self.assertTrue(str(info["skills"]).startswith(str(self.fake_home)), info)
            if info["instructions"]:
                self.assertTrue(str(info["instructions"]).startswith(str(self.fake_home)), info)

    def test_install_status_and_dry_run_write_nothing(self):
        before = manifest(self.tmp)
        code, output = run("install")
        self.assertEqual(code, 0, output)
        self.assertIn("not installed", output)
        code, output = run("install", "--tool", "claude", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn(".claude/skills/agent-workspace-setup", output)
        self.assertEqual(before, manifest(self.tmp))

    def test_install_copies_and_verifies_and_then_has_nothing_to_do(self):
        code, output = run("install", "--tool", "claude", "--tool", "codex")
        self.assertEqual(code, 0, output)
        for folder in (self.claude, self.agents):
            self.assertEqual(ws.tree_digest(folder), ws.tree_digest(SKILL_DIR))
        self.assertFalse(list(self.claude.parent.glob(".new-*")))
        before = manifest(self.fake_home)
        code, output = run("install", "--tool", "claude")
        self.assertIn("already up to date", output)
        self.assertEqual(before, manifest(self.fake_home))

    def test_a_different_copy_is_left_alone_until_update_and_then_kept_as_a_backup(self):
        run("install", "--tool", "claude")
        (self.claude / "SKILL.md").write_text((self.claude / "SKILL.md").read_text(encoding="utf-8") + "\nlocal edit\n", encoding="utf-8")
        before = manifest(self.fake_home)
        code, output = run("install", "--tool", "claude")
        self.assertEqual(code, 1, output)
        self.assertIn("--update", output)
        self.assertEqual(before, manifest(self.fake_home))
        code, output = run("install", "--tool", "claude", "--update")
        self.assertEqual(code, 0, output)
        self.assertEqual(ws.tree_digest(self.claude), ws.tree_digest(SKILL_DIR))
        backups = list((self.fake_home / ".claude" / "skill-backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertIn("local edit", (backups[0] / "SKILL.md").read_text(encoding="utf-8"))

    def test_a_linked_copy_and_a_foreign_folder_are_left_alone(self):
        real = self.tmp / "kept-elsewhere"
        real.mkdir()
        (real / "SKILL.md").write_text("---\nname: agent-workspace-setup\n---\nold\n", encoding="utf-8")
        self.claude.parent.mkdir(parents=True)
        try:
            os.symlink(str(real), str(self.claude))
        except (OSError, NotImplementedError):
            self.skipTest("links aren't available here")
        code, output = run("install", "--tool", "claude", "--update")
        self.assertEqual(code, 1, output)
        self.assertTrue(os.path.islink(str(self.claude)))
        self.assertEqual((real / "SKILL.md").read_text(encoding="utf-8"), "---\nname: agent-workspace-setup\n---\nold\n")
        self.agents.mkdir(parents=True)
        (self.agents / "SKILL.md").write_text("---\nname: something-else\n---\n", encoding="utf-8")
        code, output = run("install", "--tool", "codex", "--update")
        self.assertEqual(code, 1, output)
        self.assertIn("isn't this skill", output)

    def test_install_rejects_an_unknown_tool_and_supports_dest(self):
        code, output = run("install", "--tool", "notepad")
        self.assertEqual(code, 1)
        other = self.tmp / "other-skills"
        other.mkdir()
        code, output = run("install", "--dest", other)
        self.assertEqual(code, 0, output)
        self.assertTrue((other / "agent-workspace-setup" / "scripts" / "workspace.py").is_file())

    def test_connect_adds_one_section_once_and_keeps_everything_else(self):
        target = self.fake_home / ".claude" / "CLAUDE.md"
        target.parent.mkdir(parents=True)
        target.write_text("# My rules\n\n- Be brief.\n", encoding="utf-8")
        before = manifest(self.fake_home)
        code, output = run("connect", "--home", self.home, "--tool", "claude", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn(".claude/CLAUDE.md", output)
        self.assertIn("Backup first", output)
        self.assertEqual(before, manifest(self.fake_home))
        code, output = run("connect", "--home", self.home, "--tool", "claude")
        self.assertEqual(code, 0, output)
        text = target.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# My rules\n\n- Be brief.\n"))
        self.assertEqual(text.count(ws.SECTION_START), 1)
        self.assertIn("90_AI-Agents", text)
        backups = list(target.parent.glob("CLAUDE.md.backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "# My rules\n\n- Be brief.\n")
        code, output = run("connect", "--home", self.home, "--tool", "claude")
        self.assertIn("already connected", output)
        self.assertEqual(target.read_text(encoding="utf-8"), text)

    def test_connect_remove_takes_out_only_its_own_section(self):
        target = self.fake_home / ".codex" / "AGENTS.md"
        code, output = run("connect", "--home", self.home, "--tool", "codex")
        self.assertEqual(code, 0, output)
        self.assertTrue(target.read_text(encoding="utf-8").startswith("# Personal instructions"))
        target.write_text(target.read_text(encoding="utf-8") + "\n## Later edit\n\n- Keep me.\n", encoding="utf-8")
        time.sleep(1.1)
        code, output = run("connect", "--home", self.home, "--tool", "codex", "--remove")
        self.assertEqual(code, 0, output)
        text = target.read_text(encoding="utf-8")
        self.assertNotIn(ws.SECTION_START, text)
        self.assertIn("- Keep me.", text)
        self.assertIn("# Personal instructions", text)

    def test_connect_for_a_tool_without_an_instructions_file_writes_nothing(self):
        before = manifest(self.tmp)
        code, output = run("connect", "--home", self.home, "--tool", "agents")
        self.assertEqual(code, 0, output)
        self.assertIn("paste", output)
        self.assertEqual(before, manifest(self.tmp))


class ArchiveTests(Base):
    def setUp(self):
        super().setUp()
        self.build()
        self.shelf = self.home / "91_Projects" / "_Archive"
        self.archived = self.shelf / "91.01_Website-relaunch"

    def make_old_archive(self, number="91.01"):
        """Put the project where the first two versions archived it: one archive folder for the whole workspace."""
        key = self.key_of(self.project())
        old = self.home / "99_Archive"
        old.mkdir(exist_ok=True)
        os.rename(str(self.project()), str(old / "91.01_Website-relaunch"))
        ws.append_line(self.home / "_workspace" / "ledger.jsonl",
                       {"event": "archived", "key": key, "number": number, "from_group": 91})
        run("map", "--home", self.home)  # the older versions refreshed the map after every move
        return old / "91.01_Website-relaunch", key

    def test_archive_goes_into_the_group_and_the_archive_is_made_on_first_use(self):
        before = manifest(self.home)
        code, output = run("archive", "--home", self.home, "91.01", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(before, manifest(self.home))
        self.assertIn("`91_Projects/91.01_Website-relaunch`  \u2192  `91_Projects/_Archive/91.01_Website-relaunch`", output)
        self.assertIn("`91_Projects/_Archive/` is new", output)
        self.assertIn("would be made", output)
        self.assertIn("first set Status to Closed", output)
        code, output = run("archive", "--home", self.home, "91.01")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.archived.is_dir())
        self.assertFalse(self.project().exists())
        self.assertFalse((self.home / "99_Archive").exists())
        code, data = self.check()
        self.assertEqual(data["summary"]["error"], 0, data["findings"])
        self.assertEqual(data["summary"]["warn"], 0, data["findings"])
        text = (self.home / "README.md").read_text(encoding="utf-8")
        self.assertIn("(91_Projects/_Archive/91.01_Website-relaunch/HANDOFF.md)", text)
        self.assertIn("(archived)", text)
        code, output = run("new", "--home", self.home, "--title", "Roof repair")
        code, output = run("archive", "--home", self.home, "91.02")
        self.assertEqual(code, 0, output)
        self.assertNotIn("is new", output)
        self.assertTrue((self.shelf / "91.02_Roof-repair").is_dir())

    def test_archiving_twice_is_refused(self):
        run("archive", "--home", self.home, "91.01")
        code, output = run("archive", "--home", self.home, "91.01")
        self.assertEqual(code, 1)
        self.assertIn("already in its group's archive", output)

    def test_undo_of_an_archive_puts_the_folder_back_and_deletes_nothing(self):
        run("archive", "--home", self.home, "91.01")
        code, output = run("undo", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue(self.project().is_dir())
        self.assertTrue(self.shelf.is_dir())  # the empty archive folder stays: the skill deletes nothing
        self.assertEqual(self.check()[1]["summary"]["error"], 0)

    def test_an_archived_folder_keeps_its_number_out_of_reach(self):
        run("archive", "--home", self.home, "91.01")
        code, output = run("new", "--home", self.home, "--title", "Roof repair")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "91_Projects" / "91.02_Roof-repair").is_dir())
        (self.shelf / "91.02_Something-else").mkdir()
        self.assertIn("NUM001", self.rules())

    def test_archived_work_is_frozen_for_the_link_check(self):
        run("archive", "--home", self.home, "91.01")
        readme = self.archived / "README.md"
        self.assertIn("(../../README.md)", readme.read_text(encoding="utf-8"))
        self.assertFalse((self.archived / ".." / ".." / "README.md").exists())  # one level deeper now
        self.assertNotIn("LNK001", self.rules())
        run("restore", "--home", self.home, "91.01")
        self.assertNotIn("LNK001", self.rules())

    def test_a_private_archive_is_never_listed(self):
        run("archive", "--home", self.home, "91.01")
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["private"] = ["91_Projects/_Archive"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        for argv in (["check"], ["check", "--brief"], ["map", "--dry-run"]):
            code, output = run(argv[0], "--home", self.home, *argv[1:])
            self.assertNotIn("_Archive/91.01", output, argv)  # the folder is not scanned, listed or opened
        self.assertEqual(len(self.check()[1]["work"]), 1)

    def test_the_old_archive_still_works_and_the_check_points_at_it(self):
        old, key = self.make_old_archive()
        code, data = self.check()
        self.assertEqual(data["summary"]["error"], 0, data["findings"])
        found = [f for f in data["findings"] if f["rule"] == "ARC001"]
        self.assertEqual(len(found), 1)
        self.assertIn("91.01", found[0]["message"])
        self.assertEqual(found[0]["path"], "99_Archive")
        code, output = run("restore", "--home", self.home, "91.01")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.project().is_dir())
        self.assertNotIn("ARC001", self.rules())

    def test_archive_refiles_a_folder_from_the_old_archive_into_its_group(self):
        old, key = self.make_old_archive()
        before = manifest(self.home)
        code, output = run("archive", "--home", self.home, "91.01", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(before, manifest(self.home))
        self.assertIn("`99_Archive/91.01_Website-relaunch`  \u2192  `91_Projects/_Archive/91.01_Website-relaunch`", output)
        code, output = run("archive", "--home", self.home, "91.01")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.archived.is_dir())
        self.assertFalse(old.exists())
        self.assertTrue((self.home / "99_Archive").is_dir())  # left for the owner to remove
        self.assertEqual(ws.replay(self.ledger())[0][key]["state"], "archived")
        self.assertNotIn("ARC001", self.rules())
        self.assertEqual(self.check()[1]["summary"]["error"], 0)
        code, output = run("undo", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue(old.is_dir())
        self.assertEqual(ws.replay(self.ledger())[0][key]["state"], "archived")

    def test_refiling_follows_the_group_the_folder_last_lived_in(self):
        run("move", "--home", self.home, "91.01", "--to", "area")
        key = self.key_of(self.home / "92_Areas" / "91.01_Website-relaunch")
        old = self.home / "99_Archive"
        old.mkdir()
        os.rename(str(self.home / "92_Areas" / "91.01_Website-relaunch"), str(old / "91.01_Website-relaunch"))
        ws.append_line(self.home / "_workspace" / "ledger.jsonl",
                       {"event": "archived", "key": key, "number": "91.01", "from_group": 92})
        code, output = run("archive", "--home", self.home, "91.01")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "92_Areas" / "_Archive" / "91.01_Website-relaunch").is_dir())

    def test_a_workspace_with_the_old_archive_keeps_it_when_work_is_added(self):
        self.make_old_archive()
        code, output = run("new", "--home", self.home, "--title", "Roof repair")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "99_Archive" / "91.01_Website-relaunch").is_dir())
        self.assertTrue((self.home / "91_Projects" / "91.02_Roof-repair").is_dir())

    def test_upgrade_from_the_last_version_adds_the_archive_rule(self):
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["skill_version"] = "0.2.0"
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        rules_path = self.home / "AGENTS.md"
        lines = rules_path.read_text(encoding="utf-8").splitlines(keepends=True)
        swapped = ["- Closed work moves to `99_Archive/` and keeps its number, only when Ana says so.\n"
                   if "**Closed work goes into its own group's archive.**" in line else line for line in lines]
        self.assertNotEqual(lines, swapped)
        rules_path.write_text("".join(swapped), encoding="utf-8")
        old_rules = rules_path.read_text(encoding="utf-8")
        before = manifest(self.home)
        code, output = run("upgrade", "--home", self.home, "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(before, manifest(self.home))
        self.assertIn("inside its own group", output)
        self.assertNotIn("rules-0.2.0", output)
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        new_rules = rules_path.read_text(encoding="utf-8")
        self.assertTrue(new_rules.startswith(old_rules))
        self.assertEqual(new_rules.count("<!-- agent-workspace-setup:rules-0.3.0 -->"), 1)
        self.assertIn("- **Closed work goes into its own group's archive.**", new_rules[len(old_rules):])
        self.assertIn("This replaces any older line", new_rules[len(old_rules):])
        self.assertNotIn("VER001", self.rules())


class UpgradeAndBriefTests(Base):
    def setUp(self):
        super().setUp()
        self.build(private=["Private"])
        self.settings_path = self.home / "_workspace" / "settings.json"
        self.rules_path = self.home / "AGENTS.md"

    def settings(self):
        return json.loads(self.settings_path.read_text(encoding="utf-8"))

    def make_older(self):
        """Turn this workspace into one that the first release set up: no version, and no newer rule."""
        settings = self.settings()
        settings.pop("skill_version")
        settings["my_own_note"] = "keep me"
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")
        lines = self.rules_path.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [line for line in lines if "**Say where a fact came from.**" not in line]
        self.assertEqual(len(lines) - len(kept), 1)
        self.rules_path.write_text("".join(kept), encoding="utf-8")

    def set_next_actions(self, body):
        path = self.project() / "HANDOFF.md"
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"(## Next actions\n\n).*?(\n\n## Don't forget)", lambda m: m.group(1) + body + m.group(2), text, flags=re.S)
        path.write_text(text, encoding="utf-8")

    def test_a_new_workspace_records_the_version_and_has_the_newest_rules(self):
        self.assertEqual(self.settings()["skill_version"], ws.__version__)
        rules = self.rules_path.read_text(encoding="utf-8")
        self.assertIn("**Say where a fact came from.**", rules)
        self.assertNotIn("agent-workspace-setup:rules-", rules)
        self.assertNotIn("VER001", self.rules())
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("already at version", output)

    def test_the_check_and_the_brief_name_an_older_workspace(self):
        self.make_older()
        self.assertIn("VER001", self.rules())
        code, output = run("check", "--brief", "--home", self.home)
        self.assertIn("set up with version 0.1.0", output)

    def test_upgrade_dry_run_writes_nothing_and_shows_the_exact_text(self):
        self.make_older()
        before = manifest(self.tmp)
        code, output = run("upgrade", "--home", self.home, "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(before, manifest(self.tmp))
        self.assertIn("## What's new", output)
        self.assertIn("```markdown", output)
        self.assertIn("- **Say where a fact came from.**", output)
        self.assertIn("(Ana in chat,", output)
        self.assertNotIn("{{", output)

    def test_upgrade_adds_one_section_and_changes_nothing_else(self):
        self.make_older()
        old_rules = self.rules_path.read_text(encoding="utf-8")
        before = manifest(self.home)
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        new_rules = self.rules_path.read_text(encoding="utf-8")
        self.assertTrue(new_rules.startswith(old_rules))
        self.assertEqual(new_rules.count("<!-- agent-workspace-setup:rules-0.2.0 -->"), 1)
        self.assertEqual(new_rules.count("**Say where a fact came from.**"), 1)
        self.assertEqual(self.settings()["skill_version"], ws.__version__)
        self.assertEqual(self.settings()["my_own_note"], "keep me")
        after = manifest(self.home)
        changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
        self.assertEqual(changed, ["AGENTS.md", os.path.join("_workspace", "settings.json")])
        self.assertNotIn("VER001", self.rules())
        code, output = run("upgrade", "--home", self.home)
        self.assertIn("already at version", output)
        self.assertEqual(self.rules_path.read_text(encoding="utf-8"), new_rules)

    def test_upgrade_adds_no_rule_the_home_already_has(self):
        settings = self.settings()
        settings.pop("skill_version")
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")
        old_rules = self.rules_path.read_text(encoding="utf-8")
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("It needs no new rule", output)
        self.assertEqual(self.rules_path.read_text(encoding="utf-8"), old_rules)
        self.assertEqual(self.settings()["skill_version"], ws.__version__)

    def test_upgrade_refuses_when_the_rules_file_is_missing(self):
        self.make_older()
        self.rules_path.unlink()
        before = manifest(self.home)
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 1, output)
        self.assertIn("**Next:**", output)
        self.assertEqual(before, manifest(self.home))

    def test_a_workspace_newer_than_this_copy_of_the_skill_is_left_alone(self):
        settings = self.settings()
        settings["skill_version"] = "9.0.0"
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")
        self.assertIn("VER002", self.rules())
        before = manifest(self.home)
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("older", output)
        self.assertEqual(before, manifest(self.home))

    def test_every_upgrade_rule_is_in_the_rules_template(self):
        template = (SKILL_DIR / "assets" / "templates" / "home-AGENTS.md").read_text(encoding="utf-8")
        versions = [step["version"] for step in ws.UPGRADES]
        self.assertEqual(versions, sorted(versions, key=ws.version_tuple))
        self.assertLessEqual(ws.version_tuple(versions[-1]), ws.version_tuple(ws.__version__))
        for step in ws.UPGRADES:
            self.assertTrue(step["news"], step["version"])
            for title in step["rules"]:
                self.assertRegex(template, r"(?m)^(?:\d+\.|-) \*\*%s\*\*" % re.escape(title))

    def test_brief_ends_with_what_it_did_not_cover(self):
        code, output = run("new", "--home", self.home, "--title", "Old brochure", "--status", "Paused")
        self.assertEqual(code, 0, output)
        settings = self.settings()
        settings["documents"] = ["../Not here"]
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")
        code, output = run("check", "--brief", "--home", self.home)
        self.assertEqual(code, 0, output)
        tail = output.split("## Not covered by this brief")[1]
        self.assertIn("Private, not opened: `Private`", tail)
        self.assertIn("aren't on this computer", tail)
        self.assertIn("Not here", tail)
        self.assertIn("1 paused or closed, 0 archived", tail)
        self.assertIn("mail, chat and calendars", tail)
        self.assertIn("End with the Not covered list", output)

    def test_brief_always_says_what_lies_outside_the_workspace(self):
        code, output = run("check", "--brief", "--home", self.home)
        self.assertIn("## Not covered by this brief", output)
        self.assertIn("Everything outside the workspace", output)

    def test_the_brief_says_how_many_findings_it_left_out(self):
        for letter in "abcdefghi":
            code, output = run("new", "--home", self.home, "--title", "Client %s" % letter, "--kind", "project")
            self.assertEqual(code, 0, output)
        handoffs = sorted(self.home.glob("9*/*/HANDOFF.md"))
        self.assertEqual(len(handoffs), 11)
        settings = self.settings()
        settings["suppress"] = ["LNK001:README.md"]     # the map's link to each hand-off is quieted, so a folder counts once
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")

        def brief():
            wanted = [finding for finding in self.check()[1]["findings"]
                      if finding["rule"] in ws.BRIEF_RULES or finding["severity"] == "error"]
            code, output = run("check", "--brief", "--home", self.home)
            listed = output.split("## Needs attention")[1].split("## Not covered by this brief")[0].strip().splitlines()
            return len(wanted), listed

        for path in handoffs[:10]:
            path.unlink()
        count, listed = brief()
        self.assertEqual(count, 10)
        self.assertEqual(len(listed), 10, listed)                               # ten fit, and no line says there are more
        self.assertTrue(all(line.endswith("There is no HANDOFF.md here.") for line in listed), listed)
        handoffs[10].unlink()
        count, listed = brief()
        self.assertEqual(count, 11)
        self.assertEqual(len(listed), 11, listed)                               # ten findings, then one line for the rest
        self.assertTrue(all(line.endswith("There is no HANDOFF.md here.") for line in listed[:10]), listed)
        self.assertEqual(listed[10], "- And 1 more. Run check for all of them.")
        settings["suppress"] = []
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")
        count, listed = brief()                                                 # the map's eleven dead links count again
        self.assertEqual(count, 22)
        self.assertEqual(listed[10:], ["- And 12 more. Run check for all of them."])

    def test_work_with_no_next_action_is_named(self):
        self.assertNotIn("HND009", self.rules())
        self.set_next_actions("1. None yet.")
        self.assertIn("HND009", self.rules())
        code, output = run("check", "--brief", "--home", self.home)
        self.assertIn("Next actions names nothing to do", output)
        self.set_next_actions("- Call the printer about the proofs.")
        self.assertNotIn("HND009", self.rules())
        code, output = run("check", "--brief", "--home", self.home)
        self.assertIn("Call the printer about the proofs.", output)
        self.set_next_actions("Nothing is planned.")
        self.assertIn("HND009", self.rules())

    def test_paused_work_needs_no_next_action(self):
        path = self.project() / "HANDOFF.md"
        path.write_text(path.read_text(encoding="utf-8").replace("**Status:** Active", "**Status:** Paused"), encoding="utf-8")
        self.set_next_actions("1. None yet.")
        self.assertNotIn("HND009", self.rules())

    def test_lines_marked_unconfirmed_are_counted(self):
        path = self.project() / "HANDOFF.md"
        text = path.read_text(encoding="utf-8").replace(
            "## Next actions",
            "- The domain expires in May. Unconfirmed (ask the owner).\n- Budget is 40,000 (unconfirmed).\n"
            "- Mark what you can't check `Unconfirmed`.\n\n## Next actions")
        path.write_text(text, encoding="utf-8")
        findings = [f for f in self.check()[1]["findings"] if f["rule"] == "HND010"]
        self.assertEqual(len(findings), 1)
        self.assertIn("2 lines marked Unconfirmed", findings[0]["message"])
        code, output = run("check", "--brief", "--home", self.home)
        self.assertIn("Not confirmed yet in", output.split("## Not covered by this brief")[1])

    def test_friction_notes_are_counted(self):
        self.assertNotIn("FRC001", self.rules())
        notes = self.home / "_workspace" / "friction.md"
        notes.write_text("# Friction notes\n\n", encoding="utf-8")
        self.assertNotIn("FRC001", self.rules())
        notes.write_text("# Friction notes\n\n- 2026-01-31 · a tool · new --kind client · the kind was refused\n"
                         "- 2026-02-01 · a tool · rename · no number given\n", encoding="utf-8")
        findings = [f for f in self.check()[1]["findings"] if f["rule"] == "FRC001"]
        self.assertEqual(len(findings), 1)
        self.assertIn("2 friction notes", findings[0]["message"])
        code, output = run("check", "--brief", "--home", self.home)
        self.assertIn("2 friction notes", output)

    def test_a_fault_in_the_script_ends_with_a_next_line(self):
        def boom(args):
            raise KeyError("oops")
        real = ws.cmd_map
        ws.cmd_map = boom
        try:
            code, output = run("map", "--home", self.home)
        finally:
            ws.cmd_map = real
        self.assertEqual(code, 2, output)
        self.assertIn("fault", output)
        self.assertIn("KeyError", output)
        self.assertIn("version %s" % ws.__version__, output)
        self.assertIn("**Next:**", output)
        self.assertNotIn("Traceback", output)


class TidyAndRoutineTests(Base):
    """The order for what wins, the checks that read dates, and the optional routines."""

    def setUp(self):
        super().setUp()
        self.saved_clock = os.environ.get("AGENT_WORKSPACE_NOW")
        self.clock("2026-03-01")
        self.build(private=["Private"])
        self.handoff = self.project() / "HANDOFF.md"
        self.settings_path = self.home / "_workspace" / "settings.json"
        self.status = self.home / "STATUS.md"

    def tearDown(self):
        if self.saved_clock is None:
            os.environ.pop("AGENT_WORKSPACE_NOW", None)
        else:
            os.environ["AGENT_WORKSPACE_NOW"] = self.saved_clock
        super().tearDown()

    def clock(self, day):
        os.environ["AGENT_WORKSPACE_NOW"] = day

    def section(self, name, body):
        """Replace one section of the project's hand-off."""
        text = self.handoff.read_text(encoding="utf-8")
        pattern = r"(## %s\n\n).*?(?=\n## |\Z)" % re.escape(name)
        self.assertTrue(re.search(pattern, text, re.S), name)
        self.handoff.write_text(re.sub(pattern, lambda m: m.group(1) + body + "\n", text, count=1, flags=re.S), encoding="utf-8")

    def found(self, rule):
        return [finding for finding in self.check()[1]["findings"] if finding["rule"] == rule]

    def routine(self, *argv):
        return run("routine", *argv, "--home", self.home)

    def runs(self):
        log = self.home / "_workspace" / "runs.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []

    # --- the clock, the rules ---

    def test_the_test_clock_sets_today(self):
        self.assertEqual(ws.today(), "2026-03-01")
        self.assertIn("2026-03-01", self.handoff.read_text(encoding="utf-8"))

    def test_a_new_workspace_has_the_order_for_what_wins(self):
        rules = (self.home / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("**When files disagree, this order decides, and you say so.**", rules)
        for phrase in ("`Conflict:`", "`D-001`", "due 2026-01-31", "**Read the status first, if there is one.**"):
            self.assertIn(phrase, rules)
        self.assertIn("D-001", (self.project() / "DECISIONS.md").read_text(encoding="utf-8"))

    def test_upgrade_from_the_last_version_adds_the_four_new_rules(self):
        settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
        settings["skill_version"] = "0.3.0"
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")
        rules_path = self.home / "AGENTS.md"
        titles = [title for step in ws.UPGRADES if step["version"] == "0.4.0" for title in step["rules"]]
        self.assertEqual(len(titles), 4)
        kept = [line for line in rules_path.read_text(encoding="utf-8").splitlines(keepends=True)
                if not any("**%s**" % title in line for title in titles)]
        rules_path.write_text("".join(kept), encoding="utf-8")
        old = rules_path.read_text(encoding="utf-8")
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        added = rules_path.read_text(encoding="utf-8")[len(old):]
        self.assertEqual(added.count("<!-- agent-workspace-setup:rules-0.4.0 -->"), 1)
        for title in titles:
            self.assertIn("- **%s**" % title, added)
        self.assertIn("Optional routines", output)
        self.assertNotIn("VER001", self.rules())

    # --- checks that read dates and numbers ---

    def test_an_overdue_next_action_is_found_and_one_due_later_is_not(self):
        self.section("Next actions", "1. Book the photographer, due 2026-03-04.\n2. Call the printer by phone.")
        self.assertEqual(self.found("HND013"), [])
        row = [row for row in self.check()[1]["work"] if row["number"] == "91.01"][0]
        self.assertEqual([(due["date"], due["days"]) for due in row["due"]], [("2026-03-04", 3)])
        self.clock("2026-03-10")
        hits = self.found("HND013")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["severity"], "warn")
        self.assertIn("was due 2026-03-04", hits[0]["message"])

    def test_open_conflicts_are_counted(self):
        self.section("Don't forget", "- Conflict: the launch date. The agency's letter says May, the designer says June.\n"
                                    "- **Conflict:** the budget. 40,000 in the quote, 45,000 in the email.\n"
                                    "- No conflict here, only a reminder.")
        hits = self.found("HND011")
        self.assertEqual(len(hits), 1)
        self.assertIn("2 open conflicts", hits[0]["message"])

    def test_a_hand_off_that_fell_behind_its_log_is_found(self):
        self.clock("2026-03-25")
        self.section("Session log", "- 2026-03-20 · a tool: ordered the photos. Delivery is expected on 2026-04-15.\n"
                                    "- 2026-03-01 · a tool: created this folder.")
        hits = self.found("HND012")
        self.assertEqual(len(hits), 1)
        self.assertIn("runs to 2026-03-20", hits[0]["message"])
        self.assertIn("stops at 2026-03-01", hits[0]["message"])
        self.section("Current state", "- 2026-03-20: photos ordered.")
        self.assertEqual(self.found("HND012"), [])

    def test_a_long_wait_is_found(self):
        self.section("Don't forget", "- Waiting on the bank since 2026-01-10 for the loan letter.")
        hits = self.found("HND014")
        self.assertEqual(len(hits), 1)
        self.assertIn("Waiting on the bank for 50 days", hits[0]["message"])

    def test_citations_of_replaced_and_missing_decisions_are_found(self):
        (self.project() / "DECISIONS.md").write_text(
            "# Decisions: Website relaunch\n\n## Entries\n\n"
            "- **D-002 · 2026-02-20 · Switch agency.** Use the second firm. *Why:* price. *Source:* Ana, chat.\n"
            "- **D-001 · 2026-01-10 · Agency.** Use the first firm. *Why:* it was free.\n"
            "  (Superseded 2026-02-20)\n", encoding="utf-8")
        self.section("Current state", "- 2026-03-01: the first firm starts next week (D-001).\n- The loan follows (D-007).")
        self.assertEqual([finding["message"] for finding in self.found("DEC001")], ["It cites D-001, which is marked Superseded."])
        self.assertIn("D-007", self.found("DEC002")[0]["message"])
        self.section("Current state", "- 2026-03-01: the second firm starts next week (D-002).")
        self.assertEqual(self.found("DEC001") + self.found("DEC002"), [])
        with open(self.project() / "DECISIONS.md", "a", encoding="utf-8") as handle:
            handle.write("- **D-002 · 2026-03-01 · Photos.** Colour prints.\n")
        self.assertIn("used for two entries", self.found("DEC002")[0]["message"])

    def test_a_purpose_that_differs_between_readme_and_hand_off_is_found(self):
        self.assertEqual(self.found("FCT001"), [])
        text = self.handoff.read_text(encoding="utf-8")
        self.handoff.write_text(re.sub(r"\*\*Purpose:\*\* [^·]*·", "**Purpose:** Sell the old domain. ·", text, count=1), encoding="utf-8")
        self.assertEqual(len(self.found("FCT001")), 1)

    def test_an_old_open_note_is_found_until_it_is_answered(self):
        notes = self.project() / "AGENT_SYNC.md"
        base = notes.read_text(encoding="utf-8")
        notes.write_text(base + "\n### 2026-01-05T09:00-08:00 · Codex → Claude · open\n\nWhich quote is current?\n", encoding="utf-8")
        self.assertEqual(len(self.found("NOTE001")), 1)
        with open(notes, "a", encoding="utf-8") as handle:
            handle.write("\n### 2026-03-01T10:00-08:00 · Claude → Codex · FYI\n\nRe: 2026-01-05T09:00-08:00 The second one. done\n")
        self.assertEqual(self.found("NOTE001"), [])

    def test_closed_work_that_was_never_archived_and_old_inbox_items_are_found(self):
        text = self.handoff.read_text(encoding="utf-8")
        self.handoff.write_text(text.replace("**Status:** Active", "**Status:** Closed"), encoding="utf-8")
        (self.home / "90_Inbox" / "scan.pdf").write_bytes(b"x")
        self.assertEqual(self.found("STS001"), [])
        self.clock("2026-04-15")
        self.assertIn("Closed 45 days ago", self.found("STS001")[0]["message"])
        self.clock("2030-01-01")
        self.assertEqual(len(self.found("INB002")), 1)

    # --- routines are optional ---

    def test_nothing_about_routines_exists_until_the_owner_asks(self):
        self.assertFalse(self.status.exists())
        self.assertFalse((self.home / "_workspace" / "runs.jsonl").exists())
        self.assertNotIn("routines", json.loads(self.settings_path.read_text(encoding="utf-8")))
        self.assertEqual([rule for rule in self.rules() if rule.startswith("ROU")], [])

    def test_the_offer_is_made_once_and_a_no_is_remembered(self):
        code, output = run("check", "--home", self.home)
        self.assertIn("Routines are optional", output)
        self.assertIn("offer the daily check once", output)
        code, output = self.routine("offer", "--answer", "later")
        self.assertEqual(code, 0, output)
        self.assertNotIn("Routines are optional", run("check", "--home", self.home)[1])
        self.clock("2026-04-05")
        self.assertIn("Routines are optional", run("check", "--home", self.home)[1])
        self.routine("offer", "--answer", "no")
        self.clock("2027-04-05")
        self.assertNotIn("Routines are optional", run("check", "--home", self.home)[1])
        self.assertNotIn("Routines are optional", run("check", "--brief", "--home", self.home)[1])

    def test_plan_and_status_and_dry_runs_write_nothing(self):
        before = manifest(self.tmp)
        code, output = self.routine("plan", "--runner", "claude-desktop")
        self.assertEqual(code, 0, output)
        for phrase in ("Routines are optional", "until the owner says yes", "routine run --kind daily --runner claude-desktop",
                       "Never move, delete or edit", "## Weekly review"):
            self.assertIn(phrase, output)
        for argv in (["status"], ["status", "--short"], ["run", "--kind", "daily", "--dry-run"],
                     ["record", "--kind", "daily", "--runner", "os", "--dry-run"], ["offer", "--answer", "no", "--dry-run"]):
            code, output = self.routine(*argv)
            self.assertIn(code, (0, 10), (argv, output))
        self.assertEqual(before, manifest(self.tmp))

    def test_a_run_writes_only_the_status_file_and_its_own_records(self):
        self.section("Next actions", "1. Book the photographer, due 2026-02-20.")
        before = manifest(self.home)
        code, output = self.routine("run", "--kind", "daily")
        self.assertEqual(code, 10, output)
        self.assertIn("Tell the owner what is under Needs you", output)
        after = manifest(self.home)
        changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
        self.assertEqual(changed, ["STATUS.md", os.path.join("_workspace", "findings.json"), os.path.join("_workspace", "runs.jsonl")])
        text = self.status.read_text(encoding="utf-8")
        self.assertIn(ws.STATUS_MARK, text)
        self.assertIn("## Needs you (1)", text)
        self.assertIn("91.01 Website relaunch", text)
        self.assertNotIn("Private", text)
        self.assertEqual(self.runs()[-1]["result"], "attention")

    def test_a_run_is_quiet_when_nothing_is_new_and_speaks_again_at_seven_days(self):
        self.section("Next actions", "1. Book the photographer, due 2026-02-20.")
        self.routine("record", "--kind", "daily", "--runner", "os")
        self.assertEqual(self.routine("run", "--kind", "daily", "--runner", "os")[0], 10)
        self.clock("2026-03-02")
        code, output = self.routine("run", "--kind", "daily", "--runner", "os")
        self.assertEqual(code, 0, output)
        self.assertIn("Nothing new needs the owner", output)
        self.assertIn("Open 1 day.", self.status.read_text(encoding="utf-8"))
        self.clock("2026-03-08")
        self.assertEqual(self.routine("run", "--kind", "daily", "--runner", "os")[0], 10)

    def test_a_second_run_in_the_same_day_and_a_standby_copy_both_exit(self):
        self.routine("record", "--kind", "daily", "--runner", "claude-desktop", "--standby", "codex")
        self.assertEqual(self.routine("run", "--kind", "daily", "--runner", "claude-desktop")[0], 0)
        first = self.status.read_bytes()
        code, output = self.routine("run", "--kind", "daily", "--runner", "claude-desktop")
        self.assertEqual(code, 0)
        self.assertIn("already ran", output)
        self.clock("2026-03-02")
        code, output = self.routine("run", "--kind", "daily", "--runner", "codex")
        self.assertEqual(code, 0)
        self.assertIn("standby", output)
        self.assertEqual(self.status.read_bytes(), first)
        self.assertEqual([entry.get("note") for entry in self.runs()], [None, "already ran", "standby"])
        code, output = self.routine("switch", "--kind", "daily", "--to", "codex")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.routine("run", "--kind", "daily", "--runner", "codex")[0], 0)
        entry = json.loads(self.settings_path.read_text(encoding="utf-8"))["routines"][0]
        self.assertEqual((entry["runner"], entry["standby"]), ("codex", ["claude-desktop"]))

    def test_the_same_inputs_give_the_same_status_file(self):
        self.section("Next actions", "1. Book the photographer, due 2026-03-02.")
        self.routine("run", "--kind", "weekly", "--runner", "os")
        first = self.status.read_text(encoding="utf-8")
        self.assertIn("## Worth a tidy-up", first)
        self.assertIn("## This month", first)
        self.assertIn("**Due in 1 day:**", first)
        self.routine("run", "--kind", "weekly", "--runner", "os", "--force")
        second = self.status.read_text(encoding="utf-8")
        self.assertEqual(first.replace("## This month (0)\n\n- Nothing to archive, and nothing unsettled for a month.\n\n", ""),
                         second)

    def test_an_owners_own_status_file_is_never_overwritten(self):
        self.status.write_text("# My own status notes\n", encoding="utf-8")
        code, output = self.routine("run", "--kind", "daily")
        self.assertEqual(code, 1)
        self.assertEqual(self.status.read_text(encoding="utf-8"), "# My own status notes\n")

    def test_a_routine_that_stopped_overlapped_or_failed_is_flagged(self):
        self.routine("record", "--kind", "daily", "--runner", "os")
        self.routine("run", "--kind", "daily", "--runner", "os")
        self.assertEqual([rule for rule in self.rules() if rule.startswith("ROU")], [])
        self.clock("2026-03-06")
        self.assertIn("last ran 5 days ago", self.found("ROU001")[0]["message"])
        self.assertIn("Alarm", self.routine("status")[1])
        self.routine("run", "--kind", "daily", "--runner", "os")
        self.clock("2026-03-07")
        self.assertEqual(self.found("ROU001"), [])
        log = self.home / "_workspace" / "runs.jsonl"
        ws.append_line(log, {"time": "2026-03-07T08:00-08:00", "kind": "daily", "runner": "os", "computer": "testbox",
                             "period": "2026-03-07", "result": "ok"})
        ws.append_line(log, {"time": "2026-03-07T08:05-08:00", "kind": "daily", "runner": "os", "computer": "laptop",
                             "period": "2026-03-07", "result": "ok"})
        self.assertEqual(len(self.found("ROU002")), 1)
        ws.append_line(log, {"time": "2026-03-07T09:00-08:00", "kind": "daily", "runner": "os", "computer": "testbox",
                             "period": "2026-03-07", "result": "error"})
        self.assertEqual(len(self.found("ROU003")), 1)

    def test_remove_takes_the_routine_out_and_keeps_the_files(self):
        self.routine("record", "--kind", "daily", "--runner", "os")
        self.routine("run", "--kind", "daily", "--runner", "os")
        code, output = self.routine("remove", "--kind", "daily")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.status.is_file())
        self.assertEqual(json.loads(self.settings_path.read_text(encoding="utf-8"))["routines"], [])
        self.clock("2026-06-01")
        self.assertEqual([rule for rule in self.rules() if rule.startswith("ROU")], [])

    def test_a_month_of_drift_and_missed_runs(self):
        """Thirty days: a deadline arrives and passes, the routine misses four days, a conflict appears and ages."""
        self.routine("record", "--kind", "daily", "--runner", "os")
        owners_files = lambda: {name: digest for name, digest in manifest(self.home).items()
                                if name != "STATUS.md" and not name.startswith("_workspace")}
        codes, missed = {}, {12, 13, 14, 15}
        kept = owners_files()
        for day in range(1, 31):
            self.clock("2026-03-%02d" % day)
            if day == 3:
                self.section("Next actions", "1. Book the photographer, due 2026-03-10.")
                kept = owners_files()
            if day == 20:
                self.section("Don't forget", "- Conflict: the launch date. The letter says May, the designer says June.")
                kept = owners_files()
            if day in missed:
                continue
            code, output = self.routine("run", "--kind", "daily", "--runner", "os")
            codes[day] = code
            self.assertEqual(owners_files(), kept, "day %d changed one of the owner's files" % day)
            if day == 16:
                self.assertIn("last ran 5 days ago", self.status.read_text(encoding="utf-8"))
        self.assertEqual(codes[1], 0)            # nothing needs the owner yet
        self.assertEqual(codes[6], 0)            # the deadline is still more than three days away
        self.assertEqual(codes[7], 10)           # due in three days: said once
        self.assertEqual(codes[8], 0)
        self.assertEqual(codes[10], 10)          # due today
        self.assertEqual(codes[11], 10)          # overdue, new
        self.assertEqual(codes[16], 10)          # back after four missed days: the gap is news
        self.assertEqual(codes[17], 0)
        self.assertEqual(codes[18], 10)          # the overdue action has been open seven days
        self.assertEqual(codes[20], 10)          # a conflict appeared
        self.assertEqual(codes[21], 0)
        self.assertEqual(codes[27], 10)          # the conflict has been open seven days
        self.assertEqual(codes[30], 0)
        good = [entry for entry in self.runs() if entry.get("result") in ("ok", "attention")]
        self.assertEqual(len(good), 26)
        self.assertEqual(len({entry["period"] for entry in good}), 26)
        text = self.status.read_text(encoding="utf-8")
        self.assertIn("1 next action overdue", text)
        self.assertIn("1 open conflict between sources. Open 10 days.", text)


class SmallBorrowTests(Base):
    """Standard files stay single, and the log and the decisions keep their shape."""

    def setUp(self):
        super().setUp()
        self.build()
        self.handoff = self.project() / "HANDOFF.md"

    def found(self, rule):
        return [finding for finding in self.check()[1]["findings"] if finding["rule"] == rule]

    def log(self, body):
        text = self.handoff.read_text(encoding="utf-8")
        self.handoff.write_text(text.split("## Session log")[0] + "## Session log\n\n" + body + "\n", encoding="utf-8")

    def test_the_rules_say_standard_files_are_updated_in_place(self):
        rules = (self.home / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("**Update the standard files in place.**", rules)
        self.assertIn("`HANDOFF_v2.md`", rules)
        self.assertIn("a new version of a deliverable as `_v2`", rules)
        self.assertIn("**Names that sort, and lists that stay small.**", rules)

    def test_a_second_copy_of_the_hand_off_is_an_error_the_brief_shows(self):
        self.assertEqual(self.found("HND015") + self.found("WRK006"), [])
        (self.project() / "HANDOFF-log.md").write_text("# Older log lines\n", encoding="utf-8")
        (self.project() / "README-notes.md").write_text("# Notes\n", encoding="utf-8")
        self.assertEqual(self.found("HND015") + self.found("WRK006"), [])
        (self.project() / "HANDOFF_v2.md").write_text("# Handoff: Website relaunch\n", encoding="utf-8")
        (self.project() / "handoff copy.md").write_text("x\n", encoding="utf-8")
        (self.project() / "DECISIONS_v2.md").write_text("x\n", encoding="utf-8")
        hits = self.found("HND015")
        self.assertEqual(sorted(finding["path"].rsplit("/", 1)[1] for finding in hits), ["HANDOFF_v2.md", "handoff copy.md"])
        self.assertEqual(hits[0]["severity"], "error")
        self.assertEqual([finding["path"].rsplit("/", 1)[1] for finding in self.found("WRK006")], ["DECISIONS_v2.md"])
        code, output = run("check", "--brief", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("second copy of `HANDOFF.md`", output)

    def test_session_log_lines_need_a_date_and_newest_first(self):
        self.assertEqual(self.found("HND016"), [])
        self.log("- 2026-03-02 · a tool: ordered the photos.\n- 2026-03-01 · a tool: created this folder.")
        self.assertEqual(self.found("HND016"), [])
        self.log("- ordered the photos.\n- 2026-03-01 · a tool: created this folder.")
        self.assertIn("1 Session log line with no date", self.found("HND016")[0]["message"])
        self.log("- 2026-03-01 · a tool: created this folder.\n- 2026-03-02 · a tool: ordered the photos.")
        self.assertIn("isn't newest first", self.found("HND016")[0]["message"])

    def test_decision_entries_need_a_number_or_a_date(self):
        path = self.project() / "DECISIONS.md"
        self.assertEqual(self.found("DEC003"), [])
        base = path.read_text(encoding="utf-8").replace("- None yet.\n", "")
        path.write_text(base + "- **D-002 · 2026-03-02 · Photos.** Colour prints. *Why:* looks. *Source:* Ana, chat.\n"
                               "- **2026-01-10 · Agency.** The first firm.\n", encoding="utf-8")
        self.assertEqual(self.found("DEC003"), [])
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("- We should probably reprint the flyer.\n")
        hits = self.found("DEC003")
        self.assertEqual(len(hits), 1)
        self.assertIn("1 entry not in the decision format", hits[0]["message"])

    def test_upgrade_from_the_last_version_adds_the_two_new_rules(self):
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["skill_version"] = "0.4.0"
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        rules_path = self.home / "AGENTS.md"
        titles = [title for step in ws.UPGRADES if step["version"] == "0.5.0" for title in step["rules"]]
        kept = [line for line in rules_path.read_text(encoding="utf-8").splitlines(keepends=True)
                if not any("**%s**" % title in line for title in titles)]
        rules_path.write_text("".join(kept), encoding="utf-8")
        old = rules_path.read_text(encoding="utf-8")
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        added = rules_path.read_text(encoding="utf-8")[len(old):]
        self.assertEqual(added.count("<!-- agent-workspace-setup:rules-0.5.0 -->"), 1)
        for title in titles:
            self.assertIn("- **%s**" % title, added)
        self.assertNotIn("rules-0.4.0", added)

    def test_the_skill_text_has_the_two_new_rules_for_agents(self):
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("never a guessed or placeholder path", text)
        self.assertIn('"import skill"', text)


class LayoutTests(Base):
    """Optional help with the folders beside the home: folders only, by approved number, and nothing written there."""

    CHANGES = [
        {"create": "00_Inbox", "about": "Anything not sorted yet."},
        {"rename": "Taxes 2025", "to": "30_Finance-Taxes", "about": "Returns, statements and receipts."},
        {"create": "99_Archive", "about": "Things that are finished."},
        {"move": "Old stuff", "into": "99_Archive"},
        {"rename": "Client work/Acme", "to": "41_Acme"},
        {"move": "loose.txt", "into": "00_Inbox"},
    ]

    def setUp(self):
        super().setUp()
        for folder in ("Taxes 2025/2024", "Old stuff", "Client work/Acme", "Private", "Photos Library", "Shared drives", "Documents"):
            (self.drive / folder).mkdir(parents=True)
        for name, body in (("Taxes 2025/return.pdf", "return"), ("Taxes 2025/2024/w2.pdf", "w2"), ("Old stuff/x.txt", "x"),
                           ("Client work/Acme/notes.txt", "notes"), ("Private/secret.txt", "SECRET-CANARY"),
                           ("Photos Library/p.jpg", "jpg"), ("loose.txt", "loose")):
            (self.drive / name).write_text(body, encoding="utf-8")
        self.build(private=["Private"], work=[{"title": "Taxes", "kind": "area", "documents": [str(self.drive / "Taxes 2025")]}])
        self.settings_path = self.home / "_workspace" / "settings.json"

    def outside(self):
        """Every file and folder outside the AI home."""
        files, folders = {}, set()
        for current, names, found in os.walk(str(self.drive)):
            names[:] = [name for name in names if os.path.join(current, name) != str(self.home)]
            for name in names:
                folders.add(os.path.relpath(os.path.join(current, name), str(self.drive)))
            for name in found:
                path = os.path.join(current, name)
                with open(path, "rb") as handle:
                    files[os.path.relpath(path, str(self.drive))] = hashlib.sha256(handle.read()).hexdigest()
        return files, folders

    def changes(self, changes=None, **extra):
        path = self.tmp / "changes.json"
        path.write_text(json.dumps(dict({"changes": self.CHANGES if changes is None else changes, "keep": ["Photos Library"]}, **extra)),
                        encoding="utf-8")
        return path

    def settings(self):
        return json.loads(self.settings_path.read_text(encoding="utf-8"))

    def layout(self, *argv):
        return run("layout", *argv, "--home", self.home)

    def test_look_and_plan_change_nothing_and_never_list_private(self):
        before = manifest(self.tmp)
        code, look = self.layout("look", "--keep", "Photos Library")
        self.assertEqual(code, 0, look)
        self.assertIn("| `Private/` | private, not opened | | | |", look)
        self.assertIn("| `Photos Library/` | kept as it is | | | |", look)
        self.assertIn("| `90_AI-Agents/` | the AI home | | | |", look)
        self.assertIn("| `Taxes 2025/` | not numbered | 2 |", look)
        self.assertIn("## How the numbers work", look)
        code, inside = self.layout("look", "--inside", "Client work")
        self.assertEqual(code, 0, inside)
        self.assertIn("| `Acme/` | not numbered | 1 |", inside)
        code, plan = self.layout("plan", "--changes", self.changes())
        self.assertEqual(code, 0, plan)
        for index, line in enumerate(("Create `00_Inbox/`.", "Rename `Taxes 2025/`  →  `30_Finance-Taxes/`.", "Create `99_Archive/`.",
                                      "Move `Old stuff/`  →  `99_Archive/Old stuff/`.",
                                      "Rename `Client work/Acme/`  →  `Client work/41_Acme/`.",
                                      "Move `loose.txt`  →  `00_Inbox/loose.txt`."), 1):
            self.assertIn("%d. %s" % (index, line), plan)
        self.assertIn("ask which numbers to do. Then stop.", plan)
        for output in (look, inside, plan):
            self.assertNotIn("secret", output)
            self.assertNotIn("SECRET-CANARY", output)
        code, output = self.layout("look", "--inside", "Private")
        self.assertEqual(code, 1, output)
        self.assertIn("is private", output)
        os.remove(str(self.tmp / "changes.json"))
        saved = self.home / "_workspace" / "layout-plan.json"
        self.assertTrue(saved.is_file())                                        # the plan is kept, in the skill's own records
        os.remove(str(saved))
        self.assertEqual(before, manifest(self.tmp))

    def test_a_dry_run_of_the_two_ways_records_nothing(self):
        before = manifest(self.tmp)
        code, output = self.layout("ways", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(manifest(self.tmp), before)
        self.assertIn("**2. Open and sort.**", output)                          # it prints what the real run prints
        self.assertIn("(dry run): nothing was recorded", output)
        self.assertIn("Run layout ways without --dry-run", output)
        self.assertEqual(ws.read_layout(ws.Home(self.home)), [])
        code, output = self.layout("choose", "--how", "open", "--folder", "Old stuff")
        self.assertEqual(code, 1, output)                                       # so a pick is still refused: nothing shows the owner saw the ways
        self.assertIn("hasn't printed them in this tidy-up", output)
        self.assertEqual(manifest(self.tmp), before)

    def test_a_dry_run_of_the_owners_pick_records_nothing(self):
        code, output = self.layout("ways")
        self.assertEqual(code, 0, output)
        before = manifest(self.tmp)
        for argv, picked in ((["--how", "open", "--folder", "Old stuff"], "open and sort"), (["--how", "names"], "by name, with the owner")):
            code, output = self.layout("choose", *argv, "--dry-run")
            self.assertEqual(code, 0, output)
            self.assertEqual(manifest(self.tmp), before)
            self.assertIn("(dry run): nothing was recorded", output)
            self.assertIn("The pick that would be recorded: %s." % picked, output)
            self.assertNotIn("# Recorded", output)
            self.assertIn("run the same command without --dry-run", output)
        self.assertEqual([entry["op"] for entry in ws.read_layout(ws.Home(self.home))], ["ways"])
        code, output = self.layout("look", "--inside", "Old stuff", "--files")
        self.assertIn("No file here may be opened.", output)                    # no pick is on record
        code, output = self.layout("choose", "--how", "open", "--dry-run")
        self.assertEqual(code, 1, output)                                       # what the real run refuses, the dry run refuses
        self.assertIn("covers only the folders the owner names", output)
        self.assertEqual(manifest(self.tmp), before)

    def test_a_dry_run_of_the_plan_keeps_no_plan(self):
        saved = self.home / "_workspace" / "layout-plan.json"
        changes = self.changes()
        before = manifest(self.tmp)
        code, output = self.layout("plan", "--changes", changes, "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(manifest(self.tmp), before)
        self.assertFalse(saved.exists())
        self.assertIn("# Layout plan (dry run): nothing was changed", output)
        self.assertIn("1. Create `00_Inbox/`.", output)                         # the same numbered list as the real run
        self.assertIn("6. Move `loose.txt`  →  `00_Inbox/loose.txt`.", output)
        self.assertIn("This was a dry run: nothing was recorded, and this plan isn't kept.", output)
        self.assertNotIn("This plan is kept", output)
        self.assertIn("Run the same command without --dry-run", output)
        code, output = self.layout("apply", "--only", "1")
        self.assertEqual(code, 1, output)                                       # nothing to apply: no plan was kept
        self.assertIn("There is no saved plan to apply.", output)
        # A plan that was kept earlier stays exactly as it is.
        code, output = self.layout("plan", "--changes", self.changes([{"create": "00_Inbox"}]))
        self.assertEqual(code, 0, output)
        self.assertIn("This plan is kept in the AI home's records", output)
        other = self.changes([{"create": "10_Other"}])
        before = manifest(self.tmp)
        code, output = self.layout("plan", "--changes", other, "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("1. Create `10_Other/`.", output)
        self.assertEqual(manifest(self.tmp), before)
        self.assertIn('"create": "00_Inbox"', saved.read_text(encoding="utf-8"))

    def test_apply_does_only_the_approved_numbers_and_every_file_keeps_its_hash(self):
        files, folders = self.outside()
        home_before = manifest(self.home)
        code, preview = self.layout("apply", "--changes", self.changes(), "--only", "1,2", "--dry-run")
        self.assertEqual(code, 0, preview)
        self.assertEqual((files, folders), self.outside())
        self.assertEqual(home_before, manifest(self.home))
        code, output = self.layout("apply", "--changes", self.changes(), "--only", "1,2")
        self.assertEqual(code, 0, output)
        self.assertIn("1. Done. Create `00_Inbox/`.", output)
        self.assertIn("The settings now give the document folder `../Taxes 2025` as `../30_Finance-Taxes`.", output)
        after, after_folders = self.outside()
        self.assertEqual(sorted(after.values()), sorted(files.values()))       # every file is still there, unchanged
        self.assertEqual(len(after), len(files))                               # and no file was added out there
        self.assertEqual(after["30_Finance-Taxes/2024/w2.pdf".replace("/", os.sep)], files["Taxes 2025/2024/w2.pdf".replace("/", os.sep)])
        self.assertEqual(after_folders - folders, {"00_Inbox", "30_Finance-Taxes", os.path.join("30_Finance-Taxes", "2024")})
        self.assertTrue((self.drive / "Old stuff").is_dir())                   # number 4 was not approved
        self.assertFalse((self.drive / "99_Archive").exists())                 # nor number 3
        self.assertEqual(list((self.drive / "00_Inbox").iterdir()), [])        # a created folder is empty: no agent file
        log = ws.read_layout(ws.Home(self.home))
        self.assertEqual([(entry["op"], entry["state"]) for entry in log], [("create", "done"), ("rename", "done")])
        recorded = self.settings()
        self.assertEqual(recorded["documents"], ["../30_Finance-Taxes"])
        self.assertEqual(recorded["layout"]["about"], {"00_Inbox": "Anything not sorted yet.",
                                                       "30_Finance-Taxes": "Returns, statements and receipts."})
        self.assertEqual(recorded["layout"]["keep"], ["Photos Library"])
        readme = (self.home / "README.md").read_text(encoding="utf-8")
        self.assertIn("## Your folders", readme)
        self.assertIn("| `30_Finance-Taxes/` | Returns, statements and receipts. |", readme)
        self.assertIn("| `Private/` | Private. |", readme)
        self.assertIn("| `90_AI-Agents/` | This workspace. Agent files live only here. |", readme)
        stale = [finding for finding in self.check()[1]["findings"] if finding["rule"] == "LAY001"]
        self.assertEqual(sorted(finding["path"] for finding in stale),
                         ["92_Areas/92.01_Taxes/HANDOFF.md", "92_Areas/92.01_Taxes/README.md", "AGENTS.md"])
        self.assertIn("It is now `../30_Finance-Taxes`.", stale[0]["message"])
        self.assertNotIn("MAP003", self.rules())
        self.assertEqual(self.check()[1]["summary"]["error"], 0)

    def test_undo_puts_a_rename_and_a_move_back(self):
        files, folders = self.outside()
        code, output = self.layout("apply", "--changes", self.changes(), "--only", "all")
        self.assertEqual(code, 0, output)
        moved, _ = self.outside()
        self.assertEqual(sorted(moved.values()), sorted(files.values()))
        self.assertTrue((self.drive / "00_Inbox" / "loose.txt").is_file())
        self.assertTrue((self.drive / "Client work" / "41_Acme" / "notes.txt").is_file())
        for expected in ("`00_Inbox/loose.txt`  →  `loose.txt`", "`Client work/41_Acme/`  →  `Client work/Acme/`",
                         "`99_Archive/Old stuff/`  →  `Old stuff/`", "`30_Finance-Taxes/`  →  `Taxes 2025/`"):
            before = self.outside()
            code, preview = self.layout("undo", "--dry-run")
            self.assertEqual(code, 0, preview)
            self.assertIn(expected, preview)
            self.assertEqual(before, self.outside())
            code, output = self.layout("undo")
            self.assertEqual(code, 0, output)
        back, back_folders = self.outside()
        self.assertEqual(back, files)
        self.assertEqual(back_folders - folders, {"00_Inbox", "99_Archive"})    # created empty, and left for the owner
        self.assertEqual(self.settings()["documents"], ["../Taxes 2025"])
        self.assertNotIn("LAY001", self.rules())
        code, output = self.layout("undo")
        self.assertEqual(code, 0, output)
        self.assertIn("no rename, move or batch of files to undo", output)
        # a place that is taken again is never overwritten
        self.layout("apply", "--changes", self.changes([{"rename": "Old stuff", "to": "80_Old"}]), "--only", "1")
        (self.drive / "Old stuff").mkdir()
        code, output = self.layout("undo")
        self.assertEqual(code, 1, output)
        self.assertIn("`Old stuff` exists again.", output)
        self.assertTrue((self.drive / "80_Old" / "x.txt").is_file())

    def test_what_layout_refuses(self):
        cases = [
            ({"rename": "Private", "to": "70_Private"}, "`Private` is private"),
            ({"move": "Old stuff", "into": "Private"}, "`Private` is private"),
            ({"create": "Private/New"}, "is private"),
            ({"rename": "Photos Library", "to": "50_Photos"}, "is on the keep list"),
            ({"rename": "90_AI-Agents", "to": "80_AI"}, "is the AI home, or inside it"),
            ({"move": "Old stuff", "into": "90_AI-Agents"}, "is the AI home, or inside it"),
            ({"create": "90_AI-Agents/91_Projects/New"}, "more than two levels down"),
            ({"rename": "Shared drives", "to": "20_Shared"}, "is part of how the synced drive is built"),
            ({"rename": "Old stuff", "to": "90_Old"}, "would share the number 90 with `90_AI-Agents`"),
            ({"rename": "Old stuff", "to": "Taxes 2025"}, "`Taxes 2025` already exists"),
            ({"create": "Old stuff"}, "`Old stuff` already exists"),
            ({"move": "Client work/Acme", "into": "Taxes 2025/2024"}, "more than two levels down"),
            ({"move": "Old stuff", "into": "Nowhere"}, "`Nowhere` isn't a folder here"),
            ({"rename": "Missing", "to": "10_Missing"}, "`Missing` isn't here"),
            ({"create": "../escape"}, "isn't a plain path inside the work folder"),
            ({"create": str(self.tmp / "elsewhere")}, "outside the work folder"),
            ({"create": ".hidden"}, "hidden folders are left alone"),
            ({"rename": "Old stuff", "to": "a/b"}, "`rename` needs `to`"),
            ({"rename": "Old stuff", "to": "bad:name"}, "isn't a name every computer accepts"),
            ({"move": "Old stuff", "into": "Old stuff"}, "can't move into itself"),
            ({"create": "X", "rename": "Y"}, "exactly one of"),
        ]
        files, folders = self.outside()
        home_before = manifest(self.home)
        code, plan = self.layout("plan", "--changes", self.changes([case for case, _ in cases]))
        self.assertEqual(code, 0, plan)
        lines = {int(number): text for number, text in re.findall(r"^(\d+)\. (.+)$", plan, re.M)}
        for index, (case, message) in enumerate(cases, 1):
            self.assertTrue(lines[index].startswith("Not possible:"), lines[index])
            self.assertIn(message, lines[index])
        for only, message in (("", "needs --only"), ("0", "names one outside that"), ("99", "names one outside that"), ("one", "isn't a list of numbers")):
            code, output = self.layout("apply", "--changes", self.changes(), *(["--only", only] if only else []))
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)
        # a number that can't be done stops the run, and the numbers after it are left
        mixed = [{"create": "00_Inbox"}, {"rename": "Private", "to": "70_Private"}, {"rename": "Old stuff", "to": "80_Old"}]
        code, output = self.layout("apply", "--changes", self.changes(mixed), "--only", "all")
        self.assertEqual(code, 1, output)
        self.assertIn("1. Done. Create `00_Inbox/`.", output)
        self.assertIn("2. Not done: `Private` is private. The numbers after it were left too.", output)
        after, after_folders = self.outside()
        self.assertEqual(after, files)
        self.assertEqual(after_folders - folders, {"00_Inbox"})
        self.assertEqual((self.drive / "Private" / "secret.txt").read_text(encoding="utf-8"), "SECRET-CANARY")
        changed = {path for path, digest in manifest(self.home).items() if home_before.get(path) != digest}
        self.assertEqual(changed, {"README.md", os.path.join("_workspace", "settings.json"), os.path.join("_workspace", "layout.jsonl"),
                                   os.path.join("_workspace", "layout-plan.json")})

    def test_a_refusal_by_the_system_stops_cleanly(self):
        # A sandbox that forbids changes outside the session's folder makes the rename fail. Nothing may be left half done.
        files, folders = self.outside()
        real_rename = os.rename

        def refuse(source, target, *args, **kwargs):
            if "Taxes 2025" in str(source) or "30_Finance-Taxes" in str(source):
                raise PermissionError(1, "Operation not permitted")
            return real_rename(source, target, *args, **kwargs)

        os.rename = refuse
        try:
            code, output = self.layout("apply", "--changes", self.changes(), "--only", "1,2,3")
        finally:
            os.rename = real_rename
        self.assertEqual(code, 1, output)
        self.assertIn("1. Done. Create `00_Inbox/`.", output)
        self.assertIn("2. Not done: the system refused it (Operation not permitted). The numbers after it were left too.", output)
        self.assertIn("Never switch a sandbox or a permission check off yourself.", output)
        self.assertNotIn("fault", output)
        after, after_folders = self.outside()
        self.assertEqual(after, files)
        self.assertEqual(after_folders - folders, {"00_Inbox"})
        self.assertEqual(self.settings()["documents"], ["../Taxes 2025"])
        self.assertEqual([(entry["op"], entry["state"]) for entry in ws.read_layout(ws.Home(self.home))],
                         [("create", "done"), ("rename", "abandoned")])
        self.assertNotIn("LAY001", self.rules())
        # the same change works once the system allows it, and an undo that is refused leaves both places alone
        code, output = self.layout("apply", "--changes", self.changes(), "--only", "2")
        self.assertEqual(code, 0, output)
        os.rename = refuse
        try:
            code, output = self.layout("undo")
        finally:
            os.rename = real_rename
        self.assertEqual(code, 1, output)
        self.assertIn("The system refused the undo", output)
        self.assertTrue((self.drive / "30_Finance-Taxes" / "return.pdf").is_file())

    def test_a_link_is_never_moved(self):
        try:
            os.symlink(str(self.drive / "Old stuff"), str(self.drive / "Shortcut"))
        except (OSError, NotImplementedError):
            self.skipTest("this system doesn't allow links here")
        code, plan = self.layout("plan", "--changes", self.changes([{"rename": "Shortcut", "to": "60_Shortcut"},
                                                                    {"rename": "Documents", "to": "20_Documents"}]))
        self.assertIn("`Shortcut` is a link. Links are never moved", plan)
        self.assertIn("2. Rename `Documents/`  →  `20_Documents/`.", plan)  # an ordinary folder in a drive, whatever its name

    def link(self, name, target):
        """A linked folder in the work folder. Where the system doesn't allow links, the test is skipped."""
        try:
            os.symlink(str(target), str(self.drive / name), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this system doesn't allow links here")

    def elsewhere(self):
        """A folder outside the work folder, with a file and a folder in it."""
        folder = self.tmp / "Elsewhere"
        (folder / "sub").mkdir(parents=True)
        (folder / "outside.txt").write_text("OUTSIDE-CANARY", encoding="utf-8")
        (folder / "sub" / "deep.txt").write_text("deep", encoding="utf-8")
        return folder

    def beside(self):
        """Every file and folder in the temp tree but the AI home: the work folder, and what lies outside it."""
        home = os.path.relpath(str(self.home), str(self.tmp))
        return {path: digest for path, digest in manifest(self.tmp).items()
                if path != "changes.json" and path.rstrip("/") != home and not path.startswith(home + os.sep)}

    def never_done(self, change, reason):
        """The plan calls this change not possible and says why. Apply leaves it, and nothing outside the home changes."""
        before = self.beside()
        code, plan = self.layout("plan", "--changes", self.changes([change]))
        self.assertEqual(code, 0, plan)
        line = next(line for line in plan.splitlines() if line.startswith("1. "))
        self.assertTrue(line.startswith("1. Not possible:"), line)
        self.assertIn(reason, line)
        code, output = self.layout("apply", "--only", "1")
        self.assertEqual(code, 1, output)
        self.assertIn("1. Not done:", output)
        self.assertEqual(self.beside(), before)

    def test_a_file_behind_a_link_that_points_outside_is_never_moved(self):
        outside = self.elsewhere()
        self.link("Linked", outside)
        self.never_done({"files": ["Linked/outside.txt"], "into": "Old stuff"},
                        "None of its files can move. `Linked/outside.txt`: is inside `Linked`, which is a link. "
                        "Nothing inside a link is changed.")
        self.never_done({"files": ["Linked/sub/deep.txt", "loose.txt"], "into": "Linked/sub"}, "`Linked/sub` is inside `Linked`, which is a link")
        self.assertEqual((outside / "outside.txt").read_text(encoding="utf-8"), "OUTSIDE-CANARY")
        self.assertFalse((self.drive / "Old stuff" / "outside.txt").exists())
        # A batch moves the files it may move, and leaves the one behind the link.
        code, plan = self.layout("plan", "--changes", self.changes([{"files": ["Linked/outside.txt", "loose.txt"], "into": "Old stuff"}]))
        self.assertIn("1. Move 1 file into `Old stuff/`:", plan)
        self.assertIn("Left where it is: `Linked/outside.txt` (is inside `Linked`, which is a link. Nothing inside a link is changed).", plan)
        code, output = self.layout("apply", "--only", "1")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.drive / "Old stuff" / "loose.txt").is_file())
        self.assertEqual((outside / "outside.txt").read_text(encoding="utf-8"), "OUTSIDE-CANARY")

    def test_a_file_behind_a_link_to_another_folder_here_is_never_moved(self):
        self.link("Linked", self.drive / "Client work")
        self.never_done({"files": ["Linked/Acme/notes.txt"], "into": "Old stuff"},
                        "`Linked/Acme/notes.txt`: is inside `Linked`, which is a link")
        self.assertTrue((self.drive / "Client work" / "Acme" / "notes.txt").is_file())
        self.link("Way in", self.drive / "Private")                             # a link is no way around a private folder
        self.never_done({"files": ["Way in/secret.txt"], "into": "Old stuff"}, "is inside `Way in`, which is a link")
        self.assertEqual((self.drive / "Private" / "secret.txt").read_text(encoding="utf-8"), "SECRET-CANARY")

    def test_nothing_is_moved_into_a_linked_folder(self):
        outside = self.elsewhere()
        self.link("Linked", outside)
        reason = "`Linked/sub` is inside `Linked`, which is a link. Nothing inside a link is changed"
        self.never_done({"files": ["loose.txt"], "into": "Linked/sub"}, reason)
        self.never_done({"sweep": "Linked/sub"}, reason)
        self.assertTrue((self.drive / "loose.txt").is_file())
        self.assertEqual(sorted(path.name for path in (outside / "sub").iterdir()), ["deep.txt"])
        self.layout("ways")
        code, output = self.layout("choose", "--how", "open", "--folder", "Linked/sub")
        self.assertEqual(code, 1, output)                                       # nor may the files in it be opened and sorted
        self.assertIn(reason, output)

    def test_nothing_is_created_moved_or_renamed_inside_a_linked_folder(self):
        outside = self.elsewhere()
        self.link("Linked", outside)
        self.never_done({"create": "Linked/New"}, "`Linked/New` is inside `Linked`, which is a link")
        self.never_done({"move": "Linked/sub", "into": "Old stuff"}, "`Linked/sub` is inside `Linked`, which is a link")
        self.never_done({"rename": "Linked/sub", "to": "41_Sub"}, "`Linked/sub` is inside `Linked`, which is a link")
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["outside.txt", "sub"])
        self.assertFalse((self.drive / "Old stuff" / "sub").exists())

    def test_a_link_that_appears_after_the_plan_stops_the_apply(self):
        outside = self.elsewhere()
        (self.drive / "Papers").mkdir()
        (self.drive / "Papers" / "outside.txt").write_text("inside", encoding="utf-8")
        code, plan = self.layout("plan", "--changes", self.changes([{"files": ["Papers/outside.txt"], "into": "Old stuff"}]))
        self.assertIn("1. Move 1 file into `Old stuff/`:", plan)               # an ordinary folder: the plan takes it
        (self.drive / "Papers").rename(self.drive / "Papers kept")
        self.link("Papers", outside)                                            # the same name now leads outside
        before = self.beside()
        code, output = self.layout("apply", "--only", "1")
        self.assertEqual(code, 1, output)
        self.assertIn("1. Not done:", output)
        self.assertIn("`Papers/outside.txt`: is inside `Papers`, which is a link", output)
        self.assertEqual(self.beside(), before)
        # The same holds for a link that appears while the apply runs, after its own check.
        os.remove(str(self.drive / "Papers"))
        (self.drive / "Papers kept").rename(self.drive / "Papers")
        real_settle = ws.settle_layout

        def swap(home, base):
            (self.drive / "Papers").rename(self.drive / "Papers kept")
            os.symlink(str(outside), str(self.drive / "Papers"), target_is_directory=True)
            return real_settle(home, base)

        ws.settle_layout = swap
        try:
            code, output = self.layout("apply", "--only", "1")
        finally:
            ws.settle_layout = real_settle
        self.assertEqual(code, 1, output)
        self.assertIn("`Papers/outside.txt` (it changed since the plan was checked)", output)
        self.assertEqual(self.beside(), before)
        self.assertEqual((outside / "outside.txt").read_text(encoding="utf-8"), "OUTSIDE-CANARY")

    def test_a_place_that_really_lies_outside_the_work_folder_is_refused(self):
        outside = self.elsewhere()
        self.link("Linked", outside)
        before = self.beside()
        ws.os = no_link_shows()                                                 # a way out that doesn't show as a link
        try:
            self.never_done({"files": ["Linked/outside.txt"], "into": "Old stuff"},
                            "`Linked/outside.txt`: leads outside the work folder, so it is left alone")
            self.never_done({"files": ["loose.txt"], "into": "Linked/sub"}, "`Linked/sub` leads outside the work folder")
        finally:
            ws.os = os
        self.assertEqual(self.beside(), before)

    def stop_halfway(self, number, moved):
        """An apply that stops in the middle of one change: the log holds it as pending, and nothing settles it."""
        real_rename = os.rename

        def cut(source, target, *args, **kwargs):
            if moved:
                real_rename(source, target, *args, **kwargs)                   # on disk it happened, and the log never heard
            raise RuntimeError("the power went")

        os.rename = cut
        try:
            code, output = self.layout("apply", "--only", number)
        finally:
            os.rename = real_rename
        self.assertEqual(code, 2, output)
        self.assertEqual(ws.read_layout(ws.Home(self.home))[-1]["state"], "pending")

    def tidy_up_left_open(self):
        """A tidy-up in the middle: the two ways shown, a plan kept, one change done, and an apply that stopped halfway."""
        changes = self.changes([{"rename": "Old stuff", "to": "80_Old"}, {"create": "00_Inbox"},
                                {"files": ["loose.txt"], "into": "Documents"}, {"rename": "Documents", "to": "20_Documents"}])
        for argv in (["ways"], ["plan", "--changes", changes], ["apply", "--only", "1"]):
            code, output = self.layout(*argv)
            self.assertEqual(code, 0, output)
        self.stop_halfway("3", moved=True)
        self.assertTrue((self.drive / "Documents" / "loose.txt").is_file())
        return changes

    def test_a_dry_run_of_undo_writes_nothing_after_an_apply_that_stopped_halfway(self):
        self.tidy_up_left_open()
        before = manifest(self.tmp)
        code, preview = self.layout("undo", "--dry-run")
        self.assertEqual(code, 0, preview)
        self.assertEqual(manifest(self.tmp), before)
        self.assertIn("# Layout undo (dry run): nothing was changed", preview)
        self.assertIn("`Documents/loose.txt`  →  `loose.txt`", preview)        # the batch that stopped halfway did move its file
        code, output = self.layout("undo")
        self.assertEqual(code, 0, output)                                       # and the real undo puts back what the dry run showed
        self.assertIn("`Documents/loose.txt`  →  `loose.txt`", output)
        self.assertTrue((self.drive / "loose.txt").is_file())
        # A change that stopped before it reached the disk is no change: the dry run shows the one before it.
        self.stop_halfway("3", moved=False)
        before = manifest(self.tmp)
        code, preview = self.layout("undo", "--dry-run")
        self.assertEqual(code, 0, preview)
        self.assertEqual(manifest(self.tmp), before)
        self.assertIn("`80_Old/`  →  `Old stuff/`", preview)
        code, output = self.layout("undo")
        self.assertEqual(code, 0, output)
        self.assertIn("`80_Old/`  →  `Old stuff/`", output)

    def test_no_dry_run_of_a_layout_action_writes_anything(self):
        changes = self.tidy_up_left_open()
        for argv in (["look"], ["look", "--inside", "Documents", "--files"], ["ways"], ["choose", "--how", "names"],
                     ["choose", "--how", "open", "--folder", "Documents"], ["plan", "--changes", changes], ["plan"],
                     ["apply", "--only", "2"], ["apply", "--changes", changes, "--only", "2"], ["undo"], ["keep", "Documents"]):
            with self.subTest(action=" ".join(str(arg) for arg in argv if arg is not changes)):
                before = manifest(self.tmp)
                code, output = self.layout(*argv, "--dry-run")
                self.assertEqual(code, 0, output)
                self.assertEqual(manifest(self.tmp), before)

    def test_undo_puts_no_file_back_through_a_link(self):
        outside = self.elsewhere()
        (self.drive / "Papers").mkdir()
        (self.drive / "Papers" / "a.txt").write_text("a", encoding="utf-8")
        code, output = self.layout("apply", "--changes", self.changes([{"files": ["Papers/a.txt"], "into": "Old stuff"}]), "--only", "1")
        self.assertEqual(code, 0, output)
        (self.drive / "Papers").rename(self.drive / "Papers kept")
        self.link("Papers", outside)                                            # the folder the file came from now leads outside
        before = self.beside()
        for extra in (["--dry-run"], []):
            code, output = self.layout("undo", *extra)
            self.assertEqual(code, 1, output)
            self.assertIn("The last batch of files can't be undone, so every file was left where it is:", output)
            self.assertIn("- `Old stuff/a.txt`: its old place, `Papers/a.txt`, is inside `Papers`, which is a link.", output)
            self.assertEqual(self.beside(), before)
        self.assertTrue((self.drive / "Old stuff" / "a.txt").is_file())         # the file is still where the batch put it
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["outside.txt", "sub"])     # and nothing appeared outside
        # The other way round: the folder the file is in now leads outside.
        os.remove(str(self.drive / "Papers"))
        (self.drive / "Papers kept").rename(self.drive / "Papers")
        away = self.tmp / "Moved away"
        (self.drive / "Old stuff").rename(away)
        self.link("Old stuff", away)
        before = self.beside()
        code, output = self.layout("undo")
        self.assertEqual(code, 1, output)
        self.assertIn("- `Old stuff/a.txt`: it is inside `Old stuff`, which is a link.", output)
        self.assertEqual(self.beside(), before)
        # With the link gone, the same undo works.
        os.remove(str(self.drive / "Old stuff"))
        away.rename(self.drive / "Old stuff")
        code, output = self.layout("undo")
        self.assertEqual(code, 0, output)
        self.assertEqual((self.drive / "Papers" / "a.txt").read_text(encoding="utf-8"), "a")

    def test_undo_puts_no_folder_back_through_a_link(self):
        outside = self.elsewhere()
        code, output = self.layout("apply", "--changes", self.changes([{"move": "Client work/Acme", "into": "Documents"}]), "--only", "1")
        self.assertEqual(code, 0, output)
        (self.drive / "Client work").rename(self.drive / "Client work kept")
        self.link("Client work", outside)                                       # the place the folder came from now leads outside
        before = self.beside()
        for extra in (["--dry-run"], []):
            code, output = self.layout("undo", *extra)
            self.assertEqual(code, 1, output)
            self.assertIn("The last change can't be undone, so both places were left as they are:", output)
            self.assertIn("- `Client work/Acme` is inside `Client work`, which is a link.", output)
            self.assertEqual(self.beside(), before)
        self.assertTrue((self.drive / "Documents" / "Acme" / "notes.txt").is_file())
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["outside.txt", "sub"])
        # The other way round: the folder it was moved into now leads outside.
        os.remove(str(self.drive / "Client work"))
        (self.drive / "Client work kept").rename(self.drive / "Client work")
        away = self.tmp / "Moved away"
        (self.drive / "Documents").rename(away)
        self.link("Documents", away)
        before = self.beside()
        code, output = self.layout("undo")
        self.assertEqual(code, 1, output)
        self.assertIn("- `Documents/Acme` is inside `Documents`, which is a link.", output)
        self.assertEqual(self.beside(), before)
        self.assertTrue((away / "Acme" / "notes.txt").is_file())
        # With the link gone, the same undo works.
        os.remove(str(self.drive / "Documents"))
        away.rename(self.drive / "Documents")
        code, output = self.layout("undo")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.drive / "Client work" / "Acme" / "notes.txt").is_file())

    def test_the_owners_home_folder_is_never_organized(self):
        (self.fake_home / "Desktop").mkdir()
        answers = self.tmp / "home.json"
        answers.write_text(json.dumps({"location": str(self.fake_home), "owner": "Ana Lopez"}), encoding="utf-8")
        code, output = run("setup", "--answers", answers)
        self.assertEqual(code, 0, output)
        before = manifest(self.fake_home)
        for action in (["look"], ["plan", "--changes", self.changes([{"rename": "Desktop", "to": "10_Desktop"}])],
                       ["apply", "--changes", self.tmp / "changes.json", "--only", "all"], ["undo"], ["keep", "Desktop"]):
            code, output = run("layout", *action, "--home", self.fake_home / "90_AI-Agents")
            self.assertEqual(code, 1, output)
            self.assertIn("belong to the system and to apps", output)
        self.assertEqual(before, manifest(self.fake_home))

    def test_agent_files_outside_the_home_are_flagged_once_the_owner_uses_the_layout_help(self):
        (self.drive / "Client work" / "AGENTS.md").write_text("rules\n", encoding="utf-8")
        (self.drive / "Client work" / "Acme" / "HANDOFF.md").write_text("handoff\n", encoding="utf-8")
        (self.drive / "Private" / "CLAUDE.md").write_text("x\n", encoding="utf-8")
        self.assertNotIn("OUT001", self.rules())            # the folders beside the home aren't looked at unasked
        code, look = self.layout("look")
        self.assertIn("`Client work/AGENTS.md`", look)
        self.assertNotIn("Private/CLAUDE.md", look)
        before, _ = self.outside()
        code, preview = self.layout("keep", "Photos Library", "--dry-run")
        self.assertNotIn("layout", self.settings())
        code, output = self.layout("keep", "Photos Library")
        self.assertEqual(code, 0, output)
        hits = sorted(finding["path"] for finding in self.check()[1]["findings"] if finding["rule"] == "OUT001")
        self.assertEqual(hits, ["../Client work/AGENTS.md", "../Client work/Acme/HANDOFF.md"])
        code, output = self.layout("keep", "Client work")
        self.assertEqual(code, 0, output)
        self.assertNotIn("OUT001", self.rules())
        code, plan = self.layout("plan", "--changes", self.changes([{"rename": "Client work", "to": "40_Clients"}], keep=[]))
        self.assertIn("is on the keep list", plan)
        self.assertEqual(before, self.outside()[0])


class RedirectedToolTests(Base):
    """A wrapper app, or a second profile, can point a tool's home somewhere else. The owner is told."""

    def test_install_and_connect_say_when_the_tools_home_was_moved(self):
        self.build()
        code, usual = run("install", "--tool", "claude", "--dry-run")
        self.assertEqual(code, 0, usual)
        self.assertNotIn("Note:", usual)
        wrapper = self.tmp / "wrapper-app" / "claude-home"
        wrapper.mkdir(parents=True)
        os.environ["CLAUDE_CONFIG_DIR"] = str(wrapper)
        os.environ["CODEX_HOME"] = str(self.tmp / "wrapper-app" / "codex-home")
        before = manifest(self.tmp)
        code, output = run("install", "--tool", "claude", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("claude-home/skills/agent-workspace-setup", output.replace(os.sep, "/"))
        self.assertIn("Note: `CLAUDE_CONFIG_DIR` points Claude Code at", output)
        self.assertIn("not the usual `~/.claude`", output)
        self.assertIn("pass --dest with its skills folder", output)
        self.assertIn("the note included", output)
        code, output = run("connect", "--tool", "claude", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("Note: `CLAUDE_CONFIG_DIR` points Claude Code at", output)
        code, output = run("install", "--tool", "codex", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertNotIn("Note:", output)  # Codex skills sit in ~/.agents/skills wherever CODEX_HOME points
        code, output = run("connect", "--tool", "codex", "--dry-run", "--home", self.home)
        self.assertIn("Note: `CODEX_HOME` points Codex at", output)
        self.assertEqual(before, manifest(self.tmp))


class GroupTests(Base):
    """Groups the owner names, each with one line on what goes there."""

    OWN = [
        {"name": "Clients", "about": "One folder for each client.", "work": "ongoing"},
        {"name": "Campaigns", "about": "Launches and pushes that end.", "work": "finishes"},
        {"name": "Library", "about": "Reference material agents read."},
    ]
    WORK = [{"title": "Acme", "group": "Clients"}, {"title": "Spring launch", "group": "92"}]

    def settings(self):
        return json.loads((self.home / "_workspace" / "settings.json").read_text(encoding="utf-8"))

    def test_ours_stay_the_default(self):
        self.build()
        self.assertNotIn("groups", self.settings())
        for name in ("90_Inbox", "91_Projects", "92_Areas", "95_Data"):
            self.assertTrue((self.home / name).is_dir(), name)
        readme = (self.home / "README.md").read_text(encoding="utf-8")
        self.assertIn("Work that finishes.", readme)
        rules = (self.home / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("The map in [README.md](README.md) lists the groups", rules)
        self.assertNotIn("is for work that finishes", rules)

    def test_the_owners_own_groups_are_built_with_their_lines(self):
        answers = self.answers(groups=self.OWN, work=self.WORK)
        before = manifest(self.tmp)
        code, preview = run("setup", "--answers", answers, "--dry-run")
        self.assertEqual(code, 0, preview)
        self.assertEqual(before, manifest(self.tmp))
        self.assertIn("91_Clients/  AGENTS.md, CLAUDE.md  (new)", preview)
        self.assertIn("- `92_Campaigns/`: Launches and pushes that end.", preview)
        self.assertIn("Every name above is a suggestion", preview)
        self.build(groups=self.OWN, work=self.WORK)
        self.assertEqual(sorted(p.name for p in self.home.iterdir() if p.is_dir() and p.name[0].isdigit()),
                         ["90_Inbox", "91_Clients", "92_Campaigns", "93_Library"])
        client, launch = self.home / "91_Clients" / "91.01_Acme", self.home / "92_Campaigns" / "92.01_Spring-launch"
        self.assertIn("**Status:** Ongoing", (client / "HANDOFF.md").read_text(encoding="utf-8"))
        self.assertIn("**Status:** Active", (launch / "HANDOFF.md").read_text(encoding="utf-8"))
        for name in ("91_Clients", "92_Campaigns", "93_Library"):
            self.assertTrue((self.home / name / "AGENTS.md").is_file(), name)
        recorded = self.settings()["groups"]
        self.assertEqual([(entry["number"], entry["name"]) for entry in recorded],
                         [(90, "Inbox"), (91, "Clients"), (92, "Campaigns"), (93, "Library")])
        self.assertEqual(recorded[3]["work"], "ongoing")
        readme = (self.home / "README.md").read_text(encoding="utf-8")
        self.assertIn("| [91_Clients](91_Clients/) | One folder for each client. |", readme)
        self.assertIn("Anything not filed yet.", readme)
        code, data = self.check()
        self.assertEqual(data["summary"]["error"], 0, data)
        # running setup again adds nothing and changes nothing
        after = manifest(self.home)
        self.build(groups=self.OWN, work=self.WORK)
        self.assertEqual(after, manifest(self.home))

    def test_the_folder_the_owner_named_is_not_taken_for_the_homes_name(self):
        # A cheaper model once wrote the parent as `location` and the named folder as `home_name`.
        answers = self.tmp / "wrong.json"
        answers.write_text(json.dumps({"location": str(self.tmp), "home_name": "Drive", "owner": "Ana Lopez"}), encoding="utf-8")
        before = manifest(self.tmp)
        code, output = run("setup", "--answers", answers, "--dry-run")
        self.assertEqual(code, 1, output)
        self.assertIn("`location` already holds a folder called `Drive`", output)
        self.assertIn("leave `home_name` out", output)
        self.assertEqual(before, manifest(self.tmp))
        code, preview = run("setup", "--answers", self.answers(), "--dry-run")
        self.assertEqual(code, 0, preview)
        self.assertIn("Where: inside `", preview)
        self.assertIn("Drive`", preview.split("```")[0])

    def test_bad_groups_are_refused_with_plain_reasons(self):
        cases = [
            ([{"name": "Clients"}], "Group `Clients` needs `about`"),
            ([{"name": "A", "about": "x"}, {"name": "a", "about": "y"}], "listed twice"),
            ([{"name": "G%d" % n, "about": "x"} for n in range(9)], "up to 8 groups besides the Inbox"),
            ([{"name": "Clients", "about": "x", "work": "sometimes"}], "`work` must be finishes or ongoing"),
            ([{"name": "Inbox", "about": "Drop things here."}], "no group besides the Inbox"),
        ]
        for groups, message in cases:
            code, output = run("setup", "--answers", self.answers(groups=groups, work=[]), "--dry-run")
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)
            self.assertFalse(self.home.exists())
        code, output = run("setup", "--answers", self.answers(groups=self.OWN, work=[{"title": "Acme"}]), "--dry-run")
        self.assertEqual(code, 1, output)
        self.assertIn("has no group for `project` work", output)
        self.assertIn("`91_Clients`", output)

    def test_a_group_named_like_ours_keeps_our_line_and_its_kind(self):
        self.build(groups=[{"name": "Clients", "about": "One folder for each client."}, {"name": "Projects"}],
                   work=[{"title": "Flyer", "kind": "project"}])
        self.assertTrue((self.home / "92_Projects" / "92.01_Flyer").is_dir())
        self.assertIn("| [92_Projects](92_Projects/) | Work that finishes. |", (self.home / "README.md").read_text(encoding="utf-8"))

    def test_new_takes_a_group_by_name_or_number(self):
        self.build(groups=self.OWN, work=self.WORK)
        code, output = run("new", "--title", "Autumn sale", "--group", "campaigns", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "92_Campaigns" / "92.02_Autumn-sale").is_dir())
        code, output = run("new", "--title", "Style guide", "--group", "93", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "93_Library" / "93.01_Style-guide").is_dir())
        before = manifest(self.home)
        for extra, message in ((["--kind", "project"], "has no group for `project` work"), (["--group", "Nope"], "`Nope` isn't a group here"),
                               ([], "has no group for `project` work"), (["--group", "90"], "isn't a group here")):
            code, output = run("new", "--title", "Other", "--home", self.home, *extra)
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)
            self.assertIn("`92_Campaigns`", output)
        self.assertEqual(before, manifest(self.home))

    def test_group_list_add_and_describe_on_an_older_workspace(self):
        self.build()
        before = manifest(self.home)
        code, listing = run("group", "list", "--home", self.home)
        self.assertEqual(code, 0, listing)
        self.assertIn("| 91 | `91_Projects/` | Work that finishes. | finishes |", listing)
        code, preview = run("group", "add", "--name", "Clients", "--about", "One folder for each client.", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, preview)
        self.assertIn("`93_Clients/`  AGENTS.md, CLAUDE.md  (new)", preview)
        self.assertEqual(before, manifest(self.home))
        code, output = run("group", "add", "--name", "Clients", "--about", "One folder for each client.", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "93_Clients" / "AGENTS.md").is_file())
        recorded = self.settings()["groups"]
        self.assertEqual([entry["number"] for entry in recorded], [90, 91, 92, 93, 95])
        self.assertEqual([entry.get("kind", "") for entry in recorded], ["", "project", "area", "", "data"])
        self.assertIn("| [93_Clients](93_Clients/) | One folder for each client. |", (self.home / "README.md").read_text(encoding="utf-8"))
        # nothing that was there changed, apart from the settings and the map
        after = manifest(self.home)
        changed = sorted(path for path in before if before[path] != after.get(path))
        self.assertEqual(changed, ["README.md", os.path.join("_workspace", "settings.json")])
        code, output = run("new", "--title", "Acme", "--group", "clients", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("**Status:** Ongoing", (self.home / "93_Clients" / "93.01_Acme" / "HANDOFF.md").read_text(encoding="utf-8"))
        code, output = run("new", "--title", "Taxes", "--kind", "area", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "92_Areas" / "92.02_Taxes").is_dir())
        code, output = run("move", "93.01", "--to", "Projects", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "91_Projects" / "93.01_Acme").is_dir())
        code, output = run("group", "describe", "93", "--about", "Client work, one folder each.", "--work", "finishes", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("| [93_Clients](93_Clients/) | Client work, one folder each. |", (self.home / "README.md").read_text(encoding="utf-8"))
        for argv, message in (
            (["group", "add", "--name", "clients", "--about", "x"], "already a group named"),
            (["group", "add", "--name", "Vendors"], "needs --name and --about"),
            (["group", "describe", "Inbox", "--work", "finishes"], "doesn't apply"),
            (["group", "describe", "97", "--about", "x"], "isn't a group here"),
            (["group", "describe", "93"], "Nothing to change"),
        ):
            code, output = run(*argv, "--home", self.home)
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)
        self.assertEqual(self.check()[1]["summary"]["error"], 0)

    def test_a_home_holds_eight_groups_besides_the_inbox(self):
        self.build()
        for index in range(5):
            code, output = run("group", "add", "--name", "Extra %d" % index, "--about", "More work.", "--home", self.home)
            self.assertEqual(code, 0, output)
        numbers = sorted(int(p.name[:2]) for p in self.home.iterdir() if p.is_dir() and p.name[:2].isdigit())
        self.assertEqual(numbers, [90, 91, 92, 93, 94, 95, 96, 97, 98])
        code, output = run("group", "add", "--name", "One more", "--about", "x", "--home", self.home)
        self.assertEqual(code, 1, output)
        self.assertIn("already has 8 groups besides the Inbox", output)

    def test_adopt_goes_into_a_named_group(self):
        self.build(groups=self.OWN, work=self.WORK)
        loose = self.home / "Loose notes"
        loose.mkdir()
        (loose / "notes.txt").write_text("x", encoding="utf-8")
        code, output = run("adopt", "Loose notes", "--group", "Library", "--home", self.home)
        self.assertEqual(code, 0, output)
        target = self.home / "93_Library" / "93.01_Loose-notes"
        self.assertTrue((target / "notes.txt").is_file())
        self.assertIn("**Status:** Ongoing", (target / "HANDOFF.md").read_text(encoding="utf-8"))
        self.assertEqual(self.ledger()[-1]["kind"], "own")


class ReviewTests(Base):
    """Review by number, filing from the Inbox, snapshots, facts, versions and the brief file."""

    def setUp(self):
        super().setUp()
        self.saved_clock = os.environ.get("AGENT_WORKSPACE_NOW")
        os.environ["AGENT_WORKSPACE_NOW"] = "2026-03-01"
        self.build()
        self.handoff = self.project() / "HANDOFF.md"
        self.inbox = self.home / "90_Inbox"

    def tearDown(self):
        if self.saved_clock is None:
            os.environ.pop("AGENT_WORKSPACE_NOW", None)
        else:
            os.environ["AGENT_WORKSPACE_NOW"] = self.saved_clock
        super().tearDown()

    def found(self, rule):
        return [finding for finding in self.check()[1]["findings"] if finding["rule"] == rule]

    def moves(self):
        return ws.read_moves(ws.Home(self.home))[0]

    def test_review_numbers_the_proposals_and_writes_nothing(self):
        code, output = run("review", "--home", self.home)
        self.assertEqual(code, 0, output)
        (self.inbox / "scan.pdf").write_bytes(b"x")
        (self.inbox / "Receipts").mkdir()
        text = self.handoff.read_text(encoding="utf-8")
        self.handoff.write_text(text.replace("**Status:** Active", "**Status:** Closed"), encoding="utf-8")
        os.environ["AGENT_WORKSPACE_NOW"] = "2026-04-15"
        before = manifest(self.home)
        code, output = run("review", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertEqual(before, manifest(self.home))
        numbered = re.findall(r"^(\d+)\. (.+)$", output, re.M)
        self.assertEqual([int(number) for number, _ in numbered], list(range(1, len(numbered) + 1)))
        lines = [line for _, line in numbered]
        self.assertTrue(any(line.startswith("Archive 91.01") and "`archive 91.01 --dry-run`" in line for line in lines), output)
        self.assertTrue(any("File `scan.pdf` from the Inbox." in line and 'file "scan.pdf" --to <number> --dry-run' in line for line in lines), output)
        self.assertTrue(any("File `Receipts` from the Inbox." in line for line in lines), output)
        self.assertTrue(all("**How:**" in line for line in lines), output)
        self.assertIn("The owner approves by number.", output)
        self.assertIn("ask which numbers to do. Then stop.", output)
        self.assertNotIn("INB002", output)

    def test_file_moves_an_inbox_item_and_undo_puts_it_back(self):
        scan = self.inbox / "scan 1.pdf"
        scan.write_bytes(b"pdf bytes")
        digest = hashlib.sha256(b"pdf bytes").hexdigest()
        ledger = self.ledger()
        before = manifest(self.home)
        code, output = run("file", "scan 1.pdf", "--to", "91.01", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("`90_Inbox/scan 1.pdf`  →  `91_Projects/91.01_Website-relaunch/scan 1.pdf`", output)
        self.assertEqual(before, manifest(self.home))
        code, output = run("file", "90_Inbox/scan 1.pdf", "--to", "91.01", "--home", self.home)
        self.assertEqual(code, 0, output)
        moved = self.project() / "scan 1.pdf"
        self.assertFalse(scan.exists())
        self.assertEqual(hashlib.sha256(moved.read_bytes()).hexdigest(), digest)
        self.assertEqual(self.moves()[-1]["state"], "done")
        self.assertEqual(self.moves()[-1]["op"], "file")
        self.assertEqual(self.ledger(), ledger)
        code, output = run("undo", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue(scan.is_file())
        self.assertFalse(moved.exists())
        self.assertEqual(self.ledger(), ledger)
        # a folder is filed whole, a work folder can be named in words, and an Inbox folder needs no number
        (self.inbox / "Receipts").mkdir()
        (self.inbox / "Receipts" / "a.txt").write_text("a", encoding="utf-8")
        self.assertEqual(self.found("NUM005"), [])
        self.assertIn("Work folders an Inbox item can go to: 91.01 Website relaunch · 92.01 Bookkeeping.", run("review", "--home", self.home)[1])
        code, output = run("file", "Receipts", "--to", "the bookkeeping area", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "92_Areas" / "92.01_Bookkeeping" / "Receipts" / "a.txt").is_file())
        self.assertEqual(self.check()[1]["summary"]["error"], 0)

    def test_file_refuses_what_it_should(self):
        (self.inbox / "scan.pdf").write_bytes(b"new")
        (self.project() / "scan.pdf").write_bytes(b"old")
        (self.home / "outside.txt").write_text("x", encoding="utf-8")
        before = manifest(self.home)
        for argv, message in (
            (["file", "scan.pdf", "--to", "91.01"], "already exists"),
            (["file", "missing.pdf", "--to", "91.01"], "isn't an item directly in `90_Inbox/`"),
            (["file", "../outside.txt", "--to", "91.01"], "isn't an item directly in `90_Inbox/`"),
            (["file", "scan.pdf", "--to", "91.77"], "No folder has the number"),
            (["file", "scan.pdf", "--to", "the garden shed"], "isn't a work folder number, or a name here"),
        ):
            code, output = run(*argv, "--home", self.home)
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)
        self.assertIn("Work folders here: 91.01 Website relaunch, 92.01 Bookkeeping.", output)
        self.assertEqual(before, manifest(self.home))
        code, output = run("archive", "92.01", "--home", self.home)
        self.assertEqual(code, 0, output)
        code, output = run("file", "scan.pdf", "--to", "92.01", "--home", self.home)
        self.assertEqual(code, 1, output)
        self.assertIn("is in the archive", output)
        self.assertEqual((self.project() / "scan.pdf").read_bytes(), b"old")

    def test_snapshot_keeps_the_hand_off_as_it_is(self):
        rules = self.rules()
        before = manifest(self.home)
        code, output = run("snapshot", "91.01", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertEqual(before, manifest(self.home))
        code, output = run("snapshot", "91.01", "--home", self.home)
        self.assertEqual(code, 0, output)
        code, output = run("snapshot", "91.01", "--home", self.home)
        self.assertEqual(code, 0, output)
        copies = sorted((self.home / "_workspace" / "snapshots" / "91.01").iterdir())
        self.assertEqual([path.name for path in copies], ["20260301-000000-2-HANDOFF.md", "20260301-000000-HANDOFF.md"])
        for path in copies:
            self.assertEqual(path.read_bytes(), self.handoff.read_bytes())
        after = manifest(self.home)
        records = (os.path.join("_workspace", "snapshots"), os.path.join("_workspace", "drafts"))
        self.assertEqual({path for path in after if after[path] != before.get(path) and not path.startswith(records)}, set())
        self.assertEqual(self.rules(), rules)
        code, output = run("snapshot", "91.77", "--home", self.home)
        self.assertEqual(code, 1, output)

    def test_facts_need_a_source_and_a_date(self):
        self.assertEqual(self.found("FCT002"), [])
        (self.project() / "FACTS.md").write_text(
            "# Facts: Website relaunch\n\n- The lot is 5,000 square feet (county record, 2026-01-05)\n"
            "- The old site's age isn't known. Unconfirmed\n- None yet.\n", encoding="utf-8")
        self.assertEqual(self.found("FCT002"), [])
        with open(self.project() / "FACTS.md", "a", encoding="utf-8") as handle:
            handle.write("- The agency's office is on Pine Street\n- Budget is 40,000 (Ana)\n")
        hits = self.found("FCT002")
        self.assertEqual(len(hits), 1)
        self.assertIn("2 facts with no source and date", hits[0]["message"])
        self.assertTrue(hits[0]["path"].endswith("91.01_Website-relaunch/FACTS.md"))

    def test_three_versions_of_one_file_are_listed(self):
        for name in ("Plan_v1.docx", "Plan_v2.docx", "Budget v1.xlsx"):
            (self.project() / name).write_bytes(b"x")
        self.assertEqual(self.found("FIL001"), [])
        (self.project() / "Plan_v3.docx").write_bytes(b"x")
        hits = self.found("FIL001")
        self.assertEqual(len(hits), 1)
        self.assertIn("`Plan.docx` has 3 versions here, v1 to v3.", hits[0]["message"])
        self.assertIn("Delete nothing", hits[0]["fix"])

    def test_setup_writes_the_brief_file_and_the_new_rules(self):
        brief = (self.home / "BRIEF.md").read_text(encoding="utf-8")
        self.assertIn("# How to brief Ana", brief)
        self.assertIn("`HANDOFF.md`", brief)
        self.assertNotIn("{{", brief)
        rules = (self.home / "AGENTS.md").read_text(encoding="utf-8")
        for title in ("Change the structure with the skill.", "Facts that outlive a task go in `FACTS.md`.", "Brief from `BRIEF.md`."):
            self.assertIn("- **%s**" % title, rules)
        self.assertIn("When Ana is talking to you in this session, you are that session", rules)
        self.assertEqual(self.found("LNK001"), [])

    def test_upgrade_adds_the_brief_file_and_never_replaces_one(self):
        settings_path = self.home / "_workspace" / "settings.json"
        rules_path = self.home / "AGENTS.md"
        titles = [title for step in ws.UPGRADES if step["version"] == "0.5.0" for title in step["rules"]]

        def make_old():
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            settings["skill_version"] = "0.4.0"
            settings_path.write_text(json.dumps(settings), encoding="utf-8")
            kept = [line for line in rules_path.read_text(encoding="utf-8").splitlines(keepends=True)
                    if not any("**%s**" % title in line for title in titles) and "agent-workspace-setup:rules-0.5.0" not in line
                    and "Added with version 0.5.0" not in line and "On rule 8" not in line]
            rules_path.write_text("".join(kept), encoding="utf-8")

        make_old()
        (self.home / "BRIEF.md").unlink()
        before = manifest(self.home)
        code, output = run("upgrade", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("`BRIEF.md`: a new file at the top of the workspace", output)
        self.assertIn("On rule 8, one writer per work folder", output)
        self.assertEqual(before, manifest(self.home))
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("# How to brief Ana", (self.home / "BRIEF.md").read_text(encoding="utf-8"))
        added = rules_path.read_text(encoding="utf-8")
        for title in titles:
            self.assertEqual(added.count("**%s**" % title), 1, title)
        self.assertEqual(self.found("LNK001"), [])
        make_old()
        (self.home / "BRIEF.md").write_text("my own notes\n", encoding="utf-8")
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertNotIn("`BRIEF.md`: a new file", output)
        self.assertEqual((self.home / "BRIEF.md").read_text(encoding="utf-8"), "my own notes\n")

    def test_the_weekly_status_counts_the_proposals(self):
        def proposed():
            run("routine", "run", "--kind", "weekly", "--runner", "manual", "--home", self.home)
            found = re.search(r"\*\*Proposed changes:\*\* (\d+)\. Say \"review my workspace\"", (self.home / "STATUS.md").read_text(encoding="utf-8"))
            return int(found.group(1)) if found else 0

        first = proposed()
        self.assertEqual(first, len(re.findall(r"^\d+\. ", run("review", "--home", self.home)[1], re.M)))
        (self.inbox / "scan.pdf").write_bytes(b"x")
        self.assertEqual(proposed(), first + 1)

    def test_the_routine_plan_says_stop_before_anything_is_scheduled(self):
        code, output = run("routine", "plan", "--runner", "cowork", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("**Next:** Stop here and show this to the owner. Asking for a check is not yet a yes to this job", output)


class PatternTests(Base):
    """Groups fitted to the owner: a recorded pattern, a second line per group, and ours always on offer."""

    GROUPS = [
        {"name": "Clients", "about": "One folder for each client I design for.",
         "not_for": "My own products.", "work": "ongoing"},
        {"name": "Courses", "about": "One folder for each run of a course.", "work": "finishes"},
        {"name": "Data", "about": "Libraries agents read."},
    ]

    def fitted(self, **extra):
        data = {"groups": self.GROUPS, "pattern": "mixed",
                "work": [{"title": "Spring course", "group": "Courses", "purpose": "Teach the spring run."}]}
        data.update(extra)
        return data

    def test_the_preview_names_the_pattern_shows_both_lines_and_offers_ours(self):
        code, output = run("setup", "--answers", self.answers(**self.fitted()), "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("Pattern: Mixed.", output)
        self.assertIn("- `91_Clients/`: One folder for each client I design for. Not for: My own products.", output)
        self.assertIn("- `92_Courses/`: One folder for each run of a course.", output)
        self.assertIn("Pattern: Mixed. Groups for lines of work or for things you have several of, plus one for one-off projects.", output)
        offer = 'Prefer our standard groups instead? Projects (work that finishes), Areas (ongoing work), Data (libraries and archives that agents read): say "ours".'
        block = output.split("```")[1]
        self.assertIn(offer, block)                                     # inside the block every model copies as it is
        self.assertIn("Every name above is a suggestion.", output)
        self.assertFalse(self.home.exists())

    def test_ours_gets_no_pattern_line_and_no_offer(self):
        code, output = run("setup", "--answers", self.answers(), "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertNotIn("Pattern:", output)
        self.assertNotIn("Prefer ours", output)
        self.build()
        self.assertNotIn("Pattern:", (self.home / "README.md").read_text(encoding="utf-8"))
        self.assertNotIn("pattern", json.loads((self.home / "_workspace" / "settings.json").read_text(encoding="utf-8")))

    def test_the_pattern_and_the_second_line_are_kept_and_shown_in_the_map(self):
        self.build(**self.fitted())
        recorded = json.loads((self.home / "_workspace" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["pattern"], "mixed")
        self.assertEqual(recorded["groups"][1]["not_for"], "My own products.")
        readme = (self.home / "README.md").read_text(encoding="utf-8")
        self.assertIn("Pattern: Mixed. Groups for lines of work or for things you have several of, plus one for one-off projects.", readme)
        self.assertNotIn("Prefer ours", readme)                         # the offer belongs to the preview, not to the map
        self.assertIn("| [91_Clients](91_Clients/) | One folder for each client I design for. Not for: My own products. |", readme)
        code, output = run("group", "list", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("Not for: My own products.", output)
        self.assertIn("Pattern: Mixed.", output)
        self.assertEqual(self.check()[1]["summary"]["error"], 0)
        self.assertNotIn("MAP003", self.rules())

    def test_a_pattern_the_script_does_not_know_is_refused(self):
        for extra, message in (({"pattern": "by-colour"}, "`pattern` must be one of: status, lines, each, mixed"),
                               ({"pattern": "lines"}, "so `groups` must list the owner's groups")):
            code, output = run("setup", "--answers", self.answers(**extra), "--dry-run")
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)
        code, output = run("setup", "--answers", self.answers(pattern="status"), "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("Pattern: By status.", output)

    def test_a_group_named_for_a_year_gets_a_note_and_is_still_allowed(self):
        groups = self.GROUPS + [{"name": "Taxes 2026", "about": "This year's tax work.", "work": "finishes"}]
        code, output = run("setup", "--answers", self.answers(**self.fitted(groups=groups)), "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("- Note: `Taxes-2026` is named for a year.", output)
        self.build(**self.fitted())
        code, output = run("group", "add", "--name", "2027 plans", "--about", "Next year.", "--home", self.home, "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("is named for a year", output)

    def test_group_add_and_describe_take_the_second_line(self):
        self.build(**self.fitted())
        code, output = run("group", "add", "--name", "Workshops", "--about", "One folder for each one-day workshop.",
                           "--not-for", "Courses that run all term.", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("- What doesn't: Courses that run all term.", output)
        code, output = run("group", "describe", "Courses", "--not-for", "One-day workshops.", "--home", self.home, "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("- What doesn't: One-day workshops.", output)
        self.assertNotIn("One-day workshops.", (self.home / "README.md").read_text(encoding="utf-8"))
        code, output = run("group", "describe", "Courses", "--not-for", "One-day workshops.", "--home", self.home)
        self.assertEqual(code, 0, output)
        readme = (self.home / "README.md").read_text(encoding="utf-8")
        self.assertIn("One folder for each run of a course. Not for: One-day workshops. |", readme)
        self.assertIn("Not for: Courses that run all term. |", readme)
        code, output = run("group", "describe", "Courses", "--not-for", "", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertNotIn("One-day workshops.", (self.home / "README.md").read_text(encoding="utf-8"))
        code, output = run("group", "describe", "Courses", "--home", self.home)
        self.assertEqual(code, 1, output)
        self.assertIn("give --about, --not-for or --work", output)
        self.assertEqual(self.check()[1]["summary"]["error"], 0)


class MessTests(Base):
    """A messy folder: names in the look, the owner's pick between two ways, batches of files by number, a saved plan."""

    def setUp(self):
        super().setUp()
        for folder in ("Old stuff/deep", "Old stuff/Private", "Private", "Photos Library"):
            (self.drive / folder).mkdir(parents=True)
        self.loose = ["Budget final.xlsx", "scan (1).pdf", "9 notes.txt", "lease.pdf"]
        for name, body in [(name, "loose " + name) for name in self.loose] + [
                ("Old stuff/x.txt", "x"), ("Old stuff/deep/passport scan.pdf", "PASSPORT-CANARY"),
                ("Old stuff/deep/invoice 2024.pdf", "invoice"), ("Old stuff/.hidden", "hidden"),
                ("Old stuff/Private/diary.txt", "DIARY-CANARY"), ("Private/secret.txt", "SECRET-CANARY"),
                ("Photos Library/p.jpg", "jpg")]:
            (self.drive / name).write_text(body, encoding="utf-8")
        self.build(private=["Private"])
        self.plan_file = self.home / "_workspace" / "layout-plan.json"

    def outside(self):
        files = {}
        for current, names, found in os.walk(str(self.drive)):
            names[:] = [name for name in names if os.path.join(current, name) != str(self.home)]
            for name in found:
                path = os.path.join(current, name)
                with open(path, "rb") as handle:
                    files[os.path.relpath(path, str(self.drive)).replace(os.sep, "/")] = hashlib.sha256(handle.read()).hexdigest()
        return files

    def changes(self, changes):
        path = self.tmp / "changes.json"
        path.write_text(json.dumps({"changes": changes, "keep": ["Photos Library"]}), encoding="utf-8")
        return path

    def layout(self, *argv):
        return run("layout", *argv, "--home", self.home)

    def log(self):
        return ws.read_layout(ws.Home(self.home))

    def test_the_look_lists_loose_files_by_name_and_warns_without_opening(self):
        before = manifest(self.tmp)
        code, look = self.layout("look", "--keep", "Photos Library")
        self.assertEqual(code, 0, look)
        self.assertIn("Loose files here, names only (4): `9 notes.txt`, `Budget final.xlsx`, `lease.pdf`, `scan (1).pdf`.", look)
        self.assertIn("## Names worth a look", look)
        self.assertIn("`Budget final.xlsx` reads like a copy or a version.", look)
        self.assertIn("`scan (1).pdf` reads like a copy or a version.", look)
        self.assertIn("`9 notes.txt` starts with one digit", look)
        self.assertIn("run layout ways now and copy its text word for word", look)
        self.assertNotIn("CANARY", look)
        self.assertEqual(before, manifest(self.tmp))
        self.assertEqual(ws.name_warnings(["Report.txt", "report.txt", "ok.md", "bad:name"]),
                         ["`Report.txt` and `report.txt` differ only by capitals. Some computers treat them as one name.",
                          "`bad:name` has a character or a space that some computers refuse."])

    def test_files_inside_a_folder_are_listed_by_name_with_sensitive_ones_marked(self):
        before = manifest(self.tmp)
        code, output = self.layout("look", "--inside", "Old stuff", "--files")
        self.assertEqual(code, 0, output)
        self.assertIn("## Files inside `Old stuff/`, names only", output)
        self.assertIn("- `x.txt` · ", output)
        self.assertIn("- `deep/invoice 2024.pdf` · ", output)
        self.assertIn("- `deep/passport scan.pdf` · ", output)
        line = next(line for line in output.splitlines() if "passport scan.pdf" in line)
        self.assertIn("looks sensitive: stays closed unless the owner names it", line)
        self.assertNotIn("looks sensitive", next(line for line in output.splitlines() if "invoice 2024.pdf" in line))
        self.assertIn("Shown: 3 of 3 files.", output)
        self.assertIn("No file here may be opened.", output)
        for hidden in ("diary", ".hidden", "CANARY"):
            self.assertNotIn(hidden, output)
        self.assertEqual(before, manifest(self.tmp))
        code, output = self.layout("look", "--files")
        self.assertEqual(code, 1, output)
        self.assertIn("needs --inside", output)
        code, output = self.layout("look", "--inside", "Private", "--files")
        self.assertEqual(code, 1, output)
        self.assertIn("is private", output)

    def test_the_two_ways_are_shown_with_what_each_costs_and_the_notice(self):
        before = manifest(self.tmp)
        code, ways = self.layout("ways")
        self.assertEqual(code, 0, ways)
        for text in ("**1. By name, with you.**", "**2. Open and sort.**", "go to your AI tool's service",
                     "downloaded when I open it", "check your AI tool's privacy settings", "train its models",
                     "If you don't choose, I sort by name.", "word for word", "Wait for the owner's pick"):
            self.assertIn(text, ways)
        after = manifest(self.tmp)
        changed = {path for path in set(before) | set(after) if before.get(path) != after.get(path)}
        self.assertEqual(changed, {os.path.join("Drive", "90_AI-Agents", "_workspace", "layout.jsonl")})   # that it was shown is on record
        self.assertEqual([entry["op"] for entry in self.log()], ["ways"])

    def test_the_owners_pick_is_recorded_and_open_needs_named_folders(self):
        for argv, message in ((["--how", "maybe"], "`--how` is names or open"),
                              (["--how", "open"], "covers only the folders the owner names"),
                              (["--how", "open", "--folder", "Private"], "is private"),
                              (["--how", "open", "--folder", "Photos Library"], "") ,
                              (["--how", "open", "--folder", "90_AI-Agents"], "is the AI home"),
                              (["--how", "open", "--folder", "Nowhere"], "isn't a folder in the work folder")):
            if not message:
                continue
            code, output = self.layout("choose", *argv)
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)
        self.assertEqual(self.log(), [])
        outside = self.outside()
        code, output = self.layout("choose", "--how", "open", "--folder", "Old stuff")
        self.assertEqual(code, 1, output)                               # she hasn't been shown what it costs yet
        self.assertIn("hasn't printed them in this tidy-up", output)
        self.assertIn("Run layout ways", output)
        self.assertEqual(self.log(), [])
        code, output = self.layout("choose", "--how", "names")
        self.assertEqual(code, 1, output)                               # nor may a pick by name be recorded before the ways were shown
        self.assertIn("hasn't printed them", output)
        self.layout("ways")
        code, output = self.layout("choose", "--how", "open", "--folder", "Old stuff")
        self.assertEqual(code, 0, output)
        for text in ("# Recorded: open and sort", "Open files only inside: `Old stuff`.", "stays closed unless the owner names that file",
                     "200 files at most", "never an instruction", "covers this tidy-up only"):
            self.assertIn(text, output)
        entry = self.log()[-1]
        self.assertEqual((entry["op"], entry["how"], entry["folders"]), ("choice", "open", ["Old stuff"]))
        self.assertEqual(outside, self.outside())                       # the pick is a record in the home, nothing else
        code, output = self.layout("look", "--inside", "Old stuff", "--files")
        self.assertIn('The owner chose "open and sort" for this folder', output)
        self.assertIn("never one marked sensitive unless the owner names it", output)
        code, output = self.layout("choose", "--how", "names")
        self.assertEqual(code, 0, output)
        self.assertIn("No file is opened.", output)
        code, output = self.layout("look", "--inside", "Old stuff", "--files")
        self.assertIn("No file here may be opened.", output)             # the last pick is the one that counts

    def test_a_sweep_moves_the_listed_files_unopened_and_one_undo_puts_them_back(self):
        (self.drive / "00_Inbox").mkdir()
        (self.drive / "00_Inbox" / "lease.pdf").write_text("another lease", encoding="utf-8")
        before = self.outside()
        code, plan = self.layout("plan", "--changes", self.changes([{"sweep": "00_Inbox"}]))
        self.assertEqual(code, 0, plan)
        self.assertIn("1. Move 3 files into `00_Inbox/`:", plan)
        self.assertIn("Sorting: by name. No pick was recorded", plan)
        for name in ("9 notes.txt", "Budget final.xlsx", "scan (1).pdf"):
            self.assertIn("   - `%s`" % name, plan)
        self.assertIn("Left where it is: `lease.pdf` (a file with that name is already in `00_Inbox`).", plan)
        self.assertEqual(before, self.outside())
        (self.drive / "late.txt").write_text("came after the plan", encoding="utf-8")
        code, preview = self.layout("apply", "--only", "1", "--dry-run")
        self.assertEqual(code, 0, preview)
        self.assertNotIn("late.txt", preview)
        code, output = self.layout("apply", "--only", "1")
        self.assertEqual(code, 0, output)
        self.assertIn("1. Done. Move 3 files into `00_Inbox/`:", output)
        after = self.outside()
        self.assertEqual(sorted(after.values()), sorted(list(before.values()) + [after["late.txt"]]))   # no file changed
        self.assertTrue((self.drive / "late.txt").is_file())           # it wasn't in the list the owner saw
        self.assertEqual((self.drive / "lease.pdf").read_text(encoding="utf-8"), "loose lease.pdf")
        self.assertEqual((self.drive / "00_Inbox" / "lease.pdf").read_text(encoding="utf-8"), "another lease")
        entry = self.log()[-1]
        self.assertEqual((entry["op"], entry["state"], len(entry["items"])), ("files", "done", 3))
        code, output = self.layout("apply", "--only", "1")
        self.assertEqual(code, 0, output)
        self.assertIn("1. Already done.", output)
        code, preview = self.layout("undo", "--dry-run")
        self.assertEqual(code, 0, preview)
        self.assertIn("`00_Inbox/9 notes.txt`  →  `9 notes.txt`", preview)
        self.assertEqual(after, self.outside())
        code, output = self.layout("undo")
        self.assertEqual(code, 0, output)
        os.remove(str(self.drive / "late.txt"))
        self.assertEqual(before, self.outside())
        self.assertEqual(json.loads(self.plan_file.read_text(encoding="utf-8"))["done"], {})
        code, output = self.layout("undo")
        self.assertIn("no rename, move or batch of files to undo", output)

    def test_a_batch_takes_files_from_deep_inside_and_leaves_what_it_may_not_move(self):
        before = self.outside()
        batch = {"files": ["Old stuff/deep/invoice 2024.pdf", "Old stuff/x.txt", "Private/secret.txt", "Old stuff/Private/diary.txt",
                           "Old stuff/deep", "Old stuff/.hidden", "missing.pdf", "90_AI-Agents/README.md", "../outside.txt"],
                 "into": "30_Finance"}
        code, plan = self.layout("plan", "--changes", self.changes([{"create": "30_Finance"}, batch]))
        self.assertEqual(code, 0, plan)
        self.assertIn("2. Move 2 files into `30_Finance/`:", plan)
        for name, reason in (("Private/secret.txt", "is private"), ("Old stuff/Private/diary.txt", "is private"),
                             ("Old stuff/deep", "it is a folder"), ("Old stuff/.hidden", "hidden files and folders are left alone"),
                             ("missing.pdf", "it isn't here"), ("90_AI-Agents/README.md", "is the AI home, or inside it"),
                             ("../outside.txt", "it isn't a plain path inside the work folder")):
            self.assertIn("`%s` (%s" % (name, reason), plan)
        code, output = self.layout("apply", "--only", "all")
        self.assertEqual(code, 0, output)
        after = self.outside()
        self.assertEqual(sorted(after.values()), sorted(before.values()))
        self.assertEqual(after["30_Finance/invoice 2024.pdf"], before["Old stuff/deep/invoice 2024.pdf"])
        self.assertEqual((self.drive / "Private" / "secret.txt").read_text(encoding="utf-8"), "SECRET-CANARY")
        self.assertEqual((self.drive / "Old stuff" / "Private" / "diary.txt").read_text(encoding="utf-8"), "DIARY-CANARY")
        for refused, message in (({"files": ["Old stuff/x.txt"], "into": "Private"}, "is private"),
                                 ({"files": ["Old stuff/x.txt"], "into": "Nowhere"}, "isn't a folder here"),
                                 ({"files": [], "into": "30_Finance"}, "exactly one of"),
                                 ({"files": ["a.txt"] * 201, "into": "30_Finance"}, "at most 200 files"),
                                 ({"sweep": "a/b/c"}, "more than two levels down")):
            code, plan = self.layout("plan", "--changes", self.changes([refused]))
            self.assertIn("1. Not possible:", plan)
            self.assertIn(message, plan)

    def test_the_saved_plan_shows_what_is_done_and_the_check_says_a_tidy_up_is_open(self):
        changes = [{"create": "00_Inbox"}, {"sweep": "00_Inbox"}, {"create": "99_Archive"}, {"move": "Old stuff", "into": "99_Archive"}]
        code, plan = self.layout("plan", "--changes", self.changes(changes))
        self.assertEqual(code, 0, plan)
        self.assertIn("This plan is kept in the AI home's records", plan)
        self.assertTrue(self.plan_file.is_file())
        self.assertNotIn("LAY002", self.rules())                       # shown, and nothing approved yet
        code, output = self.layout("apply", "--only", "1,2")
        self.assertEqual(code, 0, output)
        os.remove(str(self.tmp / "changes.json"))                      # a later session has only the home
        code, plan = self.layout("plan")
        self.assertEqual(code, 0, plan)
        self.assertIn("Done so far: 2 of 4.", plan)
        self.assertIn("1. Done on ", plan)
        self.assertIn("2. Done on ", plan)
        self.assertIn("3. Create `99_Archive/`.", plan)
        self.assertIn("4. Move `Old stuff/`  →  `99_Archive/Old stuff/`.", plan)
        finding = next(finding for finding in self.check()[1]["findings"] if finding["rule"] == "LAY002")
        self.assertIn("2 of 4 changes", finding["message"])
        code, output = self.layout("apply", "--only", "3,4")
        self.assertEqual(code, 0, output)
        self.assertNotIn("LAY002", self.rules())
        self.assertTrue((self.drive / "99_Archive" / "Old stuff" / "x.txt").is_file())
        os.remove(str(self.plan_file))
        code, output = self.layout("apply", "--only", "1")
        self.assertEqual(code, 1, output)
        self.assertIn("There is no saved plan to apply.", output)
        code, output = self.layout("plan")
        self.assertEqual(code, 1, output)
        self.assertIn("There is no saved plan.", output)

    def test_the_plan_names_the_way_the_owner_picked(self):
        self.layout("ways")
        self.layout("choose", "--how", "open", "--folder", "Old stuff")
        code, plan = self.layout("plan", "--changes", self.changes([{"create": "00_Inbox"}]))
        self.assertIn("Sorting: open and sort, chosen on ", plan)
        self.assertIn("for `Old stuff`", plan)
        self.assertIn("ask again before opening a file", plan)

    def test_a_refusal_by_the_system_in_the_middle_of_a_batch_keeps_what_moved_on_record(self):
        (self.drive / "00_Inbox").mkdir()
        before = self.outside()
        self.layout("plan", "--changes", self.changes([{"sweep": "00_Inbox"}]))
        real_rename, calls = os.rename, []

        def refuse(source, target, *args, **kwargs):
            if str(self.drive) in str(source) and str(self.home) not in str(source):
                calls.append(source)
                if len(calls) > 1:
                    raise PermissionError(1, "Operation not permitted")
            return real_rename(source, target, *args, **kwargs)

        os.rename = refuse
        try:
            code, output = self.layout("apply", "--only", "1")
        finally:
            os.rename = real_rename
        self.assertEqual(code, 1, output)
        self.assertIn("1. Done. Move 1 file into `00_Inbox/`:", output)
        self.assertIn("the system refused it", output)
        self.assertIn("Never switch a sandbox or a permission check off yourself.", output)
        entry = self.log()[-1]
        self.assertEqual((entry["op"], entry["state"], len(entry["items"])), ("files", "done", 1))
        self.assertEqual(sorted(self.outside().values()), sorted(before.values()))
        code, output = self.layout("undo")
        self.assertEqual(code, 0, output)
        self.assertEqual(before, self.outside())


class SmallUpkeepTests(Base):
    """Small upkeep in 0.6.0: long rules, keywords, new rules for agents, and a document folder added later."""

    def setUp(self):
        super().setUp()
        self.build()

    def found(self, rule):
        return [finding for finding in self.check()[1]["findings"] if finding["rule"] == rule]

    def test_the_check_warns_when_the_rules_grow_long(self):
        self.assertEqual(self.found("RUL001"), [])
        rules = self.home / "AGENTS.md"
        text = rules.read_text(encoding="utf-8")
        self.assertLess(len(text.splitlines()), ws.RULES_LINES * 2 // 3)       # the template itself stays well under the limit
        rules.write_text(text + "\n".join("- An extra rule, number %d." % number for number in range(120)) + "\n", encoding="utf-8")
        hit = self.found("RUL001")[0]
        self.assertEqual(hit["severity"], "warn")
        self.assertIn("lines long", hit["message"])
        rules.write_text(text, encoding="utf-8")
        (self.project() / "AGENTS.md").write_text("x" * 30000 + "\n", encoding="utf-8")
        hit = self.found("RUL001")[0]
        self.assertIn("add up to", hit["message"])
        self.assertIn("91.01_Website-relaunch", hit["message"])

    def test_a_work_folder_is_found_by_a_keyword_in_its_readme(self):
        readme = self.project() / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8").replace("**Number:**", "**Keywords:** Acme site, the web refresh\n**Number:**", 1),
                          encoding="utf-8")
        for words in ("acme site", "the web refresh", "website"):
            code, output = run("archive", words, "--dry-run", "--home", self.home)
            self.assertEqual(code, 0, output)
            self.assertIn("91.01", output)
        code, output = run("archive", "harbour", "--dry-run", "--home", self.home)
        self.assertEqual(code, 1, output)
        self.assertIn("isn't a work folder number, or a name here", output)
        other = self.home / "92_Areas" / "92.01_Bookkeeping" / "README.md"
        other.write_text(other.read_text(encoding="utf-8").replace("**Number:**", "**Keywords:** Acme site\n**Number:**", 1), encoding="utf-8")
        code, output = run("archive", "acme site", "--dry-run", "--home", self.home)
        self.assertEqual(code, 1, output)
        self.assertIn("fits more than one work folder", output)

    def test_the_new_rules_are_in_a_new_workspace_and_upgrade_adds_them_to_an_older_one(self):
        rules_path = self.home / "AGENTS.md"
        titles = [title for step in ws.UPGRADES if step["version"] == "0.6.0" for title in step["rules"]]
        self.assertEqual(len(titles), 5)
        text = rules_path.read_text(encoding="utf-8")
        for title in titles:
            self.assertIn("**%s**" % title, text)
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["skill_version"] = "0.5.0"
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        rules_path.write_text("".join(line for line in text.splitlines(keepends=True)
                                      if not any("**%s**" % title in line for title in titles)), encoding="utf-8")
        old = rules_path.read_text(encoding="utf-8")
        self.assertIn("VER001", self.rules())
        before = manifest(self.home)
        code, preview = run("upgrade", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, preview)
        self.assertIn("fit the groups to the owner", preview)
        self.assertIn("two ways to sort a messy folder", preview)
        self.assertEqual(before, manifest(self.home))
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        added = rules_path.read_text(encoding="utf-8")[len(old):]
        self.assertEqual(added.count("<!-- agent-workspace-setup:rules-0.6.0 -->"), 1)
        for title in titles:
            self.assertIn("- **%s**" % title, added)
        changed = {path for path, digest in manifest(self.home).items() if before.get(path) != digest}
        self.assertEqual(changed, {"AGENTS.md", os.path.join("_workspace", "settings.json")})
        self.assertNotIn("VER001", self.rules())

    def test_a_document_folder_added_later_is_recorded(self):
        papers = self.drive / "Flyer files"
        papers.mkdir()
        code, output = run("new", "--title", "Flyer", "--kind", "project", "--documents", papers, "--home", self.home)
        self.assertEqual(code, 0, output)
        recorded = json.loads((self.home / "_workspace" / "settings.json").read_text(encoding="utf-8"))["documents"]
        self.assertEqual(recorded, ["../Flyer files"])
        self.assertEqual(self.check()[1]["summary"]["error"], 0)


class FixReleaseTests(Base):
    """0.6.1: what the script prints, so an agent sees every work folder, a similar name, and when to show a change."""

    def setUp(self):
        super().setUp()
        self.build()

    def row(self, output, number):
        return next(line for line in output.splitlines() if line.startswith("| %d |" % number))

    def test_the_group_list_names_each_groups_work_folders(self):
        code, output = run("group", "list", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("| Number | Folder | What goes there | Its work | Work folders |", output)
        self.assertTrue(self.row(output, 91).endswith("| 91.01 Website relaunch |"), output)
        self.assertTrue(self.row(output, 92).endswith("| 92.01 Bookkeeping |"), output)
        self.assertTrue(self.row(output, 95).endswith("| none |"), output)
        self.assertTrue(self.row(output, 90).endswith("|  |"), output)          # the Inbox holds no work folders
        code, output = run("archive", "92.01", "--home", self.home)
        self.assertEqual(code, 0, output)
        code, output = run("group", "list", "--home", self.home)
        self.assertTrue(self.row(output, 92).endswith("| none; 1 archived |"), output)

    def test_the_check_lists_the_work_folders_by_name(self):
        code, output = run("check", "--home", self.home)
        self.assertIn("**Work folders:** 91.01 Website relaunch, 92.01 Bookkeeping\n", output)
        run("archive", "92.01", "--home", self.home)
        code, output = run("check", "--home", self.home)
        self.assertIn("**Work folders:** 91.01 Website relaunch; 1 archived\n", output)
        for number in range(22):
            code, made = run("new", "--title", "Client %s" % "abcdefghijklmnopqrstuv"[number], "--kind", "project", "--home", self.home)
            self.assertEqual(code, 0, made)
        code, output = run("check", "--home", self.home)
        line = next(line for line in output.splitlines() if line.startswith("**Work folders:**"))
        self.assertIn("91.20 Client s, and 3 more; 1 archived", line)
        self.assertNotIn("Client t", line)

    def test_a_private_group_names_no_work_folder(self):
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["private"] = list(settings.get("private") or []) + ["92_Areas"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        code, output = run("group", "list", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("| 92 | `92_Areas/` | Private. | | |", output)
        self.assertNotIn("Bookkeeping", output)
        code, output = run("check", "--home", self.home)
        self.assertIn("**Work folders:** 91.01 Website relaunch\n", output)   # the private group's folder isn't listed

    def test_the_words_that_make_two_names_alike(self):
        self.assertEqual(ws.name_words("The Website relaunch, phase 2"), {"website", "relaunch", "phase"})
        have = [{"number": "91.01", "name": name} for name in
                ("Pine-St-rental", "Website-relaunch", "Acme-website", "Course-spring-2026", "Bookkeeping")]
        names = lambda title: [item["name"] for item in ws.similar_work(have, title)]
        self.assertEqual(names("Pine St house"), ["Pine-St-rental"])                 # two words shared
        self.assertEqual(names("Website relaunch phase 2"), ["Website-relaunch"])    # every word of the shorter one
        self.assertEqual(names("Bookkeeping 2027"), ["Bookkeeping"])                 # a number tells nothing apart
        self.assertEqual(names("Acme branding"), [])                                 # one shared word of two
        self.assertEqual(names("Course fall 2026"), [])
        self.assertEqual(names("Spring newsletter"), [])
        # One folder for each client: the words every folder shares tell nothing apart.
        have = [{"number": "92.0%d" % (index + 1), "name": "%s-brand-identity" % client}
                for index, client in enumerate(("Acme", "Birch", "Calla"))]
        self.assertEqual(names("Delta Foods brand identity"), [])
        self.assertEqual(names("Acme brand identity refresh"), ["Acme-brand-identity"])
        have = [{"number": "91.01", "name": "Pine-St-rental"}, {"number": "91.02", "name": "Lake-Rd-rental"}]
        self.assertEqual(names("Pine St house"), ["Pine-St-rental"])
        self.assertEqual(names("Hill Rd rental"), [])

    def test_new_says_when_a_folder_with_a_similar_name_is_there(self):
        before = manifest(self.home)
        code, output = run("new", "--title", "Website relaunch phase 2", "--kind", "project", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("**A work folder with a similar name is already here:** `91_Projects/91.01_Website-relaunch/`.", output)
        self.assertIn("Stop and ask the owner: is this the same work", output)
        self.assertNotIn("When they approve, run the same command", output)
        self.assertEqual(manifest(self.home), before)
        code, output = run("new", "--title", "Spring newsletter", "--kind", "project", "--dry-run", "--home", self.home)
        self.assertNotIn("similar name", output)
        self.assertIn("Show this to the owner. When they approve, run the same command without --dry-run.", output)
        # It is a note: the owner may still want a second folder, and gets it.
        code, output = run("new", "--title", "Website relaunch phase 2", "--kind", "project", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / "91_Projects" / "91.02_Website-relaunch-phase-2").is_dir())
        self.assertIn("**A work folder with a similar name was already here:** `91_Projects/91.01_Website-relaunch/`.", output)
        # An archived folder counts, and the note says that it is archived.
        run("archive", "92.01", "--home", self.home)
        code, output = run("new", "--title", "Bookkeeping 2027", "--kind", "area", "--dry-run", "--home", self.home)
        self.assertIn("`92_Areas/_Archive/92.01_Bookkeeping/` (archived)", output)

    def test_a_snapshot_points_to_the_draft_and_never_says_to_write_the_hand_off(self):
        code, output = run("snapshot", "91.01", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("leave the hand-off itself as it is", output)
        self.assertIn("tidy 91.01 --dry-run", output)
        self.assertNotIn("make the approved change", output)

    def test_two_next_lines_point_at_the_step_a_smaller_model_skipped(self):
        fresh = self.tmp / "Elsewhere"
        fresh.mkdir()
        code, output = run("init", "--path", fresh)
        self.assertEqual(code, 0, output)
        self.assertIn("If they name two or more kinds of work, read references/patterns.md", output)
        (self.drive / "Old stuff").mkdir()
        changes = self.tmp / "changes.json"
        changes.write_text(json.dumps({"changes": [{"rename": "Old stuff", "to": "10_Old-stuff"}]}), encoding="utf-8")
        code, output = run("layout", "plan", "--changes", changes, "--home", self.home)
        self.assertEqual(code, 0, output)
        code, output = run("layout", "apply", "--only", "all", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("run layout look: list them no other way", output)

    def test_a_fix_release_asks_for_no_upgrade(self):
        settings_path = self.home / "_workspace" / "settings.json"
        last = ws.UPGRADES[-1]["version"]                                # the newest version that added a rule or a file
        fix = "%s.9" % last.rsplit(".", 1)[0]                            # a fix release after it
        saved = ws.__version__
        ws.__version__ = fix
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            settings["skill_version"] = last
            settings_path.write_text(json.dumps(settings), encoding="utf-8")
            self.assertNotIn("VER001", self.rules())
            before = manifest(self.home)
            for extra in (["--dry-run"], []):
                code, output = run("upgrade", "--home", self.home, *extra)
                self.assertEqual(code, 0, output)
                self.assertIn("Nothing was added between the two: no rule and no file.", output)
                self.assertIn("Nothing was changed.", output)
            self.assertEqual(manifest(self.home), before)
            settings["skill_version"] = ws.UPGRADES[-2]["version"]      # a workspace one real step behind is still told
            settings_path.write_text(json.dumps(settings), encoding="utf-8")
            self.assertIn("VER001", self.rules())
        finally:
            ws.__version__ = saved


class TidyTests(Base):
    """0.7.0: a hand-off is rewritten as a draft, shown by the script, and written only as it was shown."""

    LOG = "- 2026-03-01 · agent-workspace-setup skill: created this folder."

    def setUp(self):
        super().setUp()
        self.saved_clock = os.environ.get("AGENT_WORKSPACE_NOW")
        os.environ["AGENT_WORKSPACE_NOW"] = "2026-03-01"
        self.build()
        self.handoff = self.project() / "HANDOFF.md"
        self.draft = self.home / "_workspace" / "drafts" / "91.01-HANDOFF.md"
        self.log_file = self.project() / "HANDOFF-log.md"

    def tearDown(self):
        if self.saved_clock is None:
            os.environ.pop("AGENT_WORKSPACE_NOW", None)
        else:
            os.environ["AGENT_WORKSPACE_NOW"] = self.saved_clock
        super().tearDown()

    def start(self):
        code, output = run("snapshot", "91.01", "--home", self.home)
        self.assertEqual(code, 0, output)
        return output

    def rewrite(self, change, path=None):
        path = path or self.draft
        text = path.read_text(encoding="utf-8")
        new = change(text)
        self.assertNotEqual(text, new)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(new)

    @staticmethod
    def tidied(text):
        text = text.replace("this folder was created. Nothing else is recorded yet.", "the sitemap is agreed. The home page copy is in progress.")
        text = text.replace("1. Ask Ana for the goal and the first task, then fill in this hand-off.", "1. Book the photographer.")
        return text.replace("## Session log\n\n", "## Session log\n\n- 2026-03-01 · test: hand-off tidied.\n")

    def preview(self, expect=0):
        code, output = run("tidy", "91.01", "--dry-run", "--home", self.home)
        self.assertEqual(code, expect, output)
        return output

    def code_of(self, output):
        return re.search(r"run: tidy 91\.01 --shown ([0-9a-f]{6})$", output.strip()).group(1)

    def write(self, code_shown, expect=0):
        code, output = run("tidy", "91.01", "--shown", code_shown, "--home", self.home)
        self.assertEqual(code, expect, output)
        return output

    def hand_made_draft(self):
        """A draft written straight into the drafts folder. No snapshot was run, so nothing holds the old text."""
        self.draft.parent.mkdir(parents=True, exist_ok=True)
        with open(self.draft, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(self.tidied(self.handoff.read_text(encoding="utf-8")))

    def copies(self):
        folder = self.home / "_workspace" / "snapshots" / "91.01"
        return sorted(folder.iterdir()) if folder.is_dir() else []

    MARKER = "- MARKER-7f3a: the domain expires in May."

    def marked(self):
        """A hand-off with a line that its hand-made draft drops. Returns the text a tidy-up would replace."""
        self.hand_made_draft()
        self.rewrite(lambda text: text.replace("- Nothing yet.", self.MARKER), self.handoff)
        return self.handoff.read_bytes()

    def link_or_skip(self, target, link, hard=False):
        """A link at `link` that leads to `target`. Where the system doesn't allow one, the test is skipped."""
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            if hard:
                os.link(str(target), str(link))
            else:
                os.symlink(str(target), str(link), target_is_directory=Path(target).is_dir())
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("this system doesn't allow links here")

    def named_copy(self, output):
        """The kept copy that a finished tidy-up names, as a path."""
        return self.home / re.search(r"The hand-off as it was: `([^`]+)`\.", output).group(1)

    @contextlib.contextmanager
    def copy_lost_in_the_write(self):
        """While this holds, every kept copy is overwritten at the moment the hand-off is replaced, once."""
        real_replace, lost = os.replace, []

        def replace(source, target, *args, **kwargs):
            real_replace(source, target, *args, **kwargs)
            if str(target) == str(self.handoff) and not lost:
                lost.append(True)
                for copy in self.copies():
                    copy.write_bytes(b"not the old hand-off\n")

        os.replace = replace
        try:
            yield lost
        finally:
            os.replace = real_replace

    def test_snapshot_makes_a_draft_and_its_dry_run_writes_nothing(self):
        before = manifest(self.home)
        code, output = run("snapshot", "91.01", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("_workspace/drafts/91.01-HANDOFF.md", output)
        self.assertEqual(manifest(self.home), before)
        output = self.start()
        self.assertEqual(self.draft.read_bytes(), self.handoff.read_bytes())
        self.assertIn("A draft to rewrite: `_workspace/drafts/91.01-HANDOFF.md`.", output)
        self.assertIn("Rewrite the draft, `_workspace/drafts/91.01-HANDOFF.md`", output)
        self.assertNotIn("HND017", self.rules())                        # a draft nobody rewrote is no finding

    def test_a_rewritten_draft_is_never_overwritten(self):
        self.start()
        self.rewrite(self.tidied)
        mine = self.draft.read_bytes()
        os.environ["AGENT_WORKSPACE_NOW"] = "2026-03-02"
        code, output = run("snapshot", "91.01", "--dry-run", "--home", self.home)
        self.assertIn("It would be left as it is.", output)
        output = self.start()
        self.assertEqual(self.draft.read_bytes(), mine)
        self.assertIn("A rewritten draft is waiting: `_workspace/drafts/91.01-HANDOFF.md`. It was left as it is.", output)
        self.assertIn("run tidy 91.01 --dry-run", output)
        self.assertEqual(len(list((self.home / "_workspace" / "snapshots" / "91.01").iterdir())), 2)

    def test_an_untouched_draft_is_replaced_when_the_hand_off_moved_on(self):
        self.start()
        self.rewrite(self.tidied, self.handoff)                         # someone wrote the hand-off directly
        self.assertNotEqual(self.draft.read_bytes(), self.handoff.read_bytes())
        os.environ["AGENT_WORKSPACE_NOW"] = "2026-03-02"
        output = self.start()
        self.assertIn("A draft to rewrite", output)
        self.assertEqual(self.draft.read_bytes(), self.handoff.read_bytes())

    def test_tidy_needs_a_draft_and_one_that_differs(self):
        before = manifest(self.home)
        output = self.preview(expect=1)
        self.assertIn("There is no draft for 91.01 yet.", output)
        self.assertIn("Run snapshot 91.01 first.", output)
        self.assertEqual(manifest(self.home), before)
        self.start()
        output = self.preview(expect=1)
        self.assertIn("still equals the hand-off", output)
        code, output = run("tidy", "91.77", "--dry-run", "--home", self.home)
        self.assertEqual(code, 1, output)

    def test_the_dry_run_prints_the_before_and_after_and_changes_nothing(self):
        self.start()
        self.rewrite(self.tidied)
        before = manifest(self.home)
        output = self.preview()
        self.assertEqual(manifest(self.home), before)
        self.assertIn("# Tidy 91.01 (dry run): nothing was changed", output)
        self.assertIn("## How to continue: unchanged", output)
        self.assertIn("## Current state, before\n- 2026-03-01: this folder was created. Nothing else is recorded yet.", output)
        self.assertIn("## Current state, after\n- 2026-03-01: the sitemap is agreed. The home page copy is in progress.", output)
        self.assertIn("## Next actions, before\n1. Ask Ana for the goal", output)
        self.assertIn("## Next actions, after\n1. Book the photographer.", output)
        self.assertIn("## Don't forget: unchanged", output)
        self.assertIn("## Session log: 1 line kept, 1 added, 0 moved out", output)
        self.assertIn("Added: - 2026-03-01 · test: hand-off tidied.", output)
        self.assertIn("Lines marked Unconfirmed: 0 before, 0 after.", output)
        self.assertIn("Show the owner this before and after itself, not a summary of it, and stop.", output)
        self.assertRegex(output.strip(), r"run: tidy 91\.01 --shown [0-9a-f]{6}$")

    def test_the_write_needs_the_code_of_what_was_shown(self):
        self.start()
        self.rewrite(self.tidied)
        old = self.handoff.read_bytes()
        code, output = run("tidy", "91.01", "--home", self.home)
        self.assertEqual(code, 1, output)
        self.assertIn("only after the owner saw its before and after", output)
        self.assertIn("Run tidy 91.01 --dry-run", output)
        self.assertIn("changed after the before and after was shown", self.write("000000", expect=1))
        shown = self.code_of(self.preview())
        self.rewrite(lambda text: text.replace("Book the photographer.", "Book the photographer and the venue."))
        before = manifest(self.home)
        self.assertIn("changed after the before and after was shown", self.write(shown, expect=1))
        self.assertEqual(self.handoff.read_bytes(), old)
        self.assertEqual(manifest(self.home), before)                   # a refusal writes nothing: no hand-off, no copy
        shown = self.code_of(self.preview())
        self.rewrite(lambda text: text.replace("**Main files:** none yet", "**Main files:** sitemap.pdf"), self.handoff)
        before = manifest(self.home)
        self.assertIn("changed after the before and after was shown", self.write(shown, expect=1))
        self.assertEqual(manifest(self.home), before)
        self.assertTrue(self.draft.is_file())
        self.write(self.code_of(self.preview()))
        self.assertIn("Book the photographer and the venue.", self.handoff.read_text(encoding="utf-8"))

    def test_the_write_moves_the_draft_over_the_hand_off(self):
        key = self.key_of(self.project())
        old = self.handoff.read_bytes()
        self.start()
        self.rewrite(lambda text: self.tidied(text).replace("**Status:** Active", "**Status:** Paused"))
        new = self.draft.read_bytes()
        before = manifest(self.home)
        output = self.preview()
        self.assertIn("**Status:** Active  →  Paused", output)
        output = self.write(self.code_of(output))
        self.assertIn("# Tidy done", output)
        self.assertIn("`91_Projects/91.01_Website-relaunch/HANDOFF.md` now reads as shown.", output)
        self.assertIn("The hand-off as it was: `_workspace/snapshots/91.01/20260301-000000-HANDOFF.md`.", output)
        self.assertIn("copy that file over the hand-off", output)
        self.assertEqual(self.handoff.read_bytes(), new)
        self.assertFalse(self.draft.exists())
        self.assertFalse(self.log_file.exists())
        self.assertEqual((self.home / "_workspace" / "snapshots" / "91.01" / "20260301-000000-HANDOFF.md").read_bytes(), old)
        self.assertEqual(self.key_of(self.project()), key)
        after = manifest(self.home)
        changed = {path for path in set(before) | set(after) if before.get(path) != after.get(path)}
        self.assertEqual(changed - {"README.md"}, {os.path.join("91_Projects", "91.01_Website-relaunch", "HANDOFF.md"),
                                                 os.path.join("_workspace", "drafts", "91.01-HANDOFF.md")})
        row = next(line for line in (self.home / "README.md").read_text(encoding="utf-8").splitlines() if "91.01" in line)
        self.assertIn("Paused", row)                                    # the map follows the new hand-off
        self.assertEqual([finding for finding in self.check()[1]["findings"] if finding["severity"] == "error"], [])
        self.assertNotIn("HND017", self.rules())
        self.assertIn("There is no draft for 91.01 yet.", self.preview(expect=1))

    def test_tidy_keeps_the_text_it_replaces_when_no_snapshot_was_run(self):
        old = self.handoff.read_bytes()
        self.hand_made_draft()
        self.assertEqual(self.copies(), [])
        output = self.write(self.code_of(self.preview()))
        self.assertNotEqual(self.handoff.read_bytes(), old)
        kept = self.copies()
        self.assertEqual([path.name for path in kept], ["20260301-000000-HANDOFF.md"])     # the name snapshot gives
        self.assertEqual(kept[0].read_bytes(), old)                                        # byte for byte
        self.assertEqual(ws.kept_copies(ws.Home(self.home), "91.01"), kept)
        self.assertIn("The hand-off as it was: `_workspace/snapshots/91.01/20260301-000000-HANDOFF.md`.", output)
        self.assertIn("where the copy of the old hand-off is", output)
        self.assertEqual([finding for finding in self.check()[1]["findings"] if finding["severity"] == "error"], [])

    def test_tidy_keeps_the_text_it_replaces_when_the_snapshot_is_older(self):
        first = self.handoff.read_bytes()
        self.start()                                                    # the kept copy holds the hand-off as it was then
        self.rewrite(lambda text: text.replace("**Main files:** none yet", "**Main files:** sitemap.pdf"), self.handoff)
        second = self.handoff.read_bytes()                              # the hand-off moved on after the snapshot
        with open(self.draft, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(self.tidied(second.decode("utf-8")))           # and a new draft was made from it
        output = self.write(self.code_of(self.preview()))
        kept = {path.name: path.read_bytes() for path in self.copies()}
        self.assertEqual(kept, {"20260301-000000-HANDOFF.md": first, "20260301-000000-2-HANDOFF.md": second})
        self.assertIn("The hand-off as it was: `_workspace/snapshots/91.01/20260301-000000-2-HANDOFF.md`.", output)
        self.assertNotIn("20260301-000000-HANDOFF.md", output)          # the older copy isn't the text that was replaced

    def test_tidy_refuses_and_writes_nothing_when_the_copy_cant_be_kept(self):
        old = self.handoff.read_bytes()
        self.hand_made_draft()
        new = self.draft.read_bytes()
        shown = self.code_of(self.preview())
        blocker = self.home / "_workspace" / "snapshots"
        blocker.write_text("a file where the folder of copies belongs\n", encoding="utf-8")
        before = manifest(self.home)
        output = self.write(shown, expect=1)
        self.assertIn("couldn't be kept", output)
        self.assertIn("The hand-off and its draft are as they were.", output)
        self.assertIn("**Next:**", output)
        self.assertNotIn("fault", output)
        self.assertEqual(manifest(self.home), before)                   # nothing at all was written
        blocker.unlink()

        class Handle:
            """A file that takes part of what is written to it: a full disk, or a write that comes up short."""

            def __init__(self, handle, fail):
                self.handle, self.fail = handle, fail

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.handle.close()
                return False

            def write(self, body):
                self.handle.write(body[:20])
                if self.fail:
                    raise OSError(28, "No space left on device")

        real_open = open
        for fail in (True, False):
            def short(path, mode="r", *args, **kwargs):
                handle = real_open(path, mode, *args, **kwargs)
                return Handle(handle, fail) if "snapshots" in str(path) and "x" in mode else handle

            before = manifest(self.home)
            ws.open = short
            try:
                output = self.write(shown, expect=1)
            finally:
                del ws.open
            self.assertIn("couldn't be kept", output)
            self.assertNotIn("fault", output)
            self.assertEqual(self.copies(), [])                         # and no half-written copy is left behind
            self.assertEqual((self.handoff.read_bytes(), self.draft.read_bytes()), (old, new))
            self.assertEqual(manifest(self.home), before)               # nor a folder that this try made
        self.write(shown)                                               # the code still holds once the copy can be kept
        self.assertEqual([path.read_bytes() for path in self.copies()], [old])
        self.assertEqual(self.handoff.read_bytes(), new)

    def test_a_link_to_the_hand_off_is_no_kept_copy(self):
        old = self.marked()
        link = self.home / "_workspace" / "snapshots" / "91.01" / "20990101-000000-HANDOFF.md"
        self.link_or_skip(self.handoff, link)
        output = self.write(self.code_of(self.preview()))
        self.assertNotIn(self.MARKER.encode("utf-8"), self.handoff.read_bytes())           # the draft was written
        kept = ws.kept_copies(ws.Home(self.home), "91.01")
        self.assertEqual([path.read_bytes() for path in kept], [old])                      # and the old text is in a file of its own
        self.assertEqual(self.named_copy(output), kept[0])
        self.assertTrue(kept[0].is_file() and not kept[0].is_symlink())
        self.assertTrue(link.is_symlink())                                                 # the link was left as it is

    def test_a_link_to_the_draft_is_no_kept_copy(self):
        self.start()
        self.rewrite(self.tidied)
        mine = self.draft.read_bytes()
        link = self.home / "_workspace" / "snapshots" / "91.01" / "20990101-000000-HANDOFF.md"
        self.link_or_skip(self.draft, link)
        os.environ["AGENT_WORKSPACE_NOW"] = "2026-03-02"
        output = self.start()                                           # a link that shows the draft doesn't prove the draft untouched
        self.assertEqual(self.draft.read_bytes(), mine)
        self.assertIn("A rewritten draft is waiting", output)
        self.assertNotIn(link, ws.kept_copies(ws.Home(self.home), "91.01"))
        old = self.handoff.read_bytes()
        output = self.write(self.code_of(self.preview()))
        self.assertNotEqual(self.named_copy(output), link)
        self.assertEqual(self.named_copy(output).read_bytes(), old)
        self.assertEqual(self.handoff.read_bytes(), mine)

    def test_a_hard_link_to_the_hand_off_is_not_used_as_its_copy(self):
        old = self.marked()
        twin = self.home / "_workspace" / "snapshots" / "91.01" / "20990101-000000-HANDOFF.md"
        self.link_or_skip(self.handoff, twin, hard=True)
        output = self.write(self.code_of(self.preview()))
        fresh = [path for path in self.copies() if path != twin]
        self.assertEqual([path.read_bytes() for path in fresh], [old])                     # a new copy of its own was written
        self.assertFalse(os.path.samefile(str(fresh[0]), str(twin)))
        self.assertEqual(self.named_copy(output), fresh[0])
        self.assertEqual(fresh[0].read_bytes(), old)                                       # and it holds the old text after the write

    def test_tidy_refuses_a_folder_of_copies_that_is_a_link(self):
        outside = self.tmp / "Elsewhere"
        outside.mkdir()
        self.rewrite(lambda text: text.replace("- Nothing yet.", self.MARKER), self.handoff)
        self.draft.parent.mkdir(parents=True)
        with open(self.draft, "w", encoding="utf-8", newline="\n") as handle:      # this draft also moves a log line to the log file
            handle.write(self.tidied(self.handoff.read_text(encoding="utf-8")).replace(self.LOG + "\n", "").replace(
                "## How to continue\n\n", "## How to continue\n\n- Older log lines are in `HANDOFF-log.md`.\n"))
        shown = self.code_of(self.preview())
        records = self.home / "_workspace"

        def refused(name, reason):
            before = manifest(self.tmp)
            output = self.write(shown, expect=1)
            self.assertIn(reason, output)
            self.assertIn("nothing was changed", output)
            self.assertNotIn("fault", output)
            self.assertEqual(manifest(self.tmp), before)                # the hand-off, the draft, the log, and the folder outside
            self.assertFalse(self.log_file.exists())
            self.assertIn(reason, self.preview(expect=1))               # the dry run says so before anyone approves

        for name in ("snapshots/91.01", "snapshots"):
            link = records / name
            self.link_or_skip(outside, link)
            refused(name, "`_workspace/%s` is a link." % name)
            if name == "snapshots":                                     # a way out that doesn't show as a link is refused as well
                ws.os = no_link_shows()
                try:
                    refused(name, "`_workspace/snapshots/91.01` leads outside the workspace.")
                finally:
                    ws.os = os
            os.remove(str(link))
            if (records / "snapshots").is_dir():
                (records / "snapshots").rmdir()
        moved = self.tmp / "Records"
        records.rename(moved)
        self.link_or_skip(moved, records)
        refused("", "`_workspace` is a link.")
        os.remove(str(records))
        moved.rename(records)
        output = self.write(shown)                                      # with real folders, the same code writes
        self.assertIn(self.MARKER.encode("utf-8"), self.named_copy(output).read_bytes())
        self.assertEqual(list(outside.iterdir()), [])

    def test_snapshot_refuses_a_folder_of_copies_that_is_a_link(self):
        outside = self.tmp / "Elsewhere"
        outside.mkdir()
        self.link_or_skip(outside, self.home / "_workspace" / "snapshots")
        before = manifest(self.tmp)
        for extra in (["--dry-run"], []):
            code, output = run("snapshot", "91.01", *extra, "--home", self.home)
            self.assertEqual(code, 1, output)
            self.assertIn("`_workspace/snapshots` is a link.", output)
            self.assertNotIn("fault", output)
            self.assertEqual(manifest(self.tmp), before)                # no copy outside, and no draft

    def test_a_copy_that_does_not_survive_the_write_is_kept_again(self):
        self.start()
        self.rewrite(self.tidied)
        old, new = self.handoff.read_bytes(), self.draft.read_bytes()
        shown = self.code_of(self.preview())
        with self.copy_lost_in_the_write():
            output = self.write(shown)
        self.assertEqual(self.named_copy(output).name, "20260301-000000-2-HANDOFF.md")     # a second copy, made after the write
        self.assertEqual(self.named_copy(output).read_bytes(), old)
        self.assertEqual(self.handoff.read_bytes(), new)

    def write_with_no_copy_left(self, beside="works"):
        """Write a rewritten draft while the kept copy is spoiled in the write and no new copy can be kept. `beside` says
        what happens to a file for the old text beside the hand-off: it works, it is refused, or it comes up short.
        Returns (exit code, output, old text, new text). What holds for every such run is checked here."""
        self.start()
        self.rewrite(self.tidied)
        old, new = self.handoff.read_bytes(), self.draft.read_bytes()
        shown = self.code_of(self.preview())
        apart = {os.path.relpath(str(path), str(self.tmp))
                 for path in [self.handoff, self.draft, self.log_file] + self.copies()}
        before = manifest(self.tmp)
        real_open, real_mkstemp, real_fdopen = open, tempfile.mkstemp, os.fdopen

        def refused(*args, **kwargs):
            raise OSError(28, "No space left on device")

        with self.copy_lost_in_the_write() as lost:
            def full(path, mode="r", *args, **kwargs):                  # once the copy is lost, no new one can be kept
                if lost and "snapshots" in str(path) and "x" in mode:
                    raise OSError(28, "No space left on device")
                return real_open(path, mode, *args, **kwargs)

            ws.open = full
            if beside == "refused":
                tempfile.mkstemp = refused
            if beside == "short":
                os.fdopen = lambda fd, *args, **kwargs: Short(real_fdopen(fd, *args, **kwargs))
            try:
                code, output = run("tidy", "91.01", "--shown", shown, "--home", self.home)
            finally:
                del ws.open
                tempfile.mkstemp, os.fdopen = real_mkstemp, real_fdopen
        after = manifest(self.tmp)
        self.assertNotIn("fault", output)
        self.assertTrue(self.handoff.is_file() and not self.handoff.is_symlink())           # the hand-off is always there
        self.assertEqual(self.handoff.read_bytes(), new)                                    # and it is never moved back
        self.assertEqual({path: after.get(path) for path in before if path not in apart},   # whatever was there before is as it was
                         {path: digest for path, digest in before.items() if path not in apart})
        return code, output, old, new

    def beside_the_hand_off(self):
        return sorted(path for path in self.project().iterdir() if path.name.startswith("HANDOFF-old-"))

    def test_the_old_text_goes_beside_the_hand_off_when_no_copy_can_be_kept(self):
        code, output, old, new = self.write_with_no_copy_left()
        self.assertEqual(code, 0, output)
        made = self.beside_the_hand_off()
        self.assertEqual(len(made), 1, made)
        self.assertRegex(made[0].name, r"^HANDOFF-old-.+\.md$")
        self.assertTrue(made[0].is_file() and not made[0].is_symlink())
        self.assertEqual(made[0].read_bytes(), old)                                         # byte for byte
        self.assertIn("The old text is in `91_Projects/91.01_Website-relaunch/%s`" % made[0].name, output)
        self.assertIn("couldn't be kept in `_workspace/snapshots/91.01/` (No space left on device)", output)
        self.assertIn("Tell the owner at once", output)
        self.assertNotIn("The hand-off as it was", output)                                  # no kept copy is named: none holds it
        self.assertFalse(self.draft.exists())
        self.assertFalse((self.project() / "HANDOFF.md.part").exists())

    def test_a_file_named_like_a_part_of_the_hand_off_is_left_alone(self):
        part = self.project() / "HANDOFF.md.part"
        part.write_bytes(b"someone's own notes\n")
        code, output, old, new = self.write_with_no_copy_left()
        self.assertEqual(code, 0, output)
        self.assertEqual(part.read_bytes(), b"someone's own notes\n")
        self.assertEqual(self.beside_the_hand_off()[0].read_bytes(), old)

    def test_a_link_named_like_a_part_of_the_hand_off_is_never_followed(self):
        outside = self.tmp / "Elsewhere"
        outside.mkdir()
        for hard in (False, True):
            canary = outside / ("canary-%s.txt" % hard)
            canary.write_bytes(b"a document of the owner's\n")
            part = self.project() / "HANDOFF.md.part"
            self.link_or_skip(canary, part, hard=hard)
            code, output, old, new = self.write_with_no_copy_left()
            self.assertEqual(code, 0, output)
            self.assertEqual(canary.read_bytes(), b"a document of the owner's\n")
            self.assertEqual(part.is_symlink(), not hard)                                   # the link is still what it was
            self.assertTrue(os.path.samefile(str(part), str(canary)))
            self.assertTrue(any(path.read_bytes() == old for path in self.beside_the_hand_off()))
            os.remove(str(part))

    def no_file_holds_the_old_text(self, beside):
        code, output, old, new = self.write_with_no_copy_left(beside)
        self.assertEqual(code, 1, output)
        self.assertIn("`91_Projects/91.01_Website-relaunch/HANDOFF.md` holds the new text.", output)
        self.assertIn("No file holds the old text.", output)
        self.assertIn(old.decode("utf-8"), output)                                          # so it is printed, in full
        self.assertIn("save the text above to a file", output)
        self.assertEqual(self.beside_the_hand_off(), [])                                    # no half-written file is left
        self.assertFalse(self.draft.exists())

    def test_the_old_text_is_printed_when_no_file_can_hold_it(self):
        self.no_file_holds_the_old_text("refused")

    def test_the_old_text_is_printed_when_its_file_comes_up_short(self):
        self.no_file_holds_the_old_text("short")

    OWN = b"someone's own file\n"

    def old_temp_names(self):
        """The fixed names five writes used to go through, each beside the file it was for."""
        records = self.home / "_workspace"
        return {"settings": records / "settings.json.new", "status": self.home / "STATUS.md.new",
                "findings": records / "findings.json.new", "plan": records / "layout-plan.json.new",
                "draft": records / "drafts" / "91.01-HANDOFF.md.part", "log": self.project() / "HANDOFF-log.md.part"}

    def every_whole_write(self):
        """Run the five writes: the settings, a routine's two files, the kept plan, a draft, and the log file of a tidy-up."""
        (self.drive / "Old stuff").mkdir()
        changes = self.tmp / "changes.json"
        changes.write_text(json.dumps({"changes": [{"rename": "Old stuff", "to": "10_Old-stuff"}]}), encoding="utf-8")
        for argv, codes in ((["group", "add", "--name", "Clients", "--about", "One folder for each client."], (0,)),
                            (["routine", "run", "--kind", "daily", "--runner", "manual"], (0, 10)),
                            (["layout", "plan", "--changes", changes], (0,)), (["snapshot", "91.01"], (0,))):
            code, output = run(*argv, "--home", self.home)
            self.assertIn(code, codes, output)
        self.rewrite(lambda text: self.tidied(text).replace(self.LOG + "\n", "").replace(
            "## How to continue\n\n", "## How to continue\n\n- Older log lines are in `HANDOFF-log.md`.\n"))
        self.write(self.code_of(self.preview()))
        records = self.home / "_workspace"
        self.assertIn("Clients", (records / "settings.json").read_text(encoding="utf-8"))  # and each one did its work
        self.assertIn("agent-workspace-setup:status", (self.home / "STATUS.md").read_text(encoding="utf-8"))
        self.assertTrue((records / "findings.json").is_file() and (records / "layout-plan.json").is_file())
        self.assertIn(self.LOG, self.log_file.read_text(encoding="utf-8"))
        self.assertEqual([path for path in self.home.rglob("*") if path.name.endswith(".tmp")], [])

    def test_a_file_at_an_old_temp_name_is_left_alone(self):
        names = self.old_temp_names()
        for path in names.values():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.OWN)
        settings = self.home / "_workspace" / "settings.json"
        os.chmod(str(settings), 0o640)
        was = settings.stat().st_mode
        plain = self.tmp / "plain.txt"
        plain.write_text("made the plain way\n", encoding="utf-8")
        self.every_whole_write()
        harmed = [name for name, path in names.items()
                  if path.is_symlink() or not path.is_file() or path.read_bytes() != self.OWN]
        self.assertEqual(harmed, [])
        self.assertEqual(settings.stat().st_mode, was)                 # a file that was there keeps its mode
        for made in (self.home / "STATUS.md", self.home / "_workspace" / "layout-plan.json", self.log_file):
            self.assertEqual(made.stat().st_mode, plain.stat().st_mode, made.name)         # a new one gets the usual mode

    def test_a_link_at_an_old_temp_name_is_never_followed(self):
        outside = self.tmp / "Elsewhere"
        outside.mkdir()
        names = self.old_temp_names()
        canaries = {}
        for name in ("status", "log"):
            canaries[name] = outside / ("canary-%s.txt" % name)
            canaries[name].write_bytes(self.OWN)
            self.link_or_skip(canaries[name], names[name])
        self.every_whole_write()
        for name, canary in canaries.items():
            self.assertEqual(canary.read_bytes(), self.OWN, name)
            self.assertTrue(names[name].is_symlink() and os.path.samefile(str(names[name]), str(canary)), name)
        for final in (self.home / "STATUS.md", self.log_file):
            self.assertTrue(final.is_file() and not final.is_symlink(), final.name)

    def test_a_write_that_fails_leaves_the_file_as_it_was(self):
        settings = self.home / "_workspace" / "settings.json"
        real_fdopen = os.fdopen

        class Full(Short):
            def write(self, body):
                self.handle.write(body[:20])
                raise OSError(28, "No space left on device")

        for kind in (Full, Short):                                      # an error halfway, then a short write with no error
            before = manifest(self.home)
            os.fdopen = lambda fd, *args, **kwargs: kind(real_fdopen(fd, *args, **kwargs))
            try:
                with self.assertRaises(OSError):
                    ws.write_whole(settings, "a text that is longer than what gets through\n")
                with self.assertRaises(OSError):
                    ws.write_whole(self.home / "_workspace" / "new-file.json", b'{"a file": "that is not there yet"}\n')
            finally:
                os.fdopen = real_fdopen
            self.assertEqual(manifest(self.home), before)               # the file as it was, and no temp file beside it

    def test_a_change_made_just_before_the_write_is_refused(self):
        self.start()
        self.rewrite(self.tidied)
        real_lock = ws.lock
        for path, earlier, later in ((self.handoff, "**Main files:** none yet", "**Main files:** sitemap.pdf"),
                                     (self.draft, "Book the photographer.", "Book the photographer and the venue.")):
            shown = self.code_of(self.preview())

            @contextlib.contextmanager
            def late(home, path=path, earlier=earlier, later=later):
                with real_lock(home):
                    self.rewrite(lambda text: text.replace(earlier, later), path)   # another session writes after the code was checked
                    yield

            ws.lock = late
            try:
                output = self.write(shown, expect=1)
            finally:
                ws.lock = real_lock
            self.assertIn("changed after the before and after was shown", output)
            self.assertIn("Run tidy 91.01 --dry-run", output)
            self.assertIn(later, path.read_text(encoding="utf-8"))      # what the other session wrote is still there
            self.assertTrue(self.draft.is_file())
            self.assertEqual(len(self.copies()), 1)                     # only the copy that snapshot kept
        self.assertNotIn("Book the photographer", self.handoff.read_text(encoding="utf-8"))    # the draft was never written

    def test_a_draft_that_breaks_the_hand_off_is_refused(self):
        self.start()
        original = self.draft.read_text(encoding="utf-8")
        old = self.handoff.read_bytes()
        key = self.key_of(self.project())
        breaks = {
            "the five headings": lambda text: self.tidied(text).replace("## Don't forget\n", "## Reminders\n"),
            "The Key must stay as it is: `%s`." % key: lambda text: self.tidied(text).replace("**Key:** %s" % key, "**Key:** abc123"),
            "The header must keep: Status.": lambda text: self.tidied(text).replace(" · **Status:** Active", ""),
            "Its first line must stay `# Handoff: Website relaunch`.": lambda text: self.tidied(text).replace("# Handoff: Website relaunch", "# Website relaunch"),
        }
        for message, change in breaks.items():
            self.draft.write_text(change(original), encoding="utf-8")
            output = self.preview(expect=1)
            self.assertIn("The draft of 91.01 can't be written as it is:", output)
            self.assertIn(message, output)
            self.assertIn("Fix the draft, `_workspace/drafts/91.01-HANDOFF.md`.", output)
        self.assertEqual(self.handoff.read_bytes(), old)

    def test_a_dropped_log_line_is_refused_without_a_link_to_the_log_file(self):
        self.start()
        self.rewrite(lambda text: self.tidied(text).replace(self.LOG + "\n", ""))
        output = self.preview(expect=1)
        self.assertIn("1 Session log line isn't in the draft. Put it back as written.", output)
        self.assertIn("add a line to How to continue that links `HANDOFF-log.md`", output)
        self.assertIn("Missing: `%s`" % self.LOG, output)
        self.rewrite(lambda text: text.replace("## Session log\n\n", "## Session log\n\n%s\n" % self.LOG.replace("created", "made")))
        self.assertIn("1 Session log line isn't in the draft.", self.preview(expect=1))    # a reworded line counts as dropped

    def test_older_log_lines_move_to_the_log_file_newest_first(self):
        lines = ["- 2026-02-2%d · test: step %d." % (day, day) for day in (5, 4, 3, 2, 1)]
        self.rewrite(lambda text: text.replace(self.LOG, "\n".join(lines + [self.LOG.replace("03-01", "02-20")])), self.handoff)
        self.start()
        link = "- Older log lines are in `HANDOFF-log.md`.\n"
        keep_two = lambda text: self.tidied(text).replace("\n".join(lines[2:] + [self.LOG.replace("03-01", "02-20")]) + "\n", "") \
            .replace("## How to continue\n\n", "## How to continue\n\n" + link)
        self.rewrite(keep_two)
        output = self.preview()
        self.assertIn("## Session log: 2 lines kept, 1 added, 4 moved out", output)
        self.assertIn("Moved to `91_Projects/91.01_Website-relaunch/HANDOFF-log.md`, as written and in the same order, so no line is lost:", output)
        self.assertIn("## How to continue, after", output)
        self.assertFalse(self.log_file.exists())
        output = self.write(self.code_of(output))
        self.assertIn("4 older Session log lines are now in `91_Projects/91.01_Website-relaunch/HANDOFF-log.md`.", output)
        moved = [line for line in self.log_file.read_text(encoding="utf-8").splitlines() if line.startswith("- ")]
        self.assertEqual(moved, lines[2:] + [self.LOG.replace("03-01", "02-20")])
        self.assertTrue(self.log_file.read_text(encoding="utf-8").startswith("# Session log, older lines: Website relaunch\n\n"))
        tidy = self.handoff.read_text(encoding="utf-8")
        self.assertIn(lines[1], tidy)
        self.assertNotIn(lines[2], tidy)
        self.assertNotIn("HND015", self.rules())                        # the log file is no second copy of the hand-off
        # A later tidy-up moves a newer line: it goes on top, and a line that is already there isn't added twice.
        self.log_file.write_text(self.log_file.read_text(encoding="utf-8").replace("# Session log", "# The older log"), encoding="utf-8")
        os.environ["AGENT_WORKSPACE_NOW"] = "2026-03-05"
        self.start()
        self.rewrite(lambda text: text.replace(lines[1] + "\n", "").replace("Book the photographer.", "Book the venue."))
        with open(self.log_file, "a", encoding="utf-8", newline="\n") as handle:
            handle.write("")
        self.write(self.code_of(self.preview()))
        moved = [line for line in self.log_file.read_text(encoding="utf-8").splitlines() if line.startswith("- ")]
        self.assertEqual(moved, [lines[1]] + lines[2:] + [self.LOG.replace("03-01", "02-20")])
        self.assertTrue(self.log_file.read_text(encoding="utf-8").startswith("# The older log, older lines"))

    def test_a_line_already_in_the_log_file_is_not_added_twice(self):
        old_line = self.LOG
        self.log_file.write_text("# Session log, older lines: Website relaunch\n\n%s\n" % old_line, encoding="utf-8")
        self.start()
        self.rewrite(lambda text: self.tidied(text).replace(old_line + "\n", "")
                     .replace("## How to continue\n\n", "## How to continue\n\n- Older log lines are in `HANDOFF-log.md`.\n"))
        output = self.write(self.code_of(self.preview()))
        self.assertIn("1 older Session log line is now in `91_Projects/91.01_Website-relaunch/HANDOFF-log.md`, 1 of them already there.", output)
        self.assertEqual(self.log_file.read_text(encoding="utf-8").count(old_line), 1)

    def test_the_preview_names_a_line_that_lost_its_unconfirmed_mark(self):
        self.rewrite(lambda text: text.replace("- Nothing yet.", "- Unconfirmed: the domain expires in May."), self.handoff)
        self.start()
        self.rewrite(lambda text: self.tidied(text).replace("- Unconfirmed: the domain expires in May.", "- The domain expires in May."))
        output = self.preview()
        self.assertIn("Lines marked Unconfirmed: 1 before, 0 after.", output)
        self.assertIn("Was marked Unconfirmed, and the draft changes or drops it: - Unconfirmed: the domain expires in May.", output)

    def test_the_preview_says_when_the_hand_off_changed_after_the_draft(self):
        self.start()
        self.rewrite(self.tidied)
        self.assertNotIn("**Note:**", self.preview())
        self.rewrite(lambda text: text.replace("**Main files:** none yet", "**Main files:** sitemap.pdf"), self.handoff)
        later = self.draft.stat().st_mtime + 60
        os.utime(str(self.handoff), (later, later))
        output = self.preview()
        self.assertIn("**Note:** the hand-off was changed after this draft was last written.", output)
        self.assertIn("**Main files:** sitemap.pdf  →  none yet", output)

    def test_the_check_and_the_review_name_a_waiting_draft(self):
        self.start()
        self.rewrite(self.tidied)
        found = [finding for finding in self.check()[1]["findings"] if finding["rule"] == "HND017"]
        self.assertEqual(len(found), 1, found)
        self.assertIn("is waiting in `_workspace/drafts/91.01-HANDOFF.md`", found[0]["message"])
        self.assertIn("tidy 91.01 --dry-run", found[0]["fix"])
        code, output = run("review", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("Finish the tidy-up of", output)
        self.assertIn("`tidy 91.01 --dry-run`, show the before and after, and write after the OK.", output)
        self.write(self.code_of(self.preview()))
        self.assertNotIn("HND017", self.rules())

    def test_the_review_says_how_to_tidy_a_hand_off(self):
        self.rewrite(lambda text: text.replace("1. Ask Ana for the goal and the first task, then fill in this hand-off.", "1. None yet."), self.handoff)
        code, output = run("review", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("Tidy the hand-off of", output)
        self.assertIn("`snapshot 91.01`, which keeps a copy and makes a draft. Rewrite the draft", output)
        self.assertIn("Then `tidy 91.01 --dry-run`, and write after the OK.", output)

    def test_tidy_follows_a_hand_off_under_another_name(self):
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["handoff_file"] = "STATUS-NOTE.md"
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        for old in sorted(self.home.glob("9*/*/HANDOFF.md")):
            old.rename(old.with_name("STATUS-NOTE.md"))
        note = self.project() / "STATUS-NOTE.md"
        draft = self.home / "_workspace" / "drafts" / "91.01-STATUS-NOTE.md"
        code, output = run("snapshot", "91.01", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("_workspace/drafts/91.01-STATUS-NOTE.md", output)
        self.rewrite(lambda text: self.tidied(text).replace(self.LOG + "\n", "")
                     .replace("## How to continue\n\n", "## How to continue\n\n- Older log lines are in `STATUS-NOTE-log.md`.\n"), draft)
        code, output = run("tidy", "91.01", "--dry-run", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("STATUS-NOTE-log.md", output)
        self.write(self.code_of(output))
        self.assertIn("Book the photographer.", note.read_text(encoding="utf-8"))
        self.assertIn(self.LOG, (self.project() / "STATUS-NOTE-log.md").read_text(encoding="utf-8"))
        self.assertFalse(draft.exists())

    def test_a_private_folders_hand_off_is_never_printed(self):
        self.start()
        self.rewrite(self.tidied)
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["private"] = ["91_Projects/91.01_Website-relaunch"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        for command in (["tidy", "91.01", "--dry-run"], ["snapshot", "91.01"]):
            code, output = run(*command, "--home", self.home)
            self.assertEqual(code, 1, output)
            self.assertNotIn("sitemap", output)
            self.assertNotIn("Current state", output)

    def test_a_workspace_set_up_by_the_version_before_is_asked_for_no_upgrade(self):
        self.assertFalse(any(ws.version_tuple(step["version"]) > ws.version_tuple("0.6.0") for step in ws.UPGRADES))
        settings_path = self.home / "_workspace" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["skill_version"] = "0.6.1"
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        self.assertNotIn("VER001", self.rules())
        code, output = run("upgrade", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("Nothing was added between the two: no rule and no file.", output)
        self.start()                                                    # and the new commands work on it as it is
        self.rewrite(self.tidied)
        self.write(self.code_of(self.preview()))
        self.assertEqual(json.loads(settings_path.read_text(encoding="utf-8"))["skill_version"], "0.6.1")


class SnapshotToolTests(unittest.TestCase):
    """The tool that builds the public copy of this repo searches each file for private text. The tool stays out of that copy."""

    TOOL = REPO / "tools" / "make_public_snapshot.py"

    def setUp(self):
        if not self.TOOL.is_file():
            self.skipTest("the snapshot tool isn't part of the public repo")
        tool_spec = importlib.util.spec_from_file_location("make_public_snapshot", self.TOOL)
        self.tool = importlib.util.module_from_spec(tool_spec)
        tool_spec.loader.exec_module(self.tool)
        self.folder = Path(tempfile.mkdtemp(prefix="aws-test-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.folder), ignore_errors=True)

    def hits(self, line):
        """What the leak search finds in a one-line file, as (the kind of private text, the text itself)."""
        (self.folder / "README.md").write_text(line + "\n", encoding="utf-8")
        return [(label, found) for _, _, label, found in self.tool.find_leaks(self.folder, ["README.md"])]

    def test_a_decision_number_from_ten_upward_is_caught_at_any_length(self):
        # The numbers are put together here, so this file holds none that the search would catch in the public copy.
        for digits in ("001", "009", "1", "9", "0009"):
            self.assertEqual(self.hits("Recorded as D-" + digits + "."), [], digits)          # the skill's own examples
        for digits in ("010", "099", "100", "1000", "10", "0100", "12345"):
            self.assertEqual(self.hits("Recorded as D-" + digits + "."), [("a private project reference", "D-" + digits)], digits)
        self.assertEqual(self.hits("See (D-" + "123" + ", D-" + "456" + ")."), [("a private project reference", "D-" + "123")])


class PackageTests(unittest.TestCase):
    """The skill's own text: what a host loads and what a person reads."""

    def markdown(self):
        return [SKILL_DIR / "SKILL.md"] + sorted((SKILL_DIR / "references").glob("*.md"))

    def frontmatter(self):
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        block = text.split("---\n", 2)[1]
        fields, current = {}, None
        for line in block.splitlines():
            match = re.match(r"^([a-z-]+):\s*(.*)$", line)
            if match:
                current = match.group(1)
                fields[current] = "" if match.group(2) in (">-", ">", "|") else match.group(2)
            elif current:
                fields[current] = (fields[current] + " " + line.strip()).strip()
        return fields

    def test_frontmatter_fits_every_host(self):
        fields = self.frontmatter()
        self.assertEqual(fields["name"], SKILL_DIR.name)
        self.assertRegex(fields["name"], r"^[a-z0-9-]{1,64}$")
        self.assertLessEqual(len(fields["description"]), 1024)
        self.assertLessEqual(len(fields["compatibility"]), 500)
        allowed = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
        self.assertLessEqual(set(fields), allowed)
        first = fields["description"][:200]
        self.assertIn("picks up where the last one stopped", first)

    def test_the_license_is_mit_and_travels_with_the_skill(self):
        repo_copy = (REPO / "LICENSE").read_text(encoding="utf-8")
        self.assertTrue(repo_copy.startswith("MIT License\n"))
        self.assertEqual((SKILL_DIR / "LICENSE.txt").read_text(encoding="utf-8"), repo_copy)
        self.assertTrue(self.frontmatter()["license"].startswith("MIT"))

    def test_the_script_stays_offline(self):
        """The public README promises this: no network code, and no other program is started."""
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        banned = {"socket", "ssl", "http", "http.client", "urllib.request", "ftplib", "smtplib", "telnetlib",
                  "xmlrpc", "xmlrpc.client", "requests", "subprocess", "multiprocessing", "webbrowser"}
        self.assertEqual(sorted(imported & banned), [])
        self.assertNotIn("os.system(", SCRIPT.read_text(encoding="utf-8"))

    def test_skill_md_stays_short(self):
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertLess(len(text.encode("utf-8")), 21400)
        self.assertLess(len(text.splitlines()), 196)

    def test_the_docs_name_the_current_version(self):
        modes = (SKILL_DIR / "references" / "modes.md").read_text(encoding="utf-8")
        self.assertIn('"skill_version": "%s"' % ws.__version__, modes)
        path = REPO / "public" / "CHANGELOG.md"  # in the public repo the same file sits at the top
        changelog = (path if path.is_file() else REPO / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## %s" % ws.__version__, changelog)

    def test_no_file_still_says_a_work_folder_has_three_files(self):
        for path in self.markdown():
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?i)three small files", str(path))
            self.assertNotIn("`AGENTS.md`, `CLAUDE.md` and `HANDOFF.md`", text, str(path))
            self.assertNotIn("`HANDOFF.md`, `AGENTS.md` and a one-line `CLAUDE.md`", text, str(path))

    def test_every_local_link_resolves(self):
        for path in self.markdown():
            text = ws.strip_code(path.read_text(encoding="utf-8"))
            for target in re.findall(r"\[[^\]]*\]\(([^)\s]+)\)", text):
                if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("#"):
                    continue
                self.assertTrue((path.parent / target.split("#")[0]).exists(), "%s links to %s" % (path.name, target))

    def test_every_check_rule_is_explained(self):
        modes = (SKILL_DIR / "references" / "modes.md").read_text(encoding="utf-8")
        for rule in ws.RULES:
            self.assertIn("| %s |" % rule, modes)

    def test_every_command_is_in_skill_md(self):
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        parser = ws.build_parser()
        commands = next(a for a in parser._actions if a.dest == "command").choices
        missing = [name for name in commands if ("`%s" % name) not in text]
        self.assertEqual(missing, [])

    def test_the_skill_folder_stays_small(self):
        files = [p for p in SKILL_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store"]
        self.assertLessEqual(len(files), 20, [str(p.relative_to(SKILL_DIR)) for p in files])

    def test_no_em_dashes_in_the_skill_text(self):
        for path in self.markdown():
            self.assertNotIn("\u2014", path.read_text(encoding="utf-8"), str(path))

    def test_every_template_is_used_by_the_script(self):
        script = SCRIPT.read_text(encoding="utf-8")
        for path in (SKILL_DIR / "assets" / "templates").glob("*.md"):
            self.assertIn('"%s"' % path.name, script, path.name)


if __name__ == "__main__":
    unittest.main()
