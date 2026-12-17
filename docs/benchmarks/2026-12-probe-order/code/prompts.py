"""F7: the requests of the three arms. No machine dependencies: read it and check it apart.

Arm A is orq's own review prompt, untouched. The other requests are made **from it**, by replacing the one
sentence that asks for a verdict and a probe. Everything else - the role, what was already checked, the
requirement, the criteria, the diff - reaches the reviewer character for character as in arm A, so the arms
differ in the request and in nothing else. If orq's prompt ever stops containing that sentence, `swap` refuses
to go on instead of quietly sending something else.
"""
from __future__ import annotations

# orq/engine.py, Engine.review. Arm A.
ASK_A = ("Answer SUSPECT only for a concrete defect, and then give a shell command that fails because of it "
         "(probe). Otherwise APPROVE.")

# Arm B, first call: a check of the requirement, written by a reviewer that was not asked to accuse.
ASK_B1 = ("Do not say whether the change is right or wrong. Write one short shell command that checks whether "
          "the code, after this change, meets the requirement: it must exit 0 if the requirement is met and "
          "non-zero if not. Say in one sentence what it checks.")

# Arm B, second call: the verdict of arm A without the request for a command.
ASK_B2 = "Answer SUSPECT only for a concrete defect. Otherwise APPROVE."

# Arm C, first call: an input that tells the two versions apart, with no judgement attached.
ASK_C1 = ("Do not say whether the change is right or wrong. Write one short shell command whose output or exit "
          "status differs between the code before this change and the code after it. Say in one sentence what "
          "behaviour it exercises. If no command can show a difference, answer null.")

SCHEMA_B1 = {"type": "object",
             "properties": {"probe": {"type": "string"}, "checks": {"type": "string"}},
             "required": ["probe", "checks"]}
SCHEMA_B2 = {"type": "object",
             "properties": {"verdict": {"type": "string", "enum": ["APPROVE", "SUSPECT"]},
                            "reasons": {"type": "array", "items": {"type": "string"}}},
             "required": ["verdict", "reasons"]}
SCHEMA_C1 = {"type": "object",
             "properties": {"probe": {"type": ["string", "null"]}, "exercises": {"type": "string"}},
             "required": ["probe", "exercises"]}
SCHEMA_C2 = {"type": "object",
             "properties": {"class": {"type": "string", "enum": ["REQUIRED", "NOT_STATED", "CONTRARY"]},
                            "reason": {"type": "string"}},
             "required": ["class", "reason"]}

OUTPUT_CHARS = 3000          # of each of the two outputs shown to the classifier of arm C


def swap(prompt_a: str, ask: str) -> str:
    """Arm A's prompt with its request replaced."""
    if prompt_a.count(ASK_A) != 1:
        raise RuntimeError("orq's review prompt no longer holds the sentence this study replaces "
                           f"({prompt_a.count(ASK_A)} occurrences): the arms would not be comparable")
    return prompt_a.replace(ASK_A, ask)


def classify(goal: str, criteria: list[str], command: str, before: str, after: str) -> str:
    """Arm C, second call. The classifier gets the requirement and what was observed, and **not the diff**: it
    judges a difference in behaviour, not a patch."""
    return ("A command was run on the code before and after a change. You do not see the change, only what the "
            "command printed. Do not run anything.\n"
            "Does the requirement ask for this difference (REQUIRED), say nothing about it (NOT_STATED), or "
            "contradict it (CONTRARY)?\n\n"
            f"Requirement: {goal}\nCriteria:\n" + "\n".join(f"- {c}" for c in criteria) +
            f"\n\nCommand:\n{command}\n\nOutput before the change:\n{before[-OUTPUT_CHARS:]}\n\n"
            f"Output after the change:\n{after[-OUTPUT_CHARS:]}\n")
