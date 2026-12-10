"""Who is called, and when. Pure functions over the configuration: no I/O, fully unit-tested."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    kind: str                # local | advisor | cloud
    agent: str               # "opencode" for local, else claude | agy
    model: str
    rounds: int = 1
    fresh: bool = False      # restart from the base commit
    with_hint: bool = False  # include the advisor's hint in the prompt
    effort: str = ""         # advisor only: reasoning effort passed to the CLI ("" = the CLI's default)


def ladder(cfg: dict) -> list[Step]:
    ex, steps = cfg["executor"], []
    for s in cfg["ladder"]:
        if s["kind"] == "local":
            model = ex.get(s["model"], s["model"])          # "primary"/"backup" or a literal model name
            steps.append(Step("local", "opencode", model, int(s.get("rounds", 1)), bool(s.get("fresh")),
                              bool(s.get("with_hint"))))
        else:
            steps.append(Step(s["kind"], s["agent"], s.get("model", ""), int(s.get("rounds", 1)),
                              bool(s.get("fresh")), False, s.get("effort", "")))
    return steps


def family(cfg: dict, author: str) -> str:
    """Family of an agent or model name, by the longest matching prefix in [families]."""
    name = author.lower()
    best = ""
    for prefix in cfg["families"]:
        if name.startswith(prefix.lower()) and len(prefix) > len(best):
            best = prefix
    return cfg["families"][best] if best else name.split(":")[0]


def reviewers(cfg: dict, author: str) -> list[str]:
    """Reviewers in order of preference; never of the patch author's family (agy first, then Claude)."""
    fam = family(cfg, author)
    return [c for c in ("agy", "claude") if family(cfg, c) != fam]


def reviewer(cfg: dict, author: str) -> str | None:
    r = reviewers(cfg, author)
    return r[0] if r else None


def risk(cfg: dict, changed_lines: int, paths: list[str]) -> str:
    r = cfg["review"]
    if changed_lines > r["max_lines"]:
        return "high"
    low = [p.lower() for p in paths]
    if any(tok.lower() in p for tok in r["risk_paths"] for p in low):
        return "high"
    return "low"


def needs_review(cfg: dict, risk_level: str, escalated: bool, has_acceptance: bool = True) -> bool:
    """A task without hidden acceptance tests is verified by its gate alone, and a gate can be weak: in F5
    (2026-12-09) the gate was `cargo build --all-targets`, orq reported `passed` on 38 of 38 tasks, the judge
    failed 11 of them, and the risk rule rated every one of those 11 low, so not one reached a reviewer. Such a
    task is therefore reviewed whatever its risk, unless review.require_without_acceptance is false.
    `when = "never"` still means never: turning review off must turn it off."""
    r = cfg["review"]
    when = r["when"]
    if when == "never":
        return False
    if when == "always":
        return True
    unverified = not has_acceptance and r.get("require_without_acceptance", True)
    return when == "high_risk" and (risk_level == "high" or escalated or unverified)


def within_budget(cfg: dict, agent: str, used_today: int) -> bool:
    limit = cfg["budget"].get(f"{agent}_calls_per_day")
    return limit is None or used_today < limit


def _protected(cfg: dict, path: str) -> bool:
    """A protected entry matches whole path components at any depth: "tests/" protects tests/x.py and
    pkg/tests/x.py (not latest/x.py); "gate.json" protects gate.json and .agent-memory/gate.json (not mygate.json).
    An entry without a trailing slash also protects a directory of that name."""
    p = "/" + path
    for entry in cfg["review"]["protected"]:
        e = entry.strip("/")
        if e and (f"/{e}/" in p or (not entry.endswith("/") and p.endswith(f"/{e}"))):
            return True
    return False


def tampered(cfg: dict, name_status: list[tuple[str, str]]) -> list[str]:
    """Existing protected files that were deleted or renamed away. Always tampering.
    verify.diff_stats reports a rename as D old + A new, so a test moved out of a protected path shows as D."""
    return [f"{st} {path}" for st, path in name_status if st[:1] in ("D", "R") and _protected(cfg, path)]


def modified_protected(cfg: dict, name_status: list[tuple[str, str]]) -> list[str]:
    """Existing protected files that were edited. Allowed only if the ORIGINAL versions still pass
    (agents often add good tests to an existing file; weakening an existing test must fail).
    T (type change, e.g. a test file replaced by a symlink) is judged the same way."""
    return [path for st, path in name_status if st[:1] in ("M", "T") and _protected(cfg, path)]


def harness_path(cfg: dict, path: str) -> bool:
    """True for agent configuration files (see review.harness_paths in config.py)."""
    parts = path.split("/")
    for entry in cfg["review"].get("harness_paths", []):
        if entry.endswith("/"):
            if path.startswith(entry) or f"/{entry}" in f"/{path}":
                return True
        elif parts[-1] == entry:
            return True
    return False


def harness_changed(cfg: dict, name_status: list[tuple[str, str]]) -> list[str]:
    """Agent configuration files that were added, edited, deleted or renamed. Always tampering: unlike tests,
    an executor has no legitimate reason to change the instructions the next agent will read."""
    return [f"{st} {path}" for st, path in name_status if harness_path(cfg, path)]
