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
        ({"approved": HEAD[:9]}, "Give the full id"),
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
    assert problems(files=["scripts/dev/flow"], approved=HEAD) == []


def test_moving_a_guarded_file_away_still_needs_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {
        "pulls/5": {
            "state": "open",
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
        "pulls/5/commits": [commit("noreply@anthropic.com")],
    }
    monkeypatch.setattr(flow, "api", lambda path: answers[path])
    monkeypatch.setattr(flow, "api_all", lambda path, key=None: lists[path])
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
