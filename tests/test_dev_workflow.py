"""Tests for scripts/dev/flow. A broken merge script stops everyone at once."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "dev" / "flow"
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


def problems(**change: Any) -> list[str]:
    """What stops a pull request that is ready except for `change`."""
    pull = {
        "state": "open",
        "draft": False,
        "body": "Closes #3",
        "base": {"ref": "main"},
        "head": {"sha": HEAD},
    }
    pull.update(change.pop("pull", {}))
    facts: dict[str, Any] = {
        "reviews": [review(flow.CLEAN)],
        "checks": [{"name": "check", "status": "completed", "conclusion": "success"}],
        "behind": 0,
        "files": ["README.md"],
        "owner_ok": False,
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
        (
            {"checks": [{"name": "check", "status": "in_progress", "conclusion": None}]},
            "still running",
        ),
        (
            {"checks": [{"name": "check", "status": "completed", "conclusion": "failure"}]},
            "ended as failure",
        ),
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
    assert problems(files=["scripts/dev/flow"], owner_ok=True) == []


def test_moving_a_guarded_file_away_still_needs_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {
        "pulls/5": {
            "state": "open",
            "draft": False,
            "body": "Closes #3",
            "base": {"ref": "main"},
            "head": {"sha": HEAD},
        },
        f"compare/main...{HEAD}": {"behind_by": 0},
    }
    lists = {
        "pulls/5/files": [{"filename": "old.yml", "previous_filename": ".github/workflows/c.yml"}],
        "pulls/5/reviews": [review(flow.CLEAN)],
        f"commits/{HEAD}/check-runs": [
            {"name": "check", "status": "completed", "conclusion": "success"}
        ],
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
    body.write_text("Scope: full\nChecked: code\nNot checked: hardware\n")
    monkeypatch.setattr(flow, "api", lambda path: {"head": {"sha": HEAD}})
    args = flow.parser().parse_args(
        ["review", "5", "--commit", OLD, "--verdict", "clean", "--body-file", str(body)]
    )
    with pytest.raises(flow.Refused, match="is now at aaaaaaaaa"):
        flow.cmd_review(args)


def test_unfilled_template_is_refused(tmp_path: Path) -> None:
    body = tmp_path / "pr.md"
    body.write_text("<!-- a note <kept as it is> -->\n## Checks\n<what ran, and the results>\n")
    with pytest.raises(flow.Refused, match="what ran"):
        flow.read_body(str(body), ("## Checks",))
    body.write_text("<!-- a note <kept as it is> -->\n## Checks\nAll pass.\n")
    assert "All pass." in flow.read_body(str(body), ("## Checks",))


def test_missing_section_is_refused(tmp_path: Path) -> None:
    body = tmp_path / "pr.md"
    body.write_text("## Checks\nAll pass.\n")
    with pytest.raises(flow.Refused, match="## Not verified"):
        flow.read_body(str(body), flow.PR_HEADINGS)


def test_issue_needs_type_and_priority() -> None:
    with pytest.raises(SystemExit):
        flow.parser().parse_args(["issue", "--title", "T", "--body-file", "f"])
