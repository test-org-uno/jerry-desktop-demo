# Token Efficiency and Anti-Loop Rules

These rules are operational targets to ensure efficient and effective development.

## 1. Task Scope

* Work only on files relevant to the current task.
* Never perform a full repository audit unless explicitly requested.
* Inspect existing implementations before creating new ones.
* Do not duplicate existing functionality.
* Prefer targeted searches over reading entire files.

## 2. Token Budget

* Target a maximum of 50,000 input tokens per ordinary implementation task.
* Treat 100,000 input tokens as a hard investigation threshold.
* If approaching the threshold, stop exploration and report the situation.
* Never silently expand the task scope.
* Avoid repeatedly transmitting large file contents and previous tool outputs.
* Do not reread unchanged files without a specific reason.
* Keep progress reports concise.

## 3. Anti-Loop Protection

* Maximum 3 debugging attempts for one failure.
* Do not rerun an unchanged failing test.
* Identify the root cause before modifying code.
* Do not repeatedly rewrite the same test.
* Do not change tests merely to make implementation pass.
* Do not generate temporary debugging output without cleaning it up.
* After 3 unsuccessful attempts, STOP and report the blocker.

## 4. Testing Discipline

* Run relevant baseline tests once.
* Run targeted tests after implementation.
* Run broader tests only when justified.
* Separate mocked tests from real Windows integration tests.
* Never claim success without actual test output.

## 5. File Modification Discipline

* State which files you intend to modify.
* Keep changes minimal.
* Do not modify unrelated files.
* Inspect the diff after changes.
* Never overwrite existing project instructions.

## 6. Mandatory Completion Report
Every implementation task must conclude with:

* Objective
* Files inspected
* Files modified
* Tests executed
* Actual test results
* Known limitations
* Approximate token usage, if available
* Whether the task is VERIFIED, PARTIAL, BLOCKED, or UNKNOWN.

## 7. Stop Conditions
Immediately stop and ask for direction if:

* The task requires unrelated architectural changes.
* The same error persists after 3 attempts.
* The investigation is expanding beyond its original scope.
* The required behavior cannot be verified.

Do not continue working just to produce an answer.
