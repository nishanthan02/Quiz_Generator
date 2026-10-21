# workers/feedback_tasks.py
import time
import random
import logging
from datetime import datetime
from typing import Optional

from core.celery_app import celery_app
from core.config import settings

logger = logging.getLogger(__name__)

_redis_client = None


def _get_redis():
    global _redis_client
    if _redis_client is None:
        try:
            import redis
            _redis_client = redis.from_url(settings.redis_url, decode_responses=True)
        except Exception as e:
            logger.debug("Redis client init failed: %s", e)
            _redis_client = None
    return _redis_client


@celery_app.task(bind=True, queue="feedback")
def generate_student_feedback(self, quiz_id: int, student_id: int, feedback_id: int):
    from core.models import StudentFeedback, StudentAttempt, AttemptAnswer, Question, Option, Quiz
    from core.database import SyncSessionLocal
    from services.feedback_service import (
        build_feedback_prompt,
        get_perfect_score_message,
        get_fallback_template_feedback,
        parse_retry_delay,
        is_daily_or_billing_quota_exhausted,
    )
    from services.ai_agents import _call_llm

    Session = SyncSessionLocal

    with Session() as db:
        feedback = db.query(StudentFeedback).filter(StudentFeedback.id == feedback_id).first()
        if not feedback:
            logger.warning("Feedback record %s not found. Aborting.", feedback_id)
            return

        # ── Idempotency Check ────────────────────────────────
        # Skip if feedback is already done for this quiz attempt to avoid double-spending quota
        if feedback.status in ("ready", "approved") and feedback.ai_text:
            logger.info("Feedback for student %s on quiz %s already done (status=%s). Skipping.", student_id, quiz_id, feedback.status)
            return

        attempt = db.query(StudentAttempt).filter(
            StudentAttempt.student_id == student_id,
            StudentAttempt.quiz_id == quiz_id
        ).first()

        if not attempt:
            _mark_failed(db, feedback_id, "NoAttemptError: Student has not attempted this quiz yet.")
            return

        # Mark in-progress
        feedback.status = "processing"
        feedback.attempt_count = (feedback.attempt_count or 0) + 1
        db.commit()

        try:
            quiz = db.query(Quiz).filter(Quiz.id == quiz_id).first()
            questions = db.query(Question).filter(Question.quiz_id == quiz_id).all()

            question_map = {}
            for q in questions:
                options = db.query(Option).filter(Option.question_id == q.id).all()
                correct_opt = next((o for o in options if o.is_correct), None)
                opts_dict = {}
                notes_dict = {}
                for o in options:
                    opts_dict[o.id] = _sanitize(o.option_text)
                    if o.distractor_note:
                        notes_dict[o.id] = _sanitize(o.distractor_note)

                question_map[q.id] = {
                    "text": _sanitize(q.question_text),
                    "topic": _sanitize(q.topic) if q.topic else None,
                    "explanation": _sanitize(q.explanation) if q.explanation else None,
                    "correct_text": _sanitize(correct_opt.option_text) if correct_opt else "N/A",
                    "options": opts_dict,
                    "notes": notes_dict,
                    "marks": q.marks or 1.0,
                }

            answers = db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id == attempt.id).all()
            total_marks = sum(q["marks"] for q in question_map.values())
            score = attempt.score or 0.0

            wrong_items = []
            for ans in answers:
                q_data = question_map.get(ans.question_id)
                if not q_data:
                    continue
                chosen_text = q_data["options"].get(ans.selected_option_id, "No answer") if ans.selected_option_id else "No answer"
                if chosen_text != q_data["correct_text"]:
                    distractor_note = q_data["notes"].get(ans.selected_option_id) if ans.selected_option_id else None
                    wrong_items.append({
                        "topic": q_data["topic"],
                        "question": q_data["text"],
                        "chosen_text": chosen_text,
                        "correct_text": q_data["correct_text"],
                        "distractor_note": distractor_note,
                        "explanation": q_data["explanation"],
                    })

            # ── Perfect Score Bypass ─────────────────────────
            # If the score is perfect, skip the LLM call entirely and return a fixed message
            if not wrong_items or (total_marks > 0 and score >= total_marks):
                feedback.ai_text = get_perfect_score_message(_sanitize(quiz.title if quiz else "Quiz"))
                feedback.status = "ready"
                feedback.error_msg = None
                db.commit()
                logger.info("Student %s scored 100%%. Assigned perfect score message without LLM call.", student_id)
                return

            # Build prompt
            prompt = build_feedback_prompt(
                title=_sanitize(quiz.title if quiz else "Quiz"),
                score=score,
                total_marks=total_marks,
                wrong_items=wrong_items
            )

            # ── Queue Throttling & Rate-Limit Backoff ─────────
            r = _get_redis()

            # Check if daily or billing quota is already marked exhausted
            if r and r.get("feedback:quota_exhausted"):
                logger.warning("Feedback queue paused due to exhausted daily/billing quota. Assigning fallback.")
                fallback_text = get_fallback_template_feedback(_sanitize(quiz.title if quiz else "Quiz"), wrong_items)
                feedback.ai_text = fallback_text
                feedback.status = "failed"
                feedback.error_msg = "Daily API quota exhausted. Provided offline template guidance."
                db.commit()
                return

            # Check if queue is temporarily paused
            if r:
                pause_until = r.get("feedback:pause_until")
                if pause_until:
                    try:
                        wait_sec = float(pause_until) - time.time()
                        if wait_sec > 0:
                            logger.info("Queue paused for rate-limit. Waiting %.1fs...", wait_sec)
                            time.sleep(min(wait_sec, 60.0))
                    except (ValueError, TypeError):
                        pass

            # Inter-call delay to throttle requests (2-4 seconds)
            call_delay = getattr(settings, "feedback_call_delay_seconds", 2.5)
            time.sleep(call_delay + random.uniform(0.1, 0.4))

            # Retry loop for Gemini 429
            max_retries = 3
            ai_text = None

            for retry_i in range(max_retries):
                try:
                    # Temperature 0.3 for focused, concise feedback
                    ai_text = _call_llm("gemini-2.5-flash", prompt, temperature=0.3).strip()
                    break
                except Exception as call_err:
                    err_str = str(call_err)
                    is_429 = "429" in err_str or "RESOURCE_EXHAUSTED" in err_str or "ResourceExhausted" in err_str

                    if is_429:
                        timestamp_str = datetime.utcnow().isoformat()
                        logger.warning(
                            "429 RESOURCE_EXHAUSTED [timestamp=%s, student_id=%s, attempt=%s, retry=%s]: %s",
                            timestamp_str, student_id, feedback.attempt_count, retry_i + 1, err_str[:200]
                        )

                        # Check if daily or billing quota is exhausted
                        if is_daily_or_billing_quota_exhausted(err_str):
                            logger.error("Daily or billing quota exhausted for Gemini. Halting queue.")
                            if r:
                                r.set("feedback:quota_exhausted", "1", ex=3600)  # cache for 1 hr
                            fallback_text = get_fallback_template_feedback(_sanitize(quiz.title if quiz else "Quiz"), wrong_items)
                            feedback.ai_text = fallback_text
                            feedback.status = "failed"
                            feedback.error_msg = "Daily API quota exhausted. Provided offline template guidance."
                            db.commit()
                            return

                        # Transient per-minute rate limit: back off and pause whole queue
                        server_delay = parse_retry_delay(err_str)
                        if server_delay:
                            backoff_seconds = server_delay + random.uniform(0.5, 2.0)
                        else:
                            # 10-15s doubling each retry with small random jitter
                            backoff_seconds = (10.0 * (2 ** retry_i)) + random.uniform(1.0, 3.0)

                        if r:
                            r.set("feedback:pause_until", str(time.time() + backoff_seconds), ex=120)

                        logger.info("Pausing feedback queue for %.1fs before retry %s/%s", backoff_seconds, retry_i + 1, max_retries)
                        time.sleep(backoff_seconds)
                    else:
                        logger.warning("Error during LLM feedback call (attempt %s/%s): %s", retry_i + 1, max_retries, err_str[:200])
                        time.sleep(2.0)

            if ai_text:
                feedback.ai_text = ai_text
                feedback.status = "ready"
                feedback.error_msg = None
                db.commit()
                logger.info("Feedback successfully generated for student %s [quiz=%s].", student_id, quiz_id)
            else:
                # ── Fallback Template Feedback ───────────────────────
                # When all retries fail, store a template feedback so student still sees useful review info
                fallback_text = get_fallback_template_feedback(_sanitize(quiz.title if quiz else "Quiz"), wrong_items)
                feedback.ai_text = fallback_text
                feedback.status = "failed"
                feedback.error_msg = "Rate limit reached after 3 retries. Stored offline concept review."
                db.commit()
                logger.warning("Stored offline fallback template feedback for student %s after exhausted retries.", student_id)

        except Exception as e:
            safe_error = f"{type(e).__name__}: {str(e)[:300]}"
            logger.warning("Feedback generation failed [quiz=%s student=%s feedback=%s]: %s", quiz_id, student_id, feedback_id, safe_error)
            _mark_failed(db, feedback_id, safe_error)


def _mark_failed(db, feedback_id: int, error: str):
    from core.models import StudentFeedback
    fb = db.query(StudentFeedback).filter(StudentFeedback.id == feedback_id).first()
    if fb:
        fb.status = "failed"
        fb.error_msg = error
        db.commit()


def _sanitize(text: Optional[str]) -> str:
    if not text:
        return ""
    return "".join(ch for ch in str(text) if ch.isprintable() or ch in ("\n", "\t"))
