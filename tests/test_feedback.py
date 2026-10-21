import sys
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    import pytest
except ImportError:
    pytest = None
from unittest.mock import patch, MagicMock

from services.feedback_service import (
    determine_tone_hint,
    build_feedback_prompt,
    get_perfect_score_message,
    get_fallback_template_feedback,
    parse_retry_delay,
    is_daily_or_billing_quota_exhausted,
)


# ── 1. Prompt Builder Tests ──────────────────────────────────

def test_tone_bands():
    # Below 40%
    assert determine_tone_hint(1.0, 5.0) == "supportive, focus on fundamentals"   # 20%
    assert determine_tone_hint(1.9, 5.0) == "supportive, focus on fundamentals"   # 38%
    assert determine_tone_hint(0.0, 10.0) == "supportive, focus on fundamentals"  # 0%

    # 40% to 75%
    assert determine_tone_hint(2.0, 5.0) == "encouraging, name the specific gaps"  # 40%
    assert determine_tone_hint(3.0, 5.0) == "encouraging, name the specific gaps"  # 60%
    assert determine_tone_hint(3.75, 5.0) == "encouraging, name the specific gaps" # 75%

    # Above 75%
    assert determine_tone_hint(4.0, 5.0) == "brief praise, point out remaining gaps" # 80%
    assert determine_tone_hint(4.5, 5.0) == "brief praise, point out remaining gaps" # 90%


def test_five_mistake_cap():
    wrong_items = [
        {
            "topic": f"Topic {i}",
            "question": f"Question {i} text",
            "chosen_text": f"Option {i}",
            "correct_text": f"Correct {i}",
            "distractor_note": f"Misconception {i}",
            "explanation": f"Explanation {i}",
        }
        for i in range(1, 9)  # 8 questions
    ]

    prompt = build_feedback_prompt("Operating Systems", 2.0, 10.0, wrong_items)

    # First 5 should be present
    for i in range(1, 6):
        assert f"Question {i} text" in prompt

    # 6, 7, 8 should be omitted by the 5-mistake cap
    for i in range(6, 9):
        assert f"Question {i} text" not in prompt


def test_missing_topic_and_fields_fallback():
    # Item missing topic, distractor_note, and explanation (old questions legacy compatibility)
    legacy_wrong_items = [
        {
            "topic": None,
            "question": "What is thrashing in OS?",
            "chosen_text": "High CPU utilization",
            "correct_text": "Excessive paging activity",
            "distractor_note": None,
            "explanation": None,
        }
    ]

    prompt = build_feedback_prompt("Memory Management Quiz", 0.0, 1.0, legacy_wrong_items)

    assert "What is thrashing in OS?" in prompt
    assert "Student chose: High CPU utilization" in prompt
    assert "Correct: Excessive paging activity" in prompt
    # Missing fields should not crash and should not display None
    assert "None" not in prompt
    assert "tone: supportive, focus on fundamentals" in prompt


def test_question_text_truncation():
    long_question = "Q" * 350
    wrong_items = [
        {
            "topic": "Process Synchronization",
            "question": long_question,
            "chosen_text": "Mutex",
            "correct_text": "Semaphore",
            "distractor_note": "Confused binary semaphore with mutex",
            "explanation": "A counting semaphore allows N resources.",
        }
    ]

    prompt = build_feedback_prompt("Concurrency Quiz", 0.0, 1.0, wrong_items)
    # The truncated question should be at most 200 characters long
    assert ("Q" * 200) in prompt
    assert ("Q" * 201) not in prompt


def test_perfect_score_message():
    msg = get_perfect_score_message("Computer Networks")
    assert "Computer Networks" in msg
    assert "all questions correctly" in msg


