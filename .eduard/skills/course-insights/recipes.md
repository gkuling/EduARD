# Course insights recipes

Worked recipes for `/course-insights` (SKILL.md step 3). Each is a short numbered procedure naming its endpoints (all GET, all on the instructor analytics surface of `docs/canvas-playbook.md`, rules 2b and 7b), the derived table's columns, the caveat sentence the report carries, and the cleanup step. Adapt a recipe for a near-neighbour question by combining steps; `canvas.py` refuses anything off the surface. In every path, `:cid` is `canvas.course_id()`, the course in the connection settings.

## Running a recipe (rules R1 to R8, shared by every recipe)

**R1. The run folder.** Once per conversation, `python3 .eduard/tools/canvas.py run-folder` prints `run_folder` (the system's per-user temporary folder's `eduard/course-insights`, or the session scratchpad's when `CA_SCRATCH` names one; never inside the repo, which `canvas.py` refuses) and `tools` (this repo's `.eduard/tools`, as an absolute path). The analysis script is `<run_folder>/<slug>.py`.

**R2. The script's shape.** Fetch, derive in memory, write one table (recipe 5's listing-only run, step 1, and SKILL.md step 1's auth check are the two runs that write none), print one summary, and always delete raw data:

```python
"""Week 3 check-in survey: reported study hours, class-level summary."""
from __future__ import annotations

import json
import statistics
import sys

sys.path.insert(0, r'<tools, from run-folder>')
import canvas  # noqa: E402


def main() -> dict:
    cid = canvas.course_id()
    quiz = next(q for q in canvas.get(f'/courses/{cid}/quizzes', {'search_term': 'week 3 check-in'})
                if q['quiz_type'] in ('survey', 'graded_survey'))
    ...
    table = canvas.write_table(slug='week-3-check-in', what='Week 3 check-in survey, answers per question',
                               columns=['position', 'question', 'kind', 'statistic', 'value', 'percent', 'answered'],
                               rows=rows)
    return {'table': table, 'roster': roster_n, 'completed': completed_n, 'not_plain_numbers': odd_n}


try:
    print(json.dumps(main()))
except canvas.CanvasError as e:
    sys.exit(f'stopped: {e}')
finally:
    canvas.delete_raw()
```

Every script must run on the Python a Mac includes (3.9): keep the `from __future__ import annotations` line, and use no `match` statements and no library call newer than 3.9. Recipe 4 step 5 writes the rank correlation out for this reason.

Hold responses in memory. `canvas.save_raw(name, data)` exists only for a response a second run in the same turn must re-read; whatever it writes, `delete_raw()` removes.

**R3. The command.** From the repo root; `canvas.py` reads the Canvas address and course from `state/auth.json` and the access key from the operating system's secure storage itself (playbook rule 3), so the line is the same in zsh, Git Bash and PowerShell (`python3` is the interpreter `state/auth.json` records as `python`):

```
python3 "<run_folder>/<slug>.py"
```

**R4. What the script prints.** One JSON object: the counts behind the finding (roster, answered, assessed), the headline numbers, and the table's path. Never raw responses on stdout, and never names or typed answers, with one exception: recipe 1's typed answers when the instructor asked about them (I7). Names for a flag list are read from the table. Recipe 5's listing-only run prints the quiz list it read (title, type, published or not, due date, anonymous or not) instead of counts and a table path.

**R5. Two kinds of table, and only two.** Every table is written with `canvas.write_table`, which puts it at `insights/<date>-<slug>.csv` (folder `chmod 700`, file `chmod 600`, never overwriting an earlier table), with a first line `# README: <what it is>. Computed <date and time> from course <id>.`

