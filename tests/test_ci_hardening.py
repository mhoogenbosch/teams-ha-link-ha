"""L8: the CI hardening stays in place."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def _steps() -> list[dict]:
    steps: list[dict] = []
    for workflow in WORKFLOWS:
        data = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        for job in data["jobs"].values():
            steps.extend(job.get("steps", []))
    return steps


def test_every_checkout_drops_credentials() -> None:
    checkouts = [
        s for s in _steps() if s.get("uses", "").startswith("actions/checkout@")
    ]
    assert checkouts
    for step in checkouts:
        assert step.get("with", {}).get("persist-credentials") is False


def test_dependabot_waits_a_week() -> None:
    data = yaml.safe_load(
        (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    )
    for update in data["updates"]:
        assert update["cooldown"]["default-days"] >= 7


def test_lint_install_requires_hashes() -> None:
    runs = [s["run"] for s in _steps() if "requirements_lint.txt" in s.get("run", "")]
    assert runs
    assert all("--require-hashes" in run for run in runs)
    assert "--hash=sha256:" in (ROOT / "requirements_lint.txt").read_text(
        encoding="utf-8"
    )
