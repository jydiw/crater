# Key detection moves into crater

crater detects keys, and it is where the user confirms them by ear. The Detectors, the majority vote, the review aids and the benchmark were built in rille, a separate repo with its own database and review screen; they become a sub-package of crater, and the rille repo is archived. We chose this because crater is built for one person to use now. With two apps, every new file passed through two programs and two databases before it was done, and the import planned between them rested on a hash and a key format the two did not share. Keeping rille apart served people who want key detection without crater's library management, and nothing is being shipped to them yet.

The cost is real. crater takes on the audio-analysis packages it had kept out, and a research tool's churn now happens in the repo that owns a long-lived data file. Two rules limit that: a Key estimate stays in crater and only a Confirmed key is written to a file, as a logged change that can be reverted; and the benchmark is a development command, not part of the finished app.

rille's confirmed keys are carried over once, in a reviewed batch. Its Key estimates are left behind and worked out again. Its chord work and its planned research are not covered here; each gets its own decision.

## Considered Options

- **Two apps joined by an import** (the plan until now): rille detects and reviews, crater imports confirmed keys by content hash. Rejected because the only user works in both, so the split cost a second pass over every file to protect a standalone app nobody is waiting for.
- **Two repos, one screen**: rille stays live for experiments and crater copies in what wins. Rejected because the same code would be kept up in two places.
- **A standalone rille, never**: not chosen. It is later and unscheduled, and nothing is built for it now.
