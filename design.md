Design and build the complete frontend UI/UX for "IDEAL TRAINING", a prestigious college placement-screening and shortlisting platform. Use a refined dark-mode engineering aesthetic: deep slate surfaces (#0B0F17 canvas, #111827 cards with 1px subtle borders, #182234 elevated panels), one crisp accent color, semantic status badges (Qualified, Not Qualified, Locked, Active), Plus Jakarta Sans / Inter for UI text, and JetBrains Mono with tabular numerals for reg numbers, scores, ranks, timers, and code.

Build these screens and flows cleanly:
1. Auth Gateway (Login & Register):
   - Toggle between Login and Register.
   - Register form: Name, Reg No, Branch, Sec, Password (strictly 8 characters max validation + clear counter), Confirm Password. Include a live preview of the student's calculated academic year based on Reg No joining year and March-to-March academic year rules.
   - Login form: Name/Reg No and Password (supporting admin / admin123 and registered students).
2. Student Portal:
   - Strict access-gated view: only show active exams/rounds when permitted by the Admin, with clear status states when locked or awaiting access.
   - 3-Round Funnel Stepper: Round 1 (Easy) -> Round 2 (Medium) -> Round 3 (Hard) -> Full Training Selected, showing qualification cutoffs and attempt counts.
   - Exam Workspace: loads only after questions are fully prepared/allocated; includes timer, question view/code/answer area, and submission flow.
   - Analytics & Leaderboard View: shows only the logged-in student's own performance, scores, qualification status per round, and the live updating batch leaderboard.
3. Admin Portal:
   - CSV Roster Uploader (reg_no, name, branch, sec) with automatic March-to-March academic year calculation preview.
   - Student & Credentials/Account Manager (view/manage student accounts, passwords/resets, and round eligibility).
   - Subject Scraper & Question Pool Pre-Flight Bar: trigger/monitor scraping for a chosen subject and difficulty, verify questions are fully loaded, and ensure no two students in a test receive duplicate questions before launching.
   - Exam & Round Orchestrator: select subject, round (1 Easy, 2 Medium, 3 Hard), qualification mark, allowed attempts per round, and eligible/selected students (Round 1 -> Round 2 -> Round 3).
   - Post-Exam Analysis & Leaderboard: inspect attempted students' results, watch the leaderboard update after every exam, and download a CSV report of the analysis.