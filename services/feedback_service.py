# services/feedback_service.py
import re
import time
import random
import logging
from datetime import datetime
from collections import OrderedDict
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)


class QuotaExhaustedError(Exception):
    """Raised when the LLM service daily or billing quota has been exhausted."""
    pass


def determine_tone_hint(score: float, total_marks: float) -> str:
    """
    Select feedback tone_hint based on score percentage:
      - below 40%: "supportive, focus on fundamentals"
      - 40-75%: "encouraging, name the specific gaps"
      - above 75%: "brief praise, point out remaining gaps"
    """
    if total_marks <= 0:
        percent = 0.0
    else:
        percent = (score / total_marks) * 100.0

    if percent < 40.0:
        return "supportive, focus on fundamentals"
    elif percent <= 75.0:
        return "encouraging, name the specific gaps"
    else:
        return "brief praise, point out remaining gaps"


def build_feedback_prompt(
    title: str,
    score: float,
    total_marks: float,
    wrong_items: List[Dict[str, Any]]
) -> str:
    """
    Build concise feedback prompt according to specifications:
      - Send at most 5 wrong answers, grouped by topic.
      - Truncate question text at 200 characters.
      - Graceful fallback when topic, explanation, or distractor_note are missing.
    """
    if total_marks <= 0:
        percent = 0.0
    else:
        percent = round((score / total_marks) * 100.0, 1)

    tone_hint = determine_tone_hint(score, total_marks)
    capped_wrong = wrong_items[:5]

    # Group by topic preserving order
    grouped: Dict[str, List[Dict[str, Any]]] = OrderedDict()
    for item in capped_wrong:
        topic = (item.get("topic") or "").strip() or "General"
        grouped.setdefault(topic, []).append(item)

    mistake_blocks = []
    for topic, items in grouped.items():
        for item in items:
            q_text = (item.get("question") or "").strip()[:200]
            chosen = (item.get("chosen_text") or "No answer").strip()
            correct = (item.get("correct_text") or "N/A").strip()
            misconception = (item.get("distractor_note") or "").strip()
            explanation = (item.get("explanation") or "").strip()

            entry_lines = []
            if topic and topic.lower() != "general":
                entry_lines.append(f"Topic: {topic}")
            entry_lines.append(f"Question: {q_text}")
            entry_lines.append(f"Student chose: {chosen}")
            if misconception:
                entry_lines.append(f"Likely misconception: {misconception}")
            entry_lines.append(f"Correct: {correct}")
            if explanation:
                entry_lines.append(f"Why: {explanation}")

            mistake_blocks.append("\n".join(entry_lines))

    mistakes_str = "\n\n".join(mistake_blocks) if mistake_blocks else "None"

    prompt = f"""You are an academic tutor giving short, specific feedback to a student.

Quiz: {title}
Score: {score}/{total_marks} ({percent}%)

Mistakes:
{mistakes_str}

Output format:
Overall: one sentence on performance, tone: {tone_hint}. Do not restate the score.
Then for each mistake:
Topic: <topic>
You assumed: <the misconception in plain words>
Actually: <correct answer + one-sentence explanation>
Focus: one sentence naming the 1-2 topics to revise first.

Rules: use only the information given, do not invent facts, under 120 words total, no greetings, no filler praise."""
    return prompt.strip()


def get_perfect_score_message(title: str) -> str:
    """Fixed feedback message for perfect scores — skips LLM call."""
    return (
        f"Overall: Outstanding performance on {title}! You answered all questions correctly "
        "and demonstrated complete mastery of the tested material.\n"
        "Focus: Continue maintaining this high standard and explore advanced topics in this subject."
    )


def get_fallback_template_feedback(title: str, wrong_items: List[Dict[str, Any]]) -> str:
    """
    Rule-based template feedback stored when LLM calls fail after retries or quota exhaustion.
    Ensures the student receives constructive, actionable review guidance without an LLM.
    """
    if not wrong_items:
        return get_perfect_score_message(title)

    lines = ["Overall: Here is a breakdown of the key concepts to review from this assessment:"]
    for item in wrong_items[:5]:
        topic = item.get("topic") or "Key Concept"
        q_text = (item.get("question") or "")[:120]
        correct = item.get("correct_text") or "N/A"
        expl = item.get("explanation") or ""
        expl_text = f" ({expl})" if expl else ""
        lines.append(f"- Topic: {topic} | Question: {q_text} | Correct Answer: {correct}{expl_text}")

    topics = list(OrderedDict.fromkeys([item.get("topic") or "the covered units" for item in wrong_items[:3]]))
    topics_str = ", ".join(topics)
    lines.append(f"Focus: Review {topics_str} in your course materials before retaking or moving to the next unit.")
    return "\n\n".join(lines)


def parse_retry_delay(error_str: str) -> Optional[float]:
    """Extract retryDelay from Gemini error messages if available."""
    # Matches retryDelay of "XXs" or "XX.X s" or "retry_delay: XX"
    match = re.search(r"retry(?:_delay|Delay)[\"':\s]+([0-9]+(?:\.[0-9]+)?)\s*s?", error_str, re.IGNORECASE)
    if match:
        try:
            return float(match.group(1))
        except (ValueError, TypeError):
            pass
    return None


def is_daily_or_billing_quota_exhausted(error_str: str) -> bool:
    """Detect if error indicates daily or billing quota exhaustion rather than a per-minute rate limit."""
    err_lower = error_str.lower()
    indicators = [
        "queries per day",
        "daily limit",
        "quota exceeded for quota metric 'queries' and limit 'queries per day'",
        "check your plan and billing",
        "billing quota",
        "account quota",
    ]
    return any(ind in err_lower for ind in indicators)