- **Aggregate**: no names, no Canvas numbers for people. A group of fewer than 5 students gets `too few to compare` in its note and no statistics.
- **Flag**: one row per named student, `name` first (Canvas's `sortable_name`, "Surname, Given"), then one evidence column per condition holding the exact value and its reference ("5/10 (class median 7)"), rows alphabetical by surname, never ranked by severity. Written with `flags=True`, which adds "For your follow-up; this is a flag, not a judgment." to the README line.

A student-by-question matrix is never kept: it lives only in the script's memory.

**R6. Anonymous surveys stay anonymous.** When the quiz listing shows `anonymous_submissions: true`, the instructor chose not to see who said what. Use the class-level counts from the quiz statistics only; never join it to anything, never flag from it, and say so in one plain sentence.

**R7. Numbers.** Always with n. Medians and quartiles lead for skewed measures such as hours; percentages as whole numbers; a link between two measures in words first (recipe 4, step 5). A run that stopped partway reports nothing.

**R8. Cleanup, the same turn, even after a failure.** The script's `finally` has already run `canvas.delete_raw()`. Then remove the run folder, script included, and confirm:

```
python3 -c "import shutil, os, sys; p = sys.argv[1]; shutil.rmtree(p, ignore_errors=True); print('clean' if not os.path.exists(p) else 'NOT CLEAN')" "<run_folder>"
```

(One Python line rather than `rm -rf`, so it is the same in zsh, Git Bash and PowerShell.)

The table in `insights/` is the only thing that remains.

## Recipe 1: Survey quiz responses

For "how much study time are students reporting", "how prepared did the class say it felt", "how hard did they find week 3".

1. **Find the survey.** `GET /courses/:cid/quizzes` with `search_term=<words from its title>`. Keep `quiz_type` `survey` or `graded_survey` (a graded quiz with a self-report question works the same way). Several plausible matches: the skill's one clarifying question, listing each by title and due date. Note `anonymous_submissions` (R6) and `assignment_id`.
2. **Read what was asked.** `GET /courses/:cid/quizzes/:qid/questions` → per question `id`, `position`, `question_type`, `question_text` (strip the HTML; the table's label is at most 12 words), `answers` [`id`, `text`]. The answers' order is the scale's order for a rating question.
3. **Who took it.** `GET /courses/:cid/quizzes/:qid/submissions` with `include[]=user` → `quiz_submissions` [`id`, `user_id`, `workflow_state`, `finished_at`]. Keep `complete` and `pending_review` (a survey with a typed answer waits in `pending_review`). The denominator is the roster, recipe 2 step 1.
4. **What each said.** For each kept submission, `GET /quiz_submissions/:sid/questions` → `quiz_submission_questions` [`id`, `answer`]. Do this in the same script as step 3: `canvas.py` answers only for a submission id that step 3's listing returned in that run, because this path names no course. Check the first response before looping: if its answers are all empty or Canvas refuses, switch. For a quiz with an `assignment_id`, use `GET /courses/:cid/assignments/:aid/submissions` with `include[]=submission_history` and read each student's latest history entry's `submission_data` (one entry per question, with its `question_id` and the answer given). For an ungraded survey, fall back to the class-level counts in `GET /courses/:cid/quizzes/:qid/statistics` (each question's `answers[].responses`) and say individual answers were not available. An anonymous survey (R6) goes straight to statistics.
   Decoding: a choice question (`multiple_choice_question`, `true_false_question`) gives an answer id, mapped to its text from step 2; `multiple_answers_question` gives each chosen id; `numerical_question` gives the number; `short_answer_question` and `essay_question` give typed text, which is counted and otherwise dropped unless the instructor asked about the written answers (I7). Any other type is recorded as answered.
   Typed numbers, conservative default: only an answer that is one plain number counts ("10", "10.5"). Anything else ("8-10", "a lot") is counted as "not a plain number" and reported as such, never guessed.
5. **Summarise.** Choice: count and percent of those who answered, per option. Number: median, lower and upper quartile, lowest, highest, mean. Typed text: how many answered; when the instructor asked about the written answers, the script prints them (R4's exception) and the report summarises themes with counts, never quoting more than 25 words and never beside a name.

**Table (aggregate):** `position, question, kind, statistic, value, percent, answered`. `kind` is `choice`, `number` or `text`. Choices: one row per option (`statistic` the option, `value` its count). Numbers: one row per statistic (median, lower quartile, upper quartile, lowest, highest, mean). Text: one row (`statistic` "answered").

**Caveat:** "These are self-reported answers from the <n> of <roster> students who completed the survey; students who skip a survey may differ from those who answer it."

**Cleanup:** R8.

## Recipe 2: Who has not attempted

For "who hasn't taken the readiness quiz", "who still hasn't submitted the week 2 assignment".

1. **The class list.** `GET /courses/:cid/users` with `enrollment_type[]=student` and `enrollment_state[]=active` → `id`, `name`, `sortable_name`. Drop the Student View test student ("Test Student") if it appears.
2. **The attempts.** A quiz: `GET /courses/:cid/quizzes/:qid/submissions`; `complete` or `pending_review` is attempted, `untaken` is started but not submitted. An assignment: `GET /courses/:cid/assignments/:aid/submissions` → `user_id`, `workflow_state`, `submitted_at`, `excused`; a `submitted_at` means attempted, `excused: true` means excused (left off the list, counted in the basis).
3. **The difference.** Everyone on the class list with no attempt, or a started one, is a row.

Conservative default: when the due date has not passed, the report leads with it ("it isn't due until Friday"), since no attempt yet is normal.

**Table (flag):** `name, status, item, due, checked`. `status` is "no attempt recorded" or "started, not submitted"; `item` the quiz or assignment title; `due` as Canvas holds it, or "no due date"; `checked` the time of the run.

**Caveat:** "This compares the current class list with the attempts Canvas records as of <time>; students with an extension, a late enrollment or an arrangement made outside Canvas will still appear."

**Cleanup:** R8.

## Recipe 3: Most-missed questions

For "which questions did the class miss most", "how did the readiness quiz go, question by question".

1. **The quiz.** As recipe 1 step 1, but a graded quiz (a survey has no right answers).
2. **The statistics.** `GET /courses/:cid/quizzes/:qid/statistics` → `quiz_statistics[0]`: `submission_statistics.unique_count` (students included), and for each entry of `question_statistics`: `position`, `question_text`, `question_type`, `answered_student_count`, `correct_student_count`, `answers` [`text`, `correct`, `responses`], `point_biserials` [`correct`, `point_biserial`]. `canvas.py` has already dropped the names behind each answer; ignore `user_ids` as well, since the table is aggregate. Skip essay and file-upload questions (they are marked by hand) and say how many were skipped.
3. **Per question.** Correct percent = `correct_student_count` / `answered_student_count`. The most-chosen wrong answer and the percent who chose it. Discrimination = the `point_biserial` of the correct answer: how well the question separates stronger from weaker scorers overall. Below 0.2 is weak; below zero means stronger students chose a wrong answer more often, which is worth a look for a key error.
4. **Rank** by correct percent, lowest first.

**Table (aggregate):** `rank, position, question, answered, correct_percent, most_chosen_wrong_answer, chose_it_percent, discrimination`.

**Caveat:** "Canvas computes these from each student's latest attempt; with <n> students one answer moves a question's percentage by about <100 / n> points, and a question fewer students answered (drawn at random from a bank) rests on less." Worked arithmetic: 120 students, 100 / 120 = 0.8, so "about 1 point".

**Cleanup:** R8.

## Recipe 4: Self-report versus performance

For "do students who say they prepared more score better", "does reported study time relate to the quiz".

1. **The self-report.** Recipe 1 steps 1 to 4 for the survey, keeping one value per student for the chosen question, in memory: a number, or for a rating question the option's rank (1 for the first option in step 2's order). An anonymous survey (R6): stop, say this comparison is not possible because the survey is anonymous, and offer recipe 1's class-level picture.
2. **The paired graded quiz.** The one the instructor names, else the course's pairing (the readiness quiz of the same week; unsure means the one clarifying question). Its assignment is the quiz's `assignment_id` from the listing, else the assignment with the same title (`GET /courses/:cid/assignments` with `search_term=`).
3. **Scores.** `GET /courses/:cid/assignments/:aid/submissions` → `user_id`, `score`, `workflow_state`, `excused`. Keep `graded`, not excused, score present. Points possible from the assignment.
4. **Join** by `user_id`. n is the students with both. Fewer than 20: report the counts, say that is too few students to say anything about a link, and stop there.
5. **The link.** Spearman rank correlation, written out in the script because the Python a Mac includes (3.9) has no `statistics.correlation`. Rank each list, giving tied values their average rank, then take the Pearson correlation of the two rank lists. This is the same number `statistics.correlation(x, y, method='ranked')` gives on Python 3.12 or later. If every student gave the same answer or got the same score, `spearman` returns None: there is no link to measure, so say so in one plain sentence and go on to step 6.
   ```python
   def ranks(values: list[float]) -> list[float]:
       order = sorted(range(len(values)), key=lambda i: values[i])
       out = [0.0] * len(values)
       start = 0
       while start < len(order):
           end = start
           while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
               end += 1
           for k in range(start, end + 1):
               out[order[k]] = (start + end) / 2 + 1
           start = end + 1
       return out


   def spearman(x: list[float], y: list[float]) -> float | None:
       rx, ry = ranks(x), ranks(y)
       mx, my = statistics.fmean(rx), statistics.fmean(ry)
       sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
       sxx = sum((a - mx) ** 2 for a in rx)
       syy = sum((b - my) ** 2 for b in ry)
       if sxx == 0 or syy == 0:
           return None
       return sxy / (sxx * syy) ** 0.5
   ```
   In words, by size: below 0.1 "no clear link", 0.1 to 0.3 "a weak link", 0.3 to 0.5 "a modest link", above 0.5 "a strong link", with its direction. Worked example: 0.31 across 118 students is "a modest link: students who reported more preparation scored a little higher".
6. **Per level.** For each self-report level (or, for a number, each quarter of the class by that number): students, median score, mean score, lowest, highest; fewer than 5 students gets "too few to compare" (R5).

**Table (aggregate):** `self_report, students, median_score, mean_score, lowest, highest, note`. The README line carries the link and its basis, e.g. `what='Week 3 check-in preparation against Readiness Quiz 3 score, rank correlation 0.31 across 118 students'`.

**Caveat:** "Self-report is noisy, this is one survey and one quiz, and <n> students answered both; the link describes the class as a whole, says nothing about any one student, and does not show that one causes the other."

**Cleanup:** R8.

## Recipe 5: Early-support flags

For "who might need some support", "flag anyone who is below the median and said they felt unprepared", "early alert".

1. **Agree the definition first, in the conversation, before any student's data is fetched.** Each condition is one measure from one named quiz or survey question with one threshold ("below the class median on Readiness Quiz 3"; "chose Not very prepared or Not at all prepared on the week 4 check-in"). So that the definition can name real quizzes, one listing-only run may come first: `GET /courses/:cid/quizzes` in the R2 shape. It prints each quiz's `title`, `quiz_type`, `published`, `due_at` and `anonymous_submissions`, requests no submission, score, answer or class list, and writes no table; then R8. An open request that names no measure ("who might need some support", "who might need a check-in", "early alert") gets this default proposal, built from that listing: below the class median on each of the two most recent published graded quizzes (`quiz_type` `assignment`) whose due date has passed, each named by title; only students who meet both. Said plainly: "I'd suggest looking for students below the class median on both Readiness Quiz 3 and Readiness Quiz 4, the two most recent quizzes whose due dates have passed. Is that right, or would you like to change or add a measure, such as how prepared students said they felt on a check-in survey?" If there are fewer than two such quizzes, say so and ask which measures to use. Restate the whole definition in one sentence and wait for a yes. Conservative defaults: a student is flagged only when every condition holds; "below the median" means strictly below, the median taken over students with a score; a student missing any measure is not flagged but counted as not assessed, and offered as a separate recipe 2 list. Never a weighted score, a risk rank or any composite number.
2. **Fetch each measure.** Scores as recipe 4 steps 2 and 3; survey answers as recipe 1 steps 1 to 4 (never from an anonymous survey, R6); names from recipe 2 step 1.
3. **Evaluate** each assessed student against every condition; keep those who meet all of them.

**Table (flag):** `name`, then one column per condition named after it (`readiness_quiz_3`, `week_4_preparation`) holding the exact value and its reference ("5/10 (class median 7)", "Not very prepared"), then `conditions_met` ("3 of 3").

**Report order:** the count; the names with their evidence (in the reply when there are 10 or fewer, otherwise the count and the table); the follow-up line; the basis (class list, assessed, not assessed).

**Caveat:** "A flag marks where to look, not a conclusion: these measures miss students whose difficulty does not show in them and include some who are doing fine."

**Cleanup:** R8.
