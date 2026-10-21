# Detailed Prototype Demonstration & Algorithms

## 1. System Specifications (Tech Stack & Architecture)
*This section defines exactly what powers your prototype.*

**Frontend (Client Side):**
*   **Framework:** React.js (built with Vite)
*   **Routing:** React Router
*   **Deployment:** Vercel

**Backend (Server Side):**
*   **Framework:** FastAPI (Python 3.11)
*   **Task Queue:** Celery with Redis (for async background processing)
*   **Database (Relational):** PostgreSQL (Neon DB) accessed via SQLAlchemy ORM
*   **Database (Vector):** Qdrant (for RAG document embeddings)
*   **Deployment:** Dockerized container on Hugging Face Spaces

**AI & Machine Learning APIs:**
*   **Quiz Generation:** Cohere API (Embeddings for RAG + Command-R model)
*   **Personalized Feedback:** Google Gemini 2.5 Flash API

---

## 2. Core Algorithms & Logic Flow

### Algorithm 1: RAG-based AI Quiz Generation (The Core Engine)
*How the system turns uploaded PDFs into verified quiz questions.*

1.  **Input Phase:** Faculty selects Topic, Bloom’s Taxonomy level, Difficulty, Question Type, and Number of Variants.
2.  **Context Retrieval (RAG):**
    *   System queries the Qdrant Vector Database to retrieve the top $K$ most semantically relevant text chunks from the uploaded course materials.
3.  **Generation Phase (Agent 1):**
    *   The Generator LLM takes the retrieved context and parameters to generate a raw bank of $N$ questions.
4.  **Evaluation Phase (Agent 2):**
    *   The Evaluator LLM critically reviews the raw questions against the source material to ensure factual accuracy and absence of hallucinations. Invalid questions are discarded.
5.  **Variant Shuffling:**
    *   The validated question bank is shuffled into distinct, non-overlapping variants to prevent student cheating.
6.  **Storage:** Saved to PostgreSQL (and optionally MinIO) as a Draft.

### Algorithm 2: Automated Personalized Student Feedback
*How the system acts as a virtual teaching assistant.*

1.  **Trigger:** Faculty clicks "Generate Feedback" for a batch of students who have completed a quiz.
2.  **Data Aggregation:** The Celery background worker fetches the student's selected answers, the correct answers, and the question text from PostgreSQL.
3.  **AI Analysis (Gemini 2.5 Flash):**
    *   The LLM analyzes *why* the student got specific questions wrong.
    *   It generates a personalized, constructive feedback paragraph highlighting strengths and areas for improvement.
4.  **Human-in-the-Loop Review:** 
    *   Feedback is marked as `pending`.
    *   Faculty reviews the AI's suggestions in the Dashboard UI. They can Edit, Approve, or Remove the feedback.
5.  **Delivery:** Once approved, the feedback appears on the student's dashboard with an "Unread" notification badge.

---

## 3. Detailed Prototype Demonstration (Walkthrough)

*When demonstrating the project, follow this exact step-by-step user journey to show off all features:*

### Phase A: Faculty Persona (The Instructor)
1.  **Authentication:** Log in as a Faculty member.
2.  **Subject Management:** Create a new subject (e.g., "Advanced Algorithms").
3.  **Bulk Enrollment:** Upload a CSV file to instantly enroll 5-10 test students into the subject. Show how the system handles it instantly.
4.  **Knowledge Base:** Upload a PDF document (e.g., a chapter on Sorting Algorithms). Explain that this is chunked and sent to the Vector Database.
5.  **Quiz Creation:** 
    *   Click "Generate AI Quiz".
    *   Select parameters (e.g., Bloom's Level: Analyze, Difficulty: Hard).
    *   Wait for the background worker to finish and click **Publish**.
6.  **Monitoring:** Go to "View Results" to see the live leaderboard of students.

### Phase B: Student Persona (The Learner)
1.  **Authentication:** Log in using one of the student accounts from the CSV upload (default password: `student123`).
2.  **Dashboard:** Show the pending quiz under "My Subjects".
3.  **Taking the Quiz:** Take the quiz, purposefully getting a few questions wrong to demonstrate the feedback engine. Submit the quiz and see the auto-graded score.

### Phase C: The AI Feedback Loop (The Highlight)
1.  **Switch back to Faculty:** Go to the Quiz Results page.
2.  **Generate Feedback:** Click the button to generate AI feedback for the student who just finished.
3.  **Review Panel:** Show the Review Panel where the AI's text is displayed. Edit one word to prove faculty has final control, then click **Approve**.
4.  **Switch back to Student:** Show the red notification badge appearing. Open the feedback to read the personalized AI advice.

---

## 4. Key Selling Points to Highlight to Evaluators
*   **Asynchronous Architecture:** Explain that heavy AI tasks run in the background via Celery/Redis so the UI never freezes.
*   **Hallucination Prevention:** Emphasize the "Evaluator Agent" algorithm which double-checks the AI's work against the actual textbook/PDF.
*   **Human-in-the-Loop:** Point out that AI feedback isn't sent blindly to students; faculty must approve it, ensuring academic safety.
*   **Scalability:** Mention that the Docker + Hugging Face + Vercel deployment mimics a real-world microservices architecture.
