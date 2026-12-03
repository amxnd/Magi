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


def result_markers(run_id: str) -> tuple[str, str]:
    return f"<<<MAGI-{run_id}-BEGIN>>>", f"<<<MAGI-{run_id}-END>>>"


def build_agent_prompt(question: str, agent: str, run_id: str) -> str:
    info = AGENTS[agent]
    begin, end = result_markers(run_id)
    return f"""You are {info['title']}, one subsystem in a three-agent MAGI decision system.
Your perspective: {info['personality']}
Assess the question independently. Keep the answer concise and explain your reasoning briefly.

First decide whether the question is linguistically answerable with a direct yes/no:
- YES_NO if a direct yes/no answer is natural.
- OPEN otherwise.

For YES_NO questions, choose exactly one vote:
- YES: an unconditional yes.
- NO: your answer is no.
- CONDITIONAL: it is yes only under stated conditions or the answer depends on conditions.
For OPEN questions, use vote INFO. Do not force a yes/no vote.

Return the result in exactly this structure. Keep each metadata value on one line. Put the explanation after ANSWER:.
{begin}
QUESTION_TYPE: YES_NO or OPEN
VOTE: YES, NO, CONDITIONAL, or INFO
CONDITIONS: none or a concise condition
ANSWER:
Your concise reasoning and answer.
{end}

Question:
{question}
"""


def parse_agent_response(agent: str, text: str, run_id: str) -> AgentResult:
    begin, end = result_markers(run_id)
    start_at = text.casefold().rfind(begin.casefold())
    if start_at < 0:
        raise ValueError("MAGI result marker was not found in the app window text.")
    body = text[start_at + len(begin) :]
    end_at = body.casefold().find(end.casefold())
    if end_at < 0:
        raise ValueError("MAGI result is still incomplete.")
    body = body[:end_at].strip()
    if body.startswith("```"):
        body = body.strip("`").strip()

    header, separator, answer = body.partition("ANSWER:")
    if not separator:
        raise ValueError("MAGI result is missing its ANSWER section.")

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
    """Apply MAGI priority: error, info, no, conditional, unanimous yes."""
    if any(result.error for result in results.values()) or len(results) < len(AGENTS):
        return Decision("error", "One or more MAGI subsystems encountered an error.", results)

    open_count = sum(result.question_type == "OPEN" for result in results.values())
    required = math.ceil(len(results) / 2)
    if open_count >= required:
        return Decision("info", "The question was not classified as yes/no.", results)

    if any(result.vote == "NO" for result in results.values()):
        return Decision("no", "At least one subsystem answered no.", results)
    if any(result.vote == "CONDITIONAL" for result in results.values()):
        return Decision("conditional", "At least one subsystem gave a conditional yes.", results)
    if len(results) == len(AGENTS) and all(
        result.question_type == "YES_NO" and result.vote == "YES"
        for result in results.values()
    ):
        return Decision("yes", "All three subsystems gave an unconditional yes.", results)
    return Decision("error", "The subsystem results did not form a complete vote.", results)
