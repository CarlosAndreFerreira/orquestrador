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


def searches_the_web(cfg: dict, agent: str) -> bool:
    """With sandbox.network = "model", an agent whose answer reaches the executor must not have the web either. agy's
    search_web runs at Google, where orq's relay cannot see it, and agy has no option to turn it off (checked
    2026-12-22: behind the relay it still found the pull request that fixes a task). Claude's is turned off by flag."""
    return agent == "agy" and cfg["sandbox"].get("network", "open") == "model"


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


# A person's decision on a task that stopped
#
# A task stops for a person in two different situations, and they are not interchangeable. Either the
# deterministic checks passed and something unmeasurable stopped it - a reviewer's SUSPECT that no probe
# confirmed, a probe that ran out of time, no reviewer of another family to ask - or a check itself failed:
# the gate is red at the base commit, every rung of the ladder failed, an agent would not stop. Only the
# first kind is a judgement call, and only a judgement call is a person's to overturn upwards. Approving the
# second kind would put an opinion where a measurement already spoke, which is the one thing this program
# exists to prevent.
#
# Rejecting is not the mirror of approving: a person may reject anything that has a result, a task orq passed
# included. Refusing work the machine accepted is always safe; accepting work the machine refused is not.
MEASURED_STAGES = ("base_red", "blocked")       # a check failed, so no decision can change the answer


def can_approve(status: str, stage: str, branch: str | None) -> tuple[bool, str]:
    """May a person approve this task, and if not, why not. The reason is shown to them, so it says what to
    do instead."""
    if status in ("pending", "running"):
        return False, f"the task is still {status}; there is nothing to approve yet"
    if status in ("approved", "rejected"):
        return False, f"the task was already {status}"
    if status == "passed":
        return False, "the task passed its checks; there is nothing waiting on you"
    if status == "invalid_acceptance":
        return False, ("the hidden tests pass on the base commit, so they cannot tell a fix from no fix. "
                       "That is a measurement, not an opinion: fix the tests and run the plan again")
    if status == "unsafe_stop":
        return False, ("an agent did not stop cleanly, so what is on the branch may not be what it ran. "
                       "Check the processes and run the task again")
    if status != "needs_human":
        return False, f"a task that is {status} cannot be approved"
    if stage in MEASURED_STAGES:
        why = ("the repository's own gate is red at the base commit" if stage == "base_red"
               else "every rung of the ladder failed its checks")
        return False, (f"{why}, so the work is not finished and approving it would not make it so. "
                       "`orq status` has the output; fix it and run the task again")
    if stage == "acceptance_could_not_run":
        return False, ("the task never ran: the hidden tests' command could not run on the base commit (a "
                       "program missing from the sandbox's PATH, or a test target cargo does not have), so they "
                       "proved nothing. Fix the environment (`orq doctor --plan`) or the tests and run the plan "
                       "again")
    if stage == "acceptance_review":
        return False, ("the task never ran: a reviewer doubted the hidden tests before the first round. "
                       'There is no work to approve. Fix the tests, or set review.acceptance = "warn" '
                       "and run the plan again")
    if not branch:
        return False, "the task left no branch, so there is nothing to look at or approve"
    return True, ""


def can_reject(status: str, stage: str, branch: str | None) -> tuple[bool, str]:
    """May a person reject this task. Anything with a result may be rejected, including a passed task."""
    if status in ("pending", "running"):
        return False, f"the task is still {status}; stop the run with `orq abort` instead"
    if status in ("approved", "rejected"):
        return False, f"the task was already {status}"
    return True, ""
