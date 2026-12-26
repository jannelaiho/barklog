"""Tests for scripts/dev/flow. A broken merge script stops everyone at once."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "dev" / "flow"
HEAD = "a" * 40
OLD = "b" * 40
CHANGE = "c" * 40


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
        "change": CHANGE,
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
        ({"checks": ci()[:1] + ci("in_progress", None)[1:]}, "still running"),
        ({"checks": ci()[:1] + ci(conclusion="failure")[1:]}, "ended as failure"),
        ({"trial_email": "person@example.com"}, "on the merge commit"),
        ({"trial_email": None}, "still working out"),
        ({"pull": {"mergeable": None}}, "still working out"),
        ({"pull": {"mergeable": False}}, "conflicts with main"),
        ({"approved": OLD}, "ask the owner again"),
        ({"approved": CHANGE[:9]}, "Give the full change id"),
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


def test_newer_clean_verdict_replaces_blocking_one() -> None:
    assert problems(reviews=[review(flow.CLEAN, at="2"), review(flow.BLOCKING, at="1")]) == []


def test_owner_can_approve_workflow_changes() -> None:
    assert problems(files=["scripts/dev/flow"], approved=CHANGE) == []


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
    monkeypatch.setattr(flow, "change_id", lambda head: CHANGE)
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
    monkeypatch.setattr(flow, "fetch", lambda head: None)
    monkeypatch.setattr(flow, "change_id", lambda head: CHANGE)
    args = flow.parser().parse_args(
        ["review", "5", "--commit", OLD, "--verdict", "clean", "--body-file", str(body)]
    )
    with pytest.raises(flow.Refused, match="is now at aaaaaaaaa"):
        flow.cmd_review(args)


def test_outside_contributors_keep_their_own_email() -> None:
    pull = {"author_association": "NONE"}
    assert problems(pull=pull, commits=[commit("person@example.com")], approved=CHANGE) == []


def test_required_checks_are_the_jobs_ci_runs() -> None:
    workflow = (ROOT / ".github/workflows/check.yml").read_text()
    versions = re.search(r"python: \[(.*)\]", workflow)
    assert versions is not None
    jobs = tuple(f"check ({v})" for v in re.findall(r"[\d.]+", versions.group(1)))
    assert jobs == flow.REQUIRED_CHECKS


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


def test_review_of_the_same_change_stays_valid_on_a_new_commit() -> None:
    old = review(f"{flow.CLEAN}\nChange: {CHANGE}", commit=OLD)
    assert problems(reviews=[old]) == []
    other = review(f"{flow.CLEAN}\nChange: {HEAD}", commit=OLD)
    assert "No independent review" in problems(reviews=[other])[0]


def test_repair_of_main_may_merge_while_main_is_broken() -> None:
    assert problems(broken=9, pull={"body": "Closes #3. Related to #9"}) == []


def git(folder: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=noreply@github.com"]
    flow.run("git", "-C", str(folder), *identity, *args)


def test_change_id_survives_a_newer_main_but_not_an_edit(tmp_path: Path) -> None:
    numbers = [f"{n}\n" for n in range(40)]
    file = tmp_path / "file.txt"

    def commit_lines(message: str, **lines: str) -> None:
        now = file.read_text().splitlines(keepends=True) if file.exists() else list(numbers)
        for name, text in lines.items():
            now[int(name[1:])] = f"{text}\n"
        file.write_text("".join(now))
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-q", "-m", message)

    git(tmp_path, "init", "-q", "-b", "main")
    commit_lines("start")
    git(tmp_path, "switch", "-q", "-c", "topic")
    commit_lines("mine", n30="changed")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "main")
    before = flow.change_id("topic", tmp_path)

    git(tmp_path, "switch", "-q", "main")
    # An added line above moves the change without touching it.
    file.write_text("new first line\n" + file.read_text())
    git(tmp_path, "commit", "-q", "-am", "elsewhere")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "main")
    git(tmp_path, "switch", "-q", "topic")
    git(tmp_path, "merge", "-q", "--no-edit", "main")
    assert flow.change_id("topic", tmp_path) == before

    commit_lines("one more edit", n5="also changed")
    assert flow.change_id("topic", tmp_path) != before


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
        return {"state": "open", "number": 7}

    def api_all(self, path: str, key: str | None = None) -> list[Any]:
        if path.endswith("/comments"):
            return self.comments
        return self.pulls if path.startswith("pulls") else self.issues


def test_claiming_a_taken_issue_is_refused_and_leaves_no_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = GitHub(monkeypatch, [])
    with pytest.raises(flow.Refused, match="already taken by first"):
        flow.cmd_claim(flow.parser().parse_args(["claim", "3", "--branch", "second"]))
    flow.cmd_claim(flow.parser().parse_args(["claim", "3", "--branch", "first", "--release"]))
    assert flow.claim_holder(hub.comments) is None


@pytest.mark.parametrize(
    ("result", "issue_open", "expected"),
    [
        ("failure", False, [("POST", "issues")]),
        ("failure", True, [("POST", "issues/9/comments")]),
        ("success", True, [("POST", "issues/9/comments"), ("PATCH", "issues/9")]),
        ("success", False, []),
        ("cancelled", True, []),
    ],
)
def test_one_issue_follows_the_checks_on_main(
    result: str, issue_open: bool, expected: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.setenv(name, "x")
    issues = [{"title": "Something else", "number": 8}]
    issues += [{"title": flow.BROKEN_MAIN, "number": 9}] if issue_open else []
    hub = GitHub(monkeypatch, issues)
    flow.cmd_report(flow.parser().parse_args(["report", "--result", result]))
    assert [(method, path) for method, path, _ in hub.writes] == expected


@pytest.mark.parametrize(
    ("checks", "state"),
    [
        (ci(), "green"),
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


def test_broken_main_ends_the_merge_with_its_own_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(flow, "api_all", lambda path, key=None: ci(conclusion="failure"))
    monkeypatch.setattr(flow, "cmd_merge", lambda args: flow.wait_for_main(HEAD))
    assert flow.main(["merge", "5"]) == 2
    assert "FAILED after this merge" in capsys.readouterr().err
