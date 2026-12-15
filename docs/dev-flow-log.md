# Dev flow log

One line per delivered feature (lean-dev-flow retrospective): date, feature, wall time
and its parts (min:s, from session_stats.py), full test-suite runs, errors found late,
trial rules. Compare trends over several features, not one run against another.

| Date | Feature | Wall = model + tools + background + user | Agents | Full suite | Found late | Trial rules |
|---|---|---|---|---|---|---|
| 2026-12-16 | A key, cck restart, cck skill/mcp on\|off | 893:21 = 13:18 + 28:50 + 22:09 + 829:04 (whole session; lean-dev-flow 1.4.0 loaded, 1.16.0 followed by hand) | 9, 1.7 at once | 7, all in the foreground (~20 min) | escape sequences in names reached the terminal (review); state changing between the y and the restart (2 review + 2 fix rounds); CJK text cut by wrap (real dry-run); lane.sh merge said "conflict" for a missing git identity; a stale .pyc let a hand-made mutation pass | step 0 skeleton then 2 parallel lanes: worked, one import-line conflict |
| 2026-12-16 | Restart without tmux (cck claude wrapper; remote-control moved to a new tmux session) | 31:45 = 14:24 + 8:09 + 4:41 + 4:32 (from the design review on; lean-dev-flow 1.4.0 loaded, 1.17.0 followed by hand) | 4, 1.1 at once (design review, correctness + simplification in parallel, second review) | 3, all in the background (~3 min each) | design review: a moved remote-control would have no shell to type into and lose TMUX_PANE; review: a pending restart could bring back a claude the user quit, the alias would wrap remote-control too, the wrapper's own reason never reached cck; real claude e2e: an empty conversation cannot be --resumed (old bug, tmux path too); tmux socket path too long in the scratchpad; a pkill -f pattern matched its own shell; a failed commit (no git identity) skipped the test run chained after it | real throwaway claude under the wrapper as the end-to-end check: found the empty-conversation bug no stand-in could |