def test_fallback_template_feedback():
    wrong_items = [
        {
            "topic": "Paging",
            "question": "What causes internal fragmentation?",
            "chosen_text": "Variable partitions",
            "correct_text": "Fixed page sizes",
            "explanation": "Pages are fixed size so the last page may not be full.",
        }
    ]
    fb = get_fallback_template_feedback("Virtual Memory", wrong_items)
    assert "Topic: Paging" in fb
    assert "Correct Answer: Fixed page sizes" in fb
    assert "Focus: Review Paging" in fb


# ── 2. Retry / Backoff Wrapper Tests ─────────────────────────

def test_retry_delay_parser():
    err1 = "429 ResourceExhausted: Please wait retryDelay '12.5s' before sending next request."
    assert parse_retry_delay(err1) == 12.5

    err2 = '{"error": {"code": 429, "message": "retry_delay: 20"}}'
    assert parse_retry_delay(err2) == 20.0

    err3 = "Unknown error format with no numbers"
    assert parse_retry_delay(err3) is None


def test_quota_exhausted_detection():
    err1 = "Quota exceeded for quota metric 'Queries' and limit 'Queries per day' of service"
    assert is_daily_or_billing_quota_exhausted(err1) is True

    err2 = "429 ResourceExhausted: rate limit exceeded per minute"
    assert is_daily_or_billing_quota_exhausted(err2) is False


def test_mock_429_then_success():
    """Simulate a worker task catching a 429 on the first call, sleeping, and succeeding on retry 2."""
    mock_db = MagicMock()
    mock_feedback = MagicMock()
    mock_feedback.status = "queued"
    mock_feedback.attempt_count = 0
    mock_feedback.ai_text = None

    mock_attempt = MagicMock()
    mock_attempt.score = 0.0
    mock_attempt.id = 101

    mock_quiz = MagicMock()
    mock_quiz.title = "Operating Systems"

    mock_q = MagicMock()
    mock_q.id = 1
    mock_q.question_text = "What is deadlock?"
    mock_q.topic = "Deadlock"
    mock_q.explanation = "Mutual exclusion, hold & wait, no preemption, circular wait."
    mock_q.marks = 1.0

    mock_opt1 = MagicMock(id=1, option_text="A condition", is_correct=True, distractor_note=None)
    mock_opt2 = MagicMock(id=2, option_text="A fast CPU", is_correct=False, distractor_note="CPU speed is hardware")

    mock_answer = MagicMock(attempt_id=101, question_id=1, selected_option_id=2)

    def query_router(model):
        m = MagicMock()
        if model.__name__ == "StudentFeedback":
            m.filter.return_value.first.return_value = mock_feedback
        elif model.__name__ == "StudentAttempt":
            m.filter.return_value.first.return_value = mock_attempt
        elif model.__name__ == "Quiz":
            m.filter.return_value.first.return_value = mock_quiz
        elif model.__name__ == "Question":
            m.filter.return_value.all.return_value = [mock_q]
        elif model.__name__ == "Option":
            m.filter.return_value.all.return_value = [mock_opt1, mock_opt2]
        elif model.__name__ == "AttemptAnswer":
            m.filter.return_value.all.return_value = [mock_answer]
        return m

    mock_db.query.side_effect = query_router

    # First call throws 429, second call returns success text
    call_counts = {"count": 0}

    def mock_llm_call(model_id, prompt, temperature=0.7):
        call_counts["count"] += 1
        if call_counts["count"] == 1:
            raise Exception("429 RESOURCE_EXHAUSTED: Rate limit exceeded. Please retry.")
        return "Overall: Good effort on this quiz.\nTopic: Deadlock\nYou assumed: CPU speed\nActually: Circular wait condition\nFocus: Review Deadlock."

    with patch("core.database.SyncSessionLocal", return_value=MagicMock(__enter__=lambda s: mock_db, __exit__=lambda s, *a: None)), \
         patch("services.ai_agents._call_llm", side_effect=mock_llm_call), \
         patch("time.sleep", return_value=None), \
         patch("workers.feedback_tasks._get_redis", return_value=None):

        from workers.feedback_tasks import generate_student_feedback
        generate_student_feedback(quiz_id=1, student_id=42, feedback_id=1)

    assert call_counts["count"] == 2
    assert mock_feedback.status == "ready"
    assert "Overall: Good effort" in mock_feedback.ai_text
    assert mock_feedback.error_msg is None


