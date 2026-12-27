"""Tests for scripts/dev/flow. A broken merge script stops everyone at once."""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

import pytest

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "dev" / "flow"
HEAD = "a" * 40
OLD = "b" * 40


def load() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("dev_flow", str(SCRIPT))
    spec = importlib.util.spec_from_loader("dev_flow", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    # Don't leave a compiled file next to the script.
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


flow = load()


@pytest.fixture(autouse=True)
def made_up_commits(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests use commits that don't exist, so git can't compare them."""
    if "repo" not in request.fixturenames:
        monkeypatch.setattr(flow, "covers", lambda seen, head: seen == head)


def review(verdict: str, commit: str = HEAD, at: str = "1", who: str = "OWNER") -> dict[str, Any]:
    return {
        "commit_id": commit,
        "submitted_at": at,
        "author_association": who,
        "body": f"## Independent review\n{verdict}\nScope: full",
    }


def ci(status: str = "completed", conclusion: str | None = "success") -> list[dict[str, Any]]:
    return [
        {"name": name, "status": status, "conclusion": conclusion} for name in flow.REQUIRED_CHECKS
    ]


def commit(email: str) -> dict[str, Any]:
    return {"commit": {"author": {"email": email}, "committer": {"email": "noreply@github.com"}}}


def problems(**change: Any) -> list[str]:
    """What stops a pull request that is ready except for `change`."""
    pull = {
        "state": "open",
        "title": "fix: a thing",
        "draft": False,
        "body": "Closes #3",
        "base": {"ref": "main"},
        "head": {"sha": HEAD},
        "author_association": "OWNER",
        "mergeable": True,
    }
    pull.update(change.pop("pull", {}))
    facts: dict[str, Any] = {
        "reviews": [review(flow.CLEAN)],
        "checks": ci(),
        "commits": [commit("noreply@anthropic.com")],
        "trial_email": "1+owner@users.noreply.github.com",
        "behind": 0,
        "files": ["README.md"],
        "approved": None,
        "broken": None,
    }
    facts.update(change)
    result: list[str] = flow.merge_problems(pull, **facts)
    return result


def test_ready_pull_request_has_no_problems() -> None:
    assert problems() == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"pull": {"state": "closed"}}, "not open"),
        ({"pull": {"draft": True}}, "draft"),
        ({"pull": {"body": "No issue here"}}, "names no issue"),
        ({"pull": {"body": None}}, "names no issue"),
        ({"pull": {"base": {"ref": "other"}}}, "targets other"),
        ({"pull": {"title": "Fix a thing"}}, "must look like"),
        ({"broken": 9}, "see issue #9"),
        ({"broken": 9, "pull": {"body": "Closes #3, related to #99"}}, "see issue #9"),
        ({"behind": 2}, "2 commit(s) behind"),
        ({"reviews": []}, "No independent review"),
        ({"reviews": [review(flow.CLEAN, commit=OLD)]}, "No independent review"),
        ({"reviews": [review(flow.CLEAN, who="NONE")]}, "No independent review"),
        ({"reviews": [review(flow.CLEAN), review(flow.BLOCKING, at="2")]}, "blocking findings"),
        ({"checks": []}, "CI has not run"),
        ({"checks": ci()[:1]}, "CI has not run check (3.13)"),
        ({"checks": ci(conclusion="skipped")}, "CI has not run"),
        (
            {"checks": [{"name": "other", "status": "completed", "conclusion": "success"}]},
            "CI has not run",
        ),
        ({"checks": ci()[:-1] + ci("in_progress", None)[-1:]}, "still running"),
        ({"checks": ci()[:-1] + ci(conclusion="failure")[-1:]}, "ended as failure"),
        ({"trial_email": "person@example.com"}, "on the merge commit"),
        ({"trial_email": None}, "still working out"),
        ({"pull": {"mergeable": None}}, "still working out"),
        ({"pull": {"mergeable": False}}, "conflicts with main"),
        ({"approved": OLD}, "is a different change"),
        ({"approved": HEAD[:9]}, "the full id"),
        ({"approved": "HEAD"}, "the full id"),
        ({"pull": {"mergeable": False}, "trial_email": None}, "conflicts with main"),
        ({"commits": [commit("person@example.com")]}, "not no-reply"),
        ({"pull": {"author_association": "CONTRIBUTOR"}}, "outside the project"),
        ({"files": [".github/workflows/check.yml"]}, "Ask the owner"),
        ({"files": ["scripts/dev/flow"]}, "Ask the owner"),
    ],
)
def test_each_rule_refuses(change: dict[str, Any], expected: str) -> None:
    found = problems(**change)
    assert len(found) == 1
    assert expected in found[0]


def test_clean_verdict_does_not_replace_a_blocking_one_on_the_same_commit() -> None:
    both = [review(flow.CLEAN, at="2"), review(flow.BLOCKING, at="1")]
    assert "blocking findings" in problems(reviews=both)[0]


def test_owner_can_approve_workflow_changes() -> None:
    assert problems(files=["scripts/dev/flow"], approved=HEAD) == []


def test_moving_a_guarded_file_away_still_needs_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {
        "pulls/5": {
            "state": "open",
            "title": "fix: a thing",
            "draft": False,
            "body": "Closes #3",
            "base": {"ref": "main"},
            "head": {"sha": HEAD},
            "author_association": "OWNER",
            "mergeable": True,
            "merge_commit_sha": "c1",
        },
        "commits/c1": commit("noreply@github.com"),
        f"compare/main...{HEAD}": {"behind_by": 0},
    }
    lists = {
        "pulls/5/files": [{"filename": "old.yml", "previous_filename": ".github/workflows/c.yml"}],
        "pulls/5/reviews": [review(flow.CLEAN)],
        f"commits/{HEAD}/check-runs": ci(),
        "issues?state=open&labels=p1": [],
        "pulls/5/commits": [commit("noreply@anthropic.com")],
    }
    monkeypatch.setattr(flow, "api", lambda path: answers[path])
    monkeypatch.setattr(flow, "api_all", lambda path, key=None: lists[path])
    monkeypatch.setattr(flow, "fetch", lambda head: None)
    with pytest.raises(flow.Refused, match="Ask the owner"):
        flow.cmd_merge(flow.parser().parse_args(["merge", "5"]))


@pytest.mark.parametrize(
    "email",
    ["noreply@anthropic.com", "noreply@github.com", "123+someone@users.noreply.github.com"],
)
def test_noreply_addresses_pass(email: str) -> None:
    flow.check_emails(f"{email}\n{email}\n")


@pytest.mark.parametrize("email", ["person@example.com", "noreply@anthropic.com.example.com"])
def test_personal_addresses_are_refused_without_repeating_them(email: str) -> None:
    with pytest.raises(flow.Refused) as refusal:
        flow.check_emails(f"noreply@anthropic.com\n{email}\n")
    assert email not in str(refusal.value)


def test_verdict_on_an_old_commit_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body = tmp_path / "review.md"
    body.write_text("Reviewer: someone\nScope: full\nChecked: code\nNot checked: hardware\n")
    monkeypatch.setattr(flow, "api", lambda path: {"head": {"sha": HEAD}, "base": {"sha": OLD}})
    args = flow.parser().parse_args(
        ["review", "5", "--commit", OLD, "--verdict", "clean", "--body-file", str(body)]
    )
    with pytest.raises(flow.Refused, match="is now at aaaaaaaaa"):
        flow.cmd_review(args)


def test_outside_contributors_keep_their_own_email() -> None:
    pull = {"author_association": "NONE"}
    assert problems(pull=pull, commits=[commit("person@example.com")], approved=HEAD) == []


class Job(NamedTuple):
    names: list[str]  # as the pull request page shows them
    pull_only: bool


def ci_jobs(workflow: str) -> dict[str, Job]:
    """The jobs by id, without the report. Reads only the kinds of YAML that check.yml uses."""
    text = re.sub(r"(^| +)#.*$", "", workflow, flags=re.MULTILINE).split("\njobs:\n")[1]
    odd = [line for line in re.findall(r"^  \S.*", text, re.MULTILINE) if line[-1] != ":"]
    odd += re.findall(r"^  [^\w\s].*", text, re.MULTILINE)
    assert not odd, f"can't tell whether this is a job: {odd}. Teach this test"
    jobs = {}
    for job in re.split(r"^  (?=[\w-]+:\s*$)", text, flags=re.MULTILINE)[1:]:
        job_id = job.split(":")[0]
        if job_id == "report":
            continue
        found = re.search(r"^    name: (.*?)\s*$", job, re.MULTILINE)
        name = found.group(1) if found else job_id
        choice = re.fullmatch(r"\$\{\{ matrix\.(\w+) \}\}", name)
        values = re.search(r"matrix:\s*\n\s+\w+: \[(.*)\]", job)
        if choice:
            names = re.findall(rf"- {choice.group(1)}: (.*?)\s*$", job, re.MULTILINE)
        elif "matrix:" not in job:
            names = [name]
        else:
            # GitHub adds the values to the name.
            listed = re.findall(r"[^\s,\"]+", values.group(1)) if values else []
            names = [f"{name} ({value})" for value in listed]
        assert names, f"can't tell the names of the job {job_id}: teach this test"
        only = r"^    if: \$\{\{ github\.event_name == 'pull_request' \}\}\s*$"
        jobs[job_id] = Job(names, bool(re.search(only, job, re.MULTILINE)))
    return jobs


def test_required_checks_are_the_jobs_ci_runs() -> None:
    jobs = ci_jobs((ROOT / ".github/workflows/check.yml").read_text())
    # What a skipped job would have tried on main has to be tried before the merge.
    always = [name for job in jobs.values() if not job.pull_only for name in job.names]
    assert sorted(always) == sorted(flow.MAIN_CHECKS)
    assert sorted(n for job in jobs.values() for n in job.names) == sorted(flow.REQUIRED_CHECKS)


def test_the_report_on_main_covers_every_job_there() -> None:
    workflow = (ROOT / ".github/workflows/check.yml").read_text()
    jobs = [job for job, about in ci_jobs(workflow).items() if not about.pull_only]
    assert f"needs: [{', '.join(jobs)}]" in workflow


@pytest.mark.parametrize(
    ("job", "names"),
    [
        ("  new:\n    runs-on: x\n", ["new"]),
        ("  new:  # why\n    name: Shown  # why\n", ["Shown"]),
        ('  new:\n    strategy:\n      matrix:\n        os: [a, "b"]\n', ["new (a)", "new (b)"]),
        (
            "  new:\n    name: ${{ matrix.os }}\n    strategy:\n      matrix:\n        include:\n"
            "          - os: a b\n            python: 3\n          - os: c\n",
            ["a b", "c"],
        ),
    ],
)
def test_a_new_job_is_noticed(job: str, names: list[str]) -> None:
    workflow = f"on:\njobs:\n{job}\n  report:\n    needs: [new]\n"
    assert ci_jobs(workflow)["new"].names == names


@pytest.mark.parametrize(
    "job",
    [
        "  new:\n    strategy:\n      matrix: ${{ something }}\n",
        "  new: &name\n    runs-on: x\n",
        '  "new":\n    runs-on: x\n',
        "  new: {runs-on: x}\n",
    ],
)
def test_a_job_that_the_tests_cannot_read_is_no_pass(job: str) -> None:
    with pytest.raises(AssertionError, match="new"):
        ci_jobs(f"on:\njobs:\n  old:\n    runs-on: x\n{job}")


def test_a_step_for_pull_requests_only_does_not_make_the_job_so() -> None:
    condition = "if: ${{ github.event_name == 'pull_request' }}\n"
    job = f"  new:\n    steps:\n      - run: x\n        {condition}"
    assert not ci_jobs(f"on:\njobs:\n{job}")["new"].pull_only
    assert ci_jobs(f"on:\njobs:\n  new:\n    {condition}")["new"].pull_only


@pytest.mark.parametrize(
    ("template", "parts"),
    [
        (".github/pull_request_template.md", flow.PR_HEADINGS),
        (".github/ISSUE_TEMPLATE/spec.md", flow.ISSUE_PARTS),
    ],
)
def test_shipped_templates_must_be_filled_in(
    template: str, parts: tuple[str, ...], tmp_path: Path
) -> None:
    text = (ROOT / template).read_text()
    body = tmp_path / "body.md"
    # Leave out one part at a time: that one is refused.
    for empty in parts:
        filled = text
        for part in parts:
            if part != empty:
                filled = filled.replace(part, f"{part}\nWritten.")
        body.write_text(filled)
        with pytest.raises(flow.Refused, match=re.escape(f"nothing under '{empty}'")):
            flow.read_body(str(body), parts)
    for part in parts:
        text = text.replace(part, f"{part}\nWritten.")
    body.write_text(text)
    assert "Written." in flow.read_body(str(body), parts)


def test_bold_text_and_labels_inside_a_section_are_content(tmp_path: Path) -> None:
    body = tmp_path / "pr.md"
    body.write_text("## Checks\n**CI:** green\n\n## Known issues\n**None.**\n")
    flow.read_body(str(body), ("## Checks", "## Known issues"))


def test_bold_text_inside_an_issue_part_is_content(tmp_path: Path) -> None:
    body = tmp_path / "issue.md"
    body.write_text("**Goal:**\n**Quiet nights.**\n\n**Acceptance checks**\n**Logs:** kept\n")
    flow.read_body(str(body), flow.ISSUE_PARTS)


def test_issue_labels_match_the_template() -> None:
    template = (ROOT / ".github/ISSUE_TEMPLATE/spec.md").read_text()
    assert tuple(re.findall(r"^\*\*[^*]+\*\*", template, re.MULTILINE)) == flow.ISSUE_LABELS


def test_unfilled_verdict_form_is_refused(tmp_path: Path) -> None:
    doc = (ROOT / "docs/agent-pull-requests.md").read_text()
    form = re.search(r"^Reviewer:.*?(?=^```)", doc, re.DOTALL | re.MULTILINE)
    assert form is not None
    body = tmp_path / "review.md"
    body.write_text(form.group(0))
    with pytest.raises(flow.Refused, match="nothing under 'Reviewer:'"):
        flow.read_body(str(body), flow.REVIEW_PARTS)
    body.write_text(re.sub(r":$", ": yes", form.group(0), flags=re.MULTILINE))
    flow.read_body(str(body), flow.REVIEW_PARTS)


def test_missing_section_is_refused(tmp_path: Path) -> None:
    body = tmp_path / "pr.md"
    body.write_text("## Checks\nAll pass.\n")
    with pytest.raises(flow.Refused, match="lacks '## What changed'"):
        flow.read_body(str(body), flow.PR_HEADINGS)


def test_issue_needs_type_and_priority() -> None:
    with pytest.raises(SystemExit):
        flow.parser().parse_args(["issue", "--title", "T", "--body-file", "f"])


def test_repair_of_main_may_merge_while_main_is_broken() -> None:
    assert problems(broken=9, pull={"body": "Related to #9"}) == []
    # Closing it at the merge would come before the checks have passed.
    assert "not 'Closes'" in problems(broken=9, pull={"body": "Closes #9"})[0]


class Repository:
    """A real repository with its own origin, and a topic branch that edits one of two twins."""

    TWINS = "def one():\n    a = 1\n    b = 2\n    c = 3\n    return a\n\n\n"
    TWINS += "def two():\n    a = 1\n    b = 2\n    c = 3\n    return a\n"

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.origin, self.work = folder / "origin", folder / "work"
        flow.run("git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        # As on GitHub, a commit can be fetched by its id after its branch has moved on.
        flow.run("git", "-C", str(self.origin), "config", "uploadpack.allowAnySHA1InWant", "true")
        flow.run("git", "clone", "-q", str(self.origin), str(self.work))
        monkeypatch.chdir(self.work)
        for key, value in {"name": "t", "email": "noreply@github.com"}.items():
            flow.git("config", f"user.{key}", value)
        flow.git("config", "core.autocrlf", "false")  # Git for Windows would hide new line ends
        flow.git("switch", "-q", "-C", "main")
        self.main = self.commit({"code.py": self.TWINS.encode(), "other.txt": b"1\n"})
        flow.git("push", "-q", "origin", "main")
        flow.git("switch", "-q", "-c", "topic")
        self.edited = self.TWINS.replace("b = 2", "b = 4", 1)
        self.seen = self.commit({"code.py": self.edited.encode()})

    def commit(self, files: dict[str, bytes]) -> str:
        for name, content in files.items():
            Path(name).write_bytes(content)
        flow.git("add", ".")
        flow.git("commit", "-q", "-m", "x")
        return str(flow.git("rev-parse", "HEAD"))

    def move_main(self, files: dict[str, bytes]) -> None:
        flow.git("switch", "-q", "main")
        self.commit(files)
        flow.git("push", "-q", "origin", "main")
        flow.git("switch", "-q", "topic")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repository:
    return Repository(tmp_path, monkeypatch)


def test_newer_main_keeps_the_review(repo: Repository) -> None:
    # Also right above the edit, where the text around it differs afterwards.
    nearby = "# new\n" + repo.TWINS.replace("def one", "def uno", 1)
    repo.move_main({"other.txt": b"2\n", "code.py": nearby.encode()})
    flow.git("merge", "-q", "--no-edit", "main")
    head = flow.git("rev-parse", "HEAD")
    assert head != repo.seen
    assert flow.covers(repo.seen, head)
    old = review(flow.CLEAN, commit=repo.seen)
    assert flow.verdict_on([old], head) == flow.CLEAN
    newer = review(flow.BLOCKING, commit=head, at="2")
    assert flow.verdict_on([old, newer], head) == flow.BLOCKING


@pytest.mark.parametrize("first", [flow.CLEAN, flow.BLOCKING])
def test_a_clean_verdict_never_hides_a_blocking_one(first: str) -> None:
    second = flow.BLOCKING if first == flow.CLEAN else flow.CLEAN
    both = [review(first, commit=HEAD, at="1"), review(second, commit=HEAD, at="2")]
    assert flow.verdict_on(both, HEAD) == flow.BLOCKING


def test_a_blocking_verdict_ends_with_the_fix(repo: Repository) -> None:
    head = repo.commit({"other.txt": b"2\n"})
    both = [review(flow.BLOCKING, commit=repo.seen, at="1"), review(flow.CLEAN, commit=head)]
    assert flow.verdict_on(both, head) == flow.CLEAN


def test_shallow_copy_says_how_to_get_the_history(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = repo.commit({"other.txt": b"2\n"})
    flow.git("push", "-q", "origin", "topic")
    repo.move_main({"new.txt": b"1\n"})
    copy = tmp_path / "copy"
    flow.run("git", "clone", "-q", "--depth", "1", f"file://{repo.origin}", str(copy))
    monkeypatch.chdir(copy)
    flow.git("fetch", "-q", "--depth", "1", "origin", "topic")
    with pytest.raises(flow.Refused, match="--unshallow"):
        flow.covers(repo.seen, head)


def commit_as(monkeypatch: pytest.MonkeyPatch, who: str, name: str, email: str) -> None:
    monkeypatch.setenv(f"GIT_{who}_NAME", name)
    monkeypatch.setenv(f"GIT_{who}_EMAIL", email)


@pytest.mark.parametrize("who", ["AUTHOR", "COMMITTER"])
@pytest.mark.parametrize(
    ("name", "email"), [("Claude", "1+x@users.noreply.github.com"), ("x", "noreply@anthropic.com")]
)
def test_pull_request_refuses_commits_by_an_ai(
    who: str,
    name: str,
    email: str,
    repo: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit_as(monkeypatch, who, name, email)
    repo.commit({"other.txt": b"2\n"})
    text = tmp_path / "body.md"
    text.write_text("".join(f"{part}\nCloses #7\n" for part in flow.PR_HEADINGS))
    monkeypatch.setattr(flow, "api", lambda path, *rest: {"state": "open"})
    args = argparse.Namespace(issue=7, title="fix: x", body_file=str(text))
    with pytest.raises(flow.Refused, match="credits an AI"):
        flow.cmd_pr(args)
    assert flow.git("ls-remote", "--heads", "origin", "topic") == ""


@pytest.mark.parametrize(
    "line",
    [
        "Co-Authored-By: Claude Opus <noreply@example.com>",
        "Claude-Session: https://example.com",
        "Co-authored-by: Cursor Agent <a@example.com>",
        "Generated with [Claude Code](https://claude.com/claude-code)",
        "Generated-by: Claude Code",
        "Made-with: Cursor",
        "Co-authored-by: Amp <a@example.com>",
        "Co-authored-by: Devin AI <a@example.com>",
        "Assisted-by: Claude Opus",
        "Written by Claude",
        "See https://claude.ai/code/session_1",
    ],
)
def test_lines_about_an_ai_or_a_session_are_refused_in_commits(line: str) -> None:
    with pytest.raises(flow.Refused, match="credits an AI"):
        flow.check_credits(f"Author: x <1+x@users.noreply.github.com>\nFix a thing\n\n{line}\n")


@pytest.mark.parametrize(
    "line",
    [
        "Update CLAUDE.md",
        "List files generated by the setup script in CLAUDE.md",
        "Co-authored-by: Claude Dupont <2+claude@users.noreply.github.com>",
        "Rows written with cursor.execute are committed",
        "Close the connection created by cursor()",
        "Limit the noise made by amplifiers",
    ],
)
def test_ordinary_commits_pass(line: str) -> None:
    flow.check_credits(f"Author: x <1+x@users.noreply.github.com>\nFix a thing\n\n{line}\n")


PRIVATE_LINES = [
    "https://claude.ai/code/session_1",
    "[project thread](https://claude.ai/code/project/chan_1?thread=cmsg_1)",
    "https://claude.ai/project/1",
    "https://claude.ai/chat/1",
    "https://claude.ai/public/artifacts/1",
    "https://claude.ai/code?session=1",
    "https://chatgpt.com/share/1",
]


@pytest.mark.parametrize("line", PRIVATE_LINES)
def test_private_links_are_refused_in_texts(line: str, tmp_path: Path) -> None:
    text = tmp_path / "body.md"
    text.write_text(f"Goal: x{flow.FOOTER}")
    flow.read_body(str(text), ())  # The plain footer holds no private link.
    text.write_text(f"Goal: x\n{line}\n")
    with pytest.raises(flow.Refused, match="private"):
        flow.read_body(str(text), ())
    assert "private" in problems(pull={"body": f"Closes #3\n{line}"})[0]


def test_commit_on_main_gets_only_the_title(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Any] = []

    def api(path: str, method: str = "GET", payload: Any = None) -> Any:
        if method == "PUT":
            sent.append(payload)
            return {"sha": HEAD}
        if path.startswith("commits/"):
            return commit("noreply@github.com")
        if path.startswith("compare/"):
            return {"behind_by": 0}
        return {"head": {"sha": HEAD}, "merge_commit_sha": "c1", "title": "fix: a thing"}

    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "api_all", lambda path, key=None: [])
    monkeypatch.setattr(flow, "fetch", lambda head: None)
    monkeypatch.setattr(flow, "merge_problems", lambda *args: [])
    monkeypatch.setattr(flow, "owner_reasons", lambda *args: [])
    monkeypatch.setattr(flow, "wait_for_main", lambda sha: "done")
    flow.cmd_merge(flow.parser().parse_args(["merge", "5"]))
    assert sent[0]["commit_title"] == "fix: a thing (#5)"
    assert sent[0]["commit_message"] == ""


def test_pull_request_looks_at_the_committer_too(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "someone@example.com")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "noreply@github.com")
    repo.commit({"other.txt": b"2\n"})
    text = tmp_path / "body.md"
    text.write_text("".join(f"{part}\nCloses #7\n" for part in flow.PR_HEADINGS))
    monkeypatch.setattr(flow, "api", lambda path, *rest: {"state": "open"})
    args = argparse.Namespace(issue=7, title="fix: x", body_file=str(text))
    with pytest.raises(flow.Refused, match="email"):
        flow.cmd_pr(args)


@pytest.mark.parametrize("case", ["edit", "hidden", "moved", "line ends", "not text", "mode"])
def test_any_other_edit_ends_the_review(case: str, repo: Repository) -> None:
    contents = {
        "edit": repo.edited.replace("c = 3", "c = 5", 1).encode(),
        # A bare carriage return is a line break to Python, but not to git.
        "hidden": repo.edited.replace("b = 4", "b = 4\rindex = print('hidden')", 1).encode(),
        "moved": repo.TWINS.replace("b = 2", "b = 4").replace("b = 4", "b = 2", 1).encode(),
        "line ends": repo.edited.replace("\n", "\r\n").encode(),
        "not text": repo.edited.encode() + b"# \xff\n",
    }
    if case == "mode":
        flow.git("update-index", "--chmod=+x", "code.py")
        flow.git("commit", "-q", "-m", "x")
        head = flow.git("rev-parse", "HEAD")
    else:
        head = repo.commit({"code.py": contents[case]})
    assert not flow.covers(repo.seen, head)


def test_edit_hidden_in_a_merge_of_main_ends_the_review(repo: Repository) -> None:
    repo.move_main({"other.txt": b"2\n"})
    flow.git("merge", "-q", "--no-commit", "main")
    head = repo.commit({"other.txt": b"3\n"})
    assert not flow.covers(repo.seen, head)


def test_conflict_solved_by_hand_ends_the_review(repo: Repository) -> None:
    repo.move_main({"code.py": repo.TWINS.replace("b = 2", "b = 9", 1).encode()})
    with pytest.raises(flow.Refused):
        flow.git("merge", "-q", "main")
    head = repo.commit({"code.py": repo.edited.encode()})
    assert not flow.covers(repo.seen, head)


def test_reviewed_commit_and_newest_main_are_fetched(
    repo: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow.git("push", "-q", "origin", "topic")
    other = repo.work.parent / "other"
    flow.git("clone", "-q", "--single-branch", "-b", "main", f"file://{repo.origin}", str(other))
    repo.move_main({"other.txt": b"2\n"})
    # The branch was redone on the newer main, so the reviewed commit is no part of it.
    flow.git("reset", "-q", "--hard", "main")
    head = repo.commit({"code.py": repo.edited.encode()})
    flow.git("push", "-q", "--force", "origin", "topic")
    monkeypatch.chdir(other)
    flow.fetch(head)
    with pytest.raises(flow.Refused):
        flow.git("cat-file", "-e", repo.seen)  # not here yet, so covers has to fetch it
    assert flow.covers(repo.seen, head)


def test_failure_to_compare_never_falls_back_to_an_older_verdict(repo: Repository) -> None:
    older = review(flow.CLEAN, commit=repo.seen, at="1")
    lost = review(flow.BLOCKING, commit=OLD, at="2")
    head = repo.commit({"other.txt": b"2\n"})
    with pytest.raises(flow.Refused, match="fetch"):
        flow.verdict_on([older, lost], head)


def test_git_too_old_to_compare_says_so(repo: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
    head = repo.commit({"other.txt": b"2\n"})
    attempt = flow.attempt

    def old_git(*args: str, stdin: str | None = None) -> Any:
        if "merge-tree" in args:
            return subprocess.CompletedProcess(args, 129, "", "usage")
        return attempt(*args, stdin=stdin)

    monkeypatch.setattr(flow, "attempt", old_git)
    with pytest.raises(flow.Refused, match="can't compare"):
        flow.covers(repo.seen, head)


def test_conflict_in_a_file_with_an_odd_name_is_a_plain_no(repo: Repository) -> None:
    # Only Linux allows a name that isn't valid text.
    name = os.fsdecode(b"odd-\xff.txt") if sys.platform == "linux" else "odd-\u00e9.txt"
    seen = repo.commit({name: b"mine\n"})
    flow.git("push", "-q", "origin", "topic")
    repo.move_main({name: b"theirs\n"})
    with pytest.raises(flow.Refused):
        flow.git("merge", "-q", "main")
    head = repo.commit({name: b"both\n"})
    assert not flow.covers(seen, head)


@pytest.mark.parametrize(
    ("text", "opened"),
    [("Closes #3", True), ("Related to #3", True), ("Closes #33", False), ("Nothing", False)],
)
def test_pull_request_that_opens_also_passes_the_issue_rule_of_merge(
    text: str, opened: bool, repo: Repository, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body = tmp_path / "pr.md"
    body.write_text(f"{text}\n" + "".join(f"{part}\nWritten.\n" for part in flow.PR_HEADINGS))
    writes = []

    def api(path: str, method: str = "GET", payload: Any = None) -> Any:
        if method != "GET":
            writes.append(payload)
        return {"state": "open", "number": 5, "html_url": "link"}

    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "api_all", lambda path, key=None: [])
    arguments = ["pr", "--issue", "3", "--title", "fix: a thing", "--body-file", str(body)]
    assert flow.main(arguments) == (0 if opened else 1)
    assert bool(writes) == opened
    if opened:
        assert writes[0]["draft"] and writes[0]["head"] == "topic"
        assert problems(pull={"body": writes[0]["body"]}) == []


@pytest.mark.parametrize(
    ("email", "issue", "expected"),
    [
        ("person@example.com", "open", "not no-reply"),
        ("noreply@github.com", "closed", "is closed"),
    ],
)
def test_pull_request_is_refused_before_anything_is_pushed(
    email: str,
    issue: str,
    expected: str,
    repo: Repository,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    flow.git("config", "user.email", email)
    repo.commit({"other.txt": b"2\n"})
    body = tmp_path / "pr.md"
    body.write_text("Closes #3\n" + "".join(f"{part}\nWritten.\n" for part in flow.PR_HEADINGS))
    monkeypatch.setattr(flow, "api", lambda path: {"state": issue})
    arguments = ["pr", "--issue", "3", "--title", "fix: a thing", "--body-file", str(body)]
    assert flow.main(arguments) == 1
    assert expected in capsys.readouterr().err
    assert flow.git("ls-remote", "--heads", "origin", "topic") == ""


def comment(text: str, who: str = "OWNER") -> dict[str, Any]:
    return {"body": f"{text}{flow.FOOTER}", "author_association": who}


@pytest.mark.parametrize(
    ("comments", "holder"),
    [
        ([], None),
        ([comment("CLAIM a"), comment("CLAIM b")], "a"),
        ([comment("CLAIM a"), comment("CLAIM b"), comment("RELEASE a")], "b"),
        ([comment("CLAIM a"), comment("RELEASE a"), comment("CLAIM b"), comment("CLAIM a")], "b"),
        ([comment("CLAIM a", who="NONE"), comment("CLAIM b")], "b"),
        ([comment("CLAIM a"), comment("RELEASE a", who="NONE")], "a"),
        ([comment("I claim that this is wrong")], None),
    ],
)
def test_oldest_open_claim_holds_the_issue(
    comments: list[dict[str, Any]], holder: str | None
) -> None:
    assert flow.claim_holder(comments) == holder


class GitHub:
    """Answers the calls a command makes, and keeps what it wrote."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, issues: list[dict[str, Any]]) -> None:
        self.issues, self.comments, self.pulls = issues, [comment("CLAIM first")], []
        self.writes: list[tuple[str, str, Any]] = []
        monkeypatch.setattr(flow, "api", self.api)
        monkeypatch.setattr(flow, "api_all", self.api_all)

    def api(self, path: str, method: str = "GET", payload: Any = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, payload))
            if path.endswith("/comments"):
                self.comments.append({"body": payload["body"], "author_association": "OWNER"})
        return {"state": "open", "number": 7, "sha": HEAD}

    def api_all(self, path: str, key: str | None = None) -> list[Any]:
        if path.endswith("/comments"):
            return self.comments
        return self.pulls if path.startswith("pulls") else self.issues


def test_closed_issue_cannot_be_claimed(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = GitHub(monkeypatch, [])
    monkeypatch.setattr(flow, "api", lambda path: {"state": "closed"})
    with pytest.raises(flow.Refused, match="is closed"):
        flow.cmd_claim(flow.parser().parse_args(["claim", "3", "--branch", "mine"]))
    assert hub.writes == []


@pytest.mark.parametrize(
    ("who", "branch", "refused"),
    [("OWNER", "other", True), ("NONE", "other", False), ("OWNER", "mine", False)],
)
def test_only_another_pull_request_of_ours_takes_an_issue(
    who: str, branch: str, refused: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = GitHub(monkeypatch, [])
    hub.comments = []
    pull = {"number": 6, "body": "Closes #3", "head": {"ref": branch}, "author_association": who}
    hub.pulls = [pull]
    args = flow.parser().parse_args(["claim", "3", "--branch", "mine"])
    if refused:
        with pytest.raises(flow.Refused, match="#6 already covers it"):
            flow.cmd_claim(args)
    else:
        assert flow.cmd_claim(args) == "Issue #3 is yours."


def test_claiming_a_taken_issue_is_refused_and_leaves_no_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = GitHub(monkeypatch, [])
    with pytest.raises(flow.Refused, match="already taken by first"):
        flow.cmd_claim(flow.parser().parse_args(["claim", "3", "--branch", "second"]))
    flow.cmd_claim(flow.parser().parse_args(["claim", "3", "--branch", "first", "--release"]))
    assert flow.claim_holder(hub.comments) is None


def urgent(number: int, who: str, access: str = "NONE") -> dict[str, Any]:
    return {
        "title": flow.BROKEN_MAIN,
        "number": number,
        "user": {"login": who},
        "author_association": access,
    }


@pytest.mark.parametrize(
    ("result", "issue_open", "expected"),
    [
        ("failure", False, [("POST", "issues")]),
        ("failure", True, [("POST", "issues/9/comments")]),
        ("success", True, [("POST", "issues/9/comments"), ("PATCH", "issues/9")]),
        ("success", False, []),
        ("cancelled", False, [("POST", "issues")]),
        ("skipped", True, []),
    ],
)
def test_one_issue_follows_the_checks_on_main(
    result: str, issue_open: bool, expected: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("GITHUB_SHA", HEAD)
    issues = [urgent(8, who="stranger")]
    issues += [urgent(9, who=flow.CI_USER)] if issue_open else []
    hub = GitHub(monkeypatch, issues)
    flow.cmd_report(flow.parser().parse_args(["report", "--result", result]))
    assert [(method, path) for method, path, _ in hub.writes] == expected
    if expected == [("POST", "issues")]:
        # Without this label and title the next run and the merge check wouldn't find it.
        assert "p1" in hub.writes[0][2]["labels"]
        assert hub.writes[0][2]["title"] == flow.BROKEN_MAIN
    if len(expected) == 2:
        assert hub.writes[1][2] == {"state": "closed"}


def test_urgent_issue_filed_by_the_owner_counts_too(monkeypatch: pytest.MonkeyPatch) -> None:
    GitHub(monkeypatch, [urgent(9, who="someone", access="OWNER")])
    assert flow.broken_main_issue() == 9


def test_rerun_of_an_old_commit_reports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("GITHUB_SHA", OLD)
    hub = GitHub(monkeypatch, [urgent(9, who=flow.CI_USER)])
    for result in ("success", "failure"):
        flow.cmd_report(flow.parser().parse_args(["report", "--result", result]))
    assert hub.writes == []


@pytest.mark.parametrize(
    ("checks", "state"),
    [
        (ci(), "green"),
        ([check for check in ci() if check["name"] in flow.MAIN_CHECKS], "green"),  # no Mac there
        ([], "waiting"),
        (ci()[:1], "waiting"),
        (ci("in_progress", None), "waiting"),
        (ci()[:1] + ci(conclusion="failure")[1:], "red"),
        (ci(conclusion="cancelled"), "cancelled"),
        (ci()[:1] + ci(conclusion="skipped")[1:], "waiting"),
    ],
)
def test_state_of_main(checks: list[dict[str, Any]], state: str) -> None:
    assert flow.checks_state(checks) == state


@pytest.mark.parametrize(
    ("newest", "conclusion", "expected"),
    [
        (HEAD, "success", "pass"),
        (OLD, "cancelled", "newer merge replaced"),
        (HEAD, "cancelled", "FAILED"),
        (HEAD, "failure", "FAILED"),
        (HEAD, None, "no result yet"),
    ],
)
def test_waiting_for_main(
    newest: str, conclusion: str | None, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [flow.Refused("no network"), ci(conclusion=conclusion)]

    def api_all(path: str, key: str | None = None) -> list[Any]:
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(flow, "api_all", api_all)
    monkeypatch.setattr(flow, "api", lambda path: {"sha": newest})
    try:
        said = flow.wait_for_main(HEAD, tries=3, pause=0)
    except flow.MainBroken as broken:
        said = str(broken)
    assert expected in said


def test_merge_looks_at_the_urgent_issue_and_waits_for_main(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pull = {
        "state": "open",
        "title": "fix: a thing",
        "draft": False,
        "body": "Closes #3",
        "base": {"ref": "main"},
        "head": {"sha": HEAD},
        "author_association": "OWNER",
        "mergeable": True,
        "merge_commit_sha": "c1",
    }
    urgent_issues: list[Any] = [urgent(9, who=flow.CI_USER)]
    writes = []

    def api(path: str, method: str = "GET", payload: Any = None) -> Any:
        if method != "GET":
            writes.append((path, payload["sha"]))
            return {"sha": OLD}
        if path == "commits/c1":
            return commit("noreply@github.com")
        return {"behind_by": 0} if path.startswith("compare") else pull

    def api_all(path: str, key: str | None = None) -> list[Any]:
        if path.startswith("issues"):
            return urgent_issues
        if path.endswith("check-runs"):
            return ci()
        return [review(flow.CLEAN)] if path.endswith("reviews") else []

    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "api_all", api_all)
    fetched: list[str] = []
    monkeypatch.setattr(flow, "fetch", fetched.append)
    assert flow.main(["merge", "5"]) == 1
    assert "see issue #9" in capsys.readouterr().err
    assert writes == []
    assert fetched == [HEAD]
    urgent_issues.clear()
    assert flow.main(["merge", "5"]) == 0
    assert writes == [("pulls/5/merge", HEAD)]
    assert "The checks on main pass." in capsys.readouterr().out


def test_broken_main_ends_the_merge_with_its_own_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(flow, "api_all", lambda path, key=None: ci(conclusion="failure"))
    monkeypatch.setattr(flow, "cmd_merge", lambda args: flow.wait_for_main(HEAD))
    assert flow.main(["merge", "5"]) == 2
    assert "FAILED after this merge" in capsys.readouterr().err
