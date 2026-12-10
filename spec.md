Build the complete Python backend and PostgreSQL persistence layer for "IDEAL TRAINING" using FastAPI (or Flask) and PostgreSQL, wired to the frontend and storing every exam, attempt, score, and student record permanently in PostgreSQL.

Implement all of these exact rules and endpoints:
1. Database Schema (PostgreSQL):
   - Store users (admin + students with reg_no, name, branch, sec, joining_year, calculated_year, password, is_registered, current_unlocked_round), questions (subject, difficulty, title, statement, test_cases, source_url, is_ready), exams (title, subject, round_number, qualification_mark, max_attempts, is_active, questions_ready), exam_student_access (exam_id, student_id, assigned_question_ids, attempts_used, best_score, is_qualified, is_allowed), exam_submissions (attempt history with scores, answers/code, qualification result, and timestamp), and leaderboard snapshots/rankings.
2. March-to-March Academic Year Calculation:
   - Extract joining year from reg_no (e.g., first 2 digits like "24" -> 2024, with safe fallback/validation).
   - Use current date (year and month) where the academic year runs March to March: if current_month >= 3, academic_year_start = current_year; if current_month < 3, academic_year_start = current_year - 1. Compute study year as (academic_year_start - joining_year) + 1 (clamped to 1..4 or marked graduated/invalid if out of range) both on CSV import and during student registration.
3. Auth & Admin Seed:
   - Seed default admin credentials: name = "admin", password = "admin123".
   - Student registration validates Name, Reg No, Branch, Sec, Password (max 8 characters), and Confirm Password against the roster/rules, then saves to PostgreSQL.
4. Subject Web Scraper & Unique Question Allocation:
   - Write a Python scraper module that fetches coding/technical problems for the selected subject and round difficulty (Round 1 = Easy, Round 2 = Medium, Round 3 = Hard) with polite pacing, deduplication, and PostgreSQL storage.
   - Before a test starts/loads for students, ensure questions are fully loaded and marked ready, and allocate disjoint/unique questions across students in that test session so no two students get the same question.
5. Multi-Round Funnel, Attempts, Leaderboard & Downloadable Report:
   - Enforce progression: Round 1 (Easy) -> qualify via admin's qualification_mark -> eligible for Round 2 (Medium) -> qualify -> eligible for Round 3 (Hard) -> qualify -> Full Training status.
   - Respect admin-configured max_attempts per round and explicit student test access/selection.
   - On every submission/exam completion, persist full records in PostgreSQL, recalculate qualification status and the live leaderboard, and provide an endpoint to download the post-test analysis report as CSV.