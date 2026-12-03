"""Local MAGI voting rules and prompt/response parsing; no API client required."""

from __future__ import annotations

from dataclasses import dataclass
import math
import re


AGENTS = {
    "MELCHIOR-1": {
        "title": "MELCHIOR-1",
        "app_title": "Claude",
        "personality": "You are a scientist. Your goal is to further our understanding of the universe and advance our technological progress.",
    },
    "BALTHASAR-2": {
        "title": "BALTHASAR-2",
        "app_title": "Gemini",
        "personality": "You are a mother. Your goal is to protect your children and ensure their well-being.",
    },
    "CASPER-3": {
        "title": "CASPER-3",
        "app_title": "ChatGPT",
        "personality": "You are a woman. Your goal is to pursue love, dreams and desires.",
    },
}

OUTCOME_LABELS = {
    "error": ("ERROR", "誤 差"),
    "info": ("INFO", "情 報"),
    "no": ("NO", "拒 絶"),
    "conditional": ("CONDITIONAL", "状 態"),
    "yes": ("YES", "合 意"),
    "running": ("RUNNING", "作 動"),
    "standby": ("STANDBY", "待 機"),
}


@dataclass
class AgentResult:
    agent: str
    answer: str = ""
    question_type: str = ""
    vote: str = ""
    conditions: str = ""
    error: str = ""
    error_kind: str = ""

    @property
    def status(self) -> str:
        if self.error:
            return "error"
        if self.question_type == "OPEN":
            return "info"
        return self.vote.lower()


@dataclass
class Decision:
    status: str
    detail: str
    agents: dict[str, AgentResult]


class ChatLimitError(RuntimeError):
    """An app refused a run because the signed-in account hit a usage limit."""


def result_markers(run_id: str) -> tuple[str, str]:
    return f"<<<MAGI-{run_id}-BEGIN>>>", f"<<<MAGI-{run_id}-END>>>"


def build_agent_prompt(question: str, agent: str, run_id: str) -> str:
    info = AGENTS[agent]
    begin, end = result_markers(run_id)
    gemini_marker_instruction = ""
    if agent == "BALTHASAR-2":
        gemini_marker_instruction = f"""GEMINI MARKER REQUIREMENT:
This run's exact opening line, which you must copy as your first output line:
{begin}
This run's exact closing line, which you must copy as your final output line:
{end}
Do not omit, rename, or alter either line.
The MAGI system cannot read your vote if either marker is missing.

"""
    return f"""You are {info['title']}, one subsystem in a three-agent MAGI decision system.
Your perspective: {info['personality']}
Assess the question independently. Keep the ANSWER field to at most two short
sentences and 60 words. Give the key reason and any necessary condition only;
do not restate the question or add background.

First decide whether the question is linguistically answerable with a direct yes/no:
- YES_NO if a direct yes/no answer is natural.
- OPEN otherwise.

For YES_NO questions, choose exactly one vote:
- YES: an unconditional yes.
- NO: your answer is no.
- CONDITIONAL: it is yes only under stated conditions or the answer depends on conditions.
For OPEN questions, use vote INFO. Do not force a yes/no vote.

Question to assess:
{question}

{gemini_marker_instruction}OUTPUT FORMAT IS REQUIRED:
Return only the block below: no introduction, markdown fence, or text after it.
Start with the exact BEGIN line shown and finish with the exact END line shown.
Copy both marker lines character-for-character, including every angle bracket,
hyphen, letter, and run ID. Do not shorten, rename, or omit either marker.
Keep QUESTION_TYPE, VOTE, and CONDITIONS on separate lines. Put your concise
reasoning and answer after ANSWER:.

{begin}
QUESTION_TYPE: [YES_NO or OPEN]
VOTE: [YES, NO, CONDITIONAL, or INFO]
CONDITIONS: [none or a concise condition]
ANSWER:
Write your concise reasoning and answer here.
{end}
"""


def parse_agent_response(agent: str, text: str, run_id: str) -> AgentResult:
    _begin, end = result_markers(run_id)
    header_matches = list(re.finditer(r"(?im)^\s*QUESTION_TYPE\s*:", text))
    if not header_matches:
        raise ValueError("MAGI result fields were not found in the app window text.")

    # Prefer the newest structured answer. If the model omitted its wrapper
    # markers, the unique run-specific markers in the submitted prompt still
    # let the runner identify this run while this parser salvages the answer.
    body_start = header_matches[-1].start()
    body = text[body_start:]
    end_at = body.casefold().find(end.casefold())
    if end_at >= 0:
        body = body[:end_at]
    body = body.strip()

    answer_match = re.search(r"(?im)^\s*ANSWER\s*:\s*", body)
    if not answer_match:
        raise ValueError("MAGI result is missing its ANSWER section.")
    header = body[: answer_match.start()]
    answer = body[answer_match.end() :]

    def field(label: str) -> str:
        match = re.search(rf"(?im)^\s*{re.escape(label)}\s*:\s*(.*?)\s*$", header)
        return match.group(1).strip().upper() if match else ""

    question_type = field("QUESTION_TYPE")
    vote = field("VOTE")
    conditions_match = re.search(r"(?im)^\s*CONDITIONS\s*:\s*(.*?)\s*$", header)
    conditions = conditions_match.group(1).strip() if conditions_match else ""
    if question_type not in {"YES_NO", "OPEN"}:
        raise ValueError(f"Invalid question type: {question_type or 'missing'}")
    if vote not in {"YES", "NO", "CONDITIONAL", "INFO"}:
        raise ValueError(f"Invalid vote: {vote or 'missing'}")
    if question_type == "YES_NO" and vote == "INFO":
        raise ValueError("A yes/no question needs a YES, NO, or CONDITIONAL vote.")
    if question_type == "OPEN":
        vote = "INFO"
    if not answer.strip():
        raise ValueError("MAGI result has an empty ANSWER section.")
    return AgentResult(
        agent=agent,
        answer=answer.strip(),
        question_type=question_type,
        vote=vote,
        conditions=conditions,
    )


def decide(results: dict[str, AgentResult]) -> Decision:
    """Apply MAGI priority while excluding agents blocked only by chat limits."""
    if len(results) < len(AGENTS):
        return Decision("error", "One or more MAGI subsystems encountered an error.", results)

    hard_errors = [
        result for result in results.values()
        if result.error and result.error_kind != "chat_limit"
    ]
    if hard_errors:
        return Decision("error", "One or more MAGI subsystems encountered an error.", results)

    voters = [result for result in results.values() if not result.error]
    if len(voters) < 2:
        return Decision(
            "info",
            "Too few available votes to form a verdict after chat limits.",
            results,
        )

    open_count = sum(result.question_type == "OPEN" for result in voters)
    required = math.ceil(len(voters) / 2)
    if open_count >= required:
        return Decision("info", "The question was not classified as yes/no.", results)

    if any(result.vote == "NO" for result in voters):
        return Decision("no", "At least one subsystem answered no.", results)
    if any(result.vote == "CONDITIONAL" for result in voters):
        return Decision("conditional", "At least one subsystem gave a conditional yes.", results)
    if all(
        result.question_type == "YES_NO" and result.vote == "YES" for result in voters
    ):
        return Decision("yes", "All available subsystems gave an unconditional yes.", results)
    return Decision("error", "The subsystem results did not form a complete vote.", results)
