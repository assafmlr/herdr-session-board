"""Server logic, with GitHub, Jira and the transcripts replaced by fakes. Nothing here leaves the machine."""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.dont_write_bytecode = True
os.environ["SESSION_MANAGER_CONFIG"] = "/nonexistent/config.json"  # defaults only, never the user's settings
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "herdr-orchestrator", "ui"))
import server  # noqa: E402

SID = "00000000-0000-0000-0000-00000000000%d"


class Clashes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        for repo in ("a", "b"):
            os.makedirs(os.path.join(self.dir, repo, ".git"))
        os.makedirs(os.path.join(self.dir, "projects", "p"))
        self.now = time.time()
        server._edits.clear()
        patch = mock.patch.object(server, "TRANSCRIPTS", os.path.join(self.dir, "projects"))
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, n, tool, inp, ago=60, tail="\n"):
        at = datetime.fromtimestamp(self.now - ago, timezone.utc).isoformat().replace("+00:00", "Z")
        entry = {"type": "assistant", "timestamp": at, "cwd": self.dir,
                 "message": {"content": [{"type": "tool_use", "name": tool, "input": inp}]}}
        with open(os.path.join(self.dir, "projects", "p", SID % n + ".jsonl"), "a") as f:
            f.write(json.dumps(entry) + tail)

    def clashes(self):
        rows = [{"session_id": SID % n, "name": f"s{n}"} for n in (1, 2)]
        server.mark_clashes(rows, self.now)
        return [[(c["folder"], c["with"]) for c in r["clash"]] for r in rows]

    def test_same_checkout(self):
        self.write(1, "Edit", {"file_path": f"{self.dir}/a/x.py"})
        self.write(2, "Bash", {"command": f"cd {self.dir}/a && sed -i '' s/x/y/ x.py"})
        self.assertEqual(self.clashes(), [[("a", ["s2"])], [("a", ["s1"])]])

    def test_python_open_for_writing(self):
        self.write(1, "Write", {"file_path": f"{self.dir}/a/x.py"})
        self.write(2, "Bash", {"command": f"cd {self.dir}/a; python3 -c 'open(p,\"w\").write(t)'"})
        self.assertEqual(self.clashes()[0], [("a", ["s2"])])

    def test_no_clash(self):
        self.write(1, "Edit", {"file_path": f"{self.dir}/a/x.py"})
        self.write(2, "Edit", {"file_path": f"{self.dir}/b/x.py"})             # another checkout
        self.write(2, "Read", {"file_path": f"{self.dir}/a/x.py"})             # only reads
        self.write(2, "Bash", {"command": f"cd {self.dir}/a && grep x x.py"})  # only reads
        self.write(2, "Edit", {"file_path": f"{self.dir}/a/x.py"}, ago=3 * 3600)  # long ago
        self.assertEqual(self.clashes(), [[], []])

    def test_reads_what_is_added_later(self):
        self.write(1, "Edit", {"file_path": f"{self.dir}/a/x.py"})
        self.write(2, "Edit", {"file_path": f"{self.dir}/a/x.py"}, tail="")  # half-written line
        self.assertEqual(self.clashes(), [[], []])
        with open(os.path.join(self.dir, "projects", "p", SID % 2 + ".jsonl"), "a") as f:
            f.write("\n")
        self.assertEqual(self.clashes(), [[("a", ["s2"])], [("a", ["s1"])]])


class Reviews(unittest.TestCase):
    def test_order_and_who_was_asked(self):
        def pr(n, author, *asked):
            return {"number": n, "author": {"login": author}, "reviewRequests": {"nodes": [{"requestedReviewer": a} for a in asked]}}
        team = {"name": "team-x"}
        out, total = server.review_requests({"viewer": {"login": "me"}, "reviews": {"issueCount": 40, "nodes": [
            pr(1, "renovate", team), pr(2, "ann", team), pr(3, "bob", {"login": "me"}, team), pr(4, "cat", {"login": "dan"})]}})
        self.assertEqual([(p["number"], p["me"]) for p in out], [(3, True), (2, False), (4, False), (1, False)])
        self.assertEqual((out[1]["teams"], total), (["team-x"], 40))
        self.assertEqual(server.review_requests({}), ([], 0))


class Assign(unittest.TestCase):
    def setUp(self):
        server._jira_boards.clear()
        server._jira_boards["1"] = (time.time(), {"unassigned": [{"key": "AB-1"}]})
        self.calls, self.assignee = [], None

        def call(method, path, body=None):
            self.calls.append((method, path, body))
            if path == "/myself":
                return 200, {"accountId": "acc"}, ""
            return (204, None, "") if method == "PUT" else (200, {"fields": {"assignee": self.assignee}}, "")
        for name, fake in (("jira_call", call), ("jira_mine", lambda force=False: None), ("JIRA_ACCOUNT", "")):
            p = mock.patch.object(server, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def test_assigns_to_me(self):
        self.assertTrue(server.act_jira_assign({"key": "AB-1"})["ok"])
        self.assertEqual(self.writes(), [("PUT", "/issue/AB-1/assignee", {"accountId": "acc"})])

    def test_never_takes_it_from_someone(self):
        self.assignee = {"displayName": "Ann"}
        with self.assertRaises(server.ApiError) as e:
            server.act_jira_assign({"key": "AB-1"})
        self.assertIn("Ann", e.exception.message)
        self.assertEqual(self.writes(), [])

    def test_only_listed_tickets(self):
        for key in ("AB-2", "nope", None, "AB-1/../x"):
            with self.assertRaises(server.ApiError):
                server.act_jira_assign({"key": key})
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