def test_mock_three_consecutive_429s():
    """Simulate 3 consecutive 429 errors resulting in fallback template assignment."""
    mock_db = MagicMock()
    mock_feedback = MagicMock()
    mock_feedback.status = "queued"
    mock_feedback.attempt_count = 0
    mock_feedback.ai_text = None

    mock_attempt = MagicMock()
    mock_attempt.score = 0.0
    mock_attempt.id = 102

    mock_quiz = MagicMock()
    mock_quiz.title = "Database Systems"

    mock_q = MagicMock()
    mock_q.id = 2
    mock_q.question_text = "What is 2PL?"
    mock_q.topic = "Transactions"
    mock_q.explanation = "Two phase locking ensures serializability."
    mock_q.marks = 1.0

    mock_opt1 = MagicMock(id=10, option_text="Concurrency protocol", is_correct=True, distractor_note=None)
    mock_opt2 = MagicMock(id=11, option_text="File format", is_correct=False, distractor_note="2PL is a protocol not format")

    mock_answer = MagicMock(attempt_id=102, question_id=2, selected_option_id=11)

    def query_router(model):
        m = MagicMock()
        if model.__name__ == "StudentFeedback":
            m.filter.return_value.first.return_value = mock_feedback
        elif model.__name__ == "StudentAttempt":
            m.filter.return_value.first.return_value = mock_attempt
        elif model.__name__ == "Quiz":
            m.filter.return_value.first.return_value = mock_quiz
        elif model.__name__ == "Question":
            m.filter.return_value.all.return_value = [mock_q]
        elif model.__name__ == "Option":
            m.filter.return_value.all.return_value = [mock_opt1, mock_opt2]
        elif model.__name__ == "AttemptAnswer":
            m.filter.return_value.all.return_value = [mock_answer]
        return m

    mock_db.query.side_effect = query_router

    def mock_always_429(model_id, prompt, temperature=0.7):
        raise Exception("429 RESOURCE_EXHAUSTED: Rate limit exceeded. retryDelay '5s'")

    with patch("core.database.SyncSessionLocal", return_value=MagicMock(__enter__=lambda s: mock_db, __exit__=lambda s, *a: None)), \
         patch("services.ai_agents._call_llm", side_effect=mock_always_429), \
         patch("time.sleep", return_value=None), \
         patch("workers.feedback_tasks._get_redis", return_value=None):

        from workers.feedback_tasks import generate_student_feedback
        generate_student_feedback(quiz_id=2, student_id=55, feedback_id=2)

    # Status must be "failed" with fallback template feedback stored
    assert mock_feedback.status == "failed"
    assert "Rate limit reached after 3 retries" in mock_feedback.error_msg
    assert mock_feedback.ai_text is not None
    assert "Topic: Transactions" in mock_feedback.ai_text
    assert "Correct Answer: Concurrency protocol" in mock_feedback.ai_text


if __name__ == "__main__":
    tests = [
        test_tone_bands,
        test_five_mistake_cap,
        test_missing_topic_and_fields_fallback,
        test_question_text_truncation,
        test_perfect_score_message,
        test_fallback_template_feedback,
        test_retry_delay_parser,
        test_quota_exhausted_detection,
        test_mock_429_then_success,
        test_mock_three_consecutive_429s,
    ]
    print(f"Running {len(tests)} tests...")
    passed = 0
    for t in tests:
        try:
            t()
            print(f"  [PASS] {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  [FAIL] {t.__name__}: {e}")
            import traceback
            traceback.print_exc()
    print(f"\nResult: {passed}/{len(tests)} tests passed.")
    if passed != len(tests):
        exit(1)

