# Dev flow log

One line per delivered feature (lean-dev-flow retrospective): date, feature, wall time
and its parts (min:s, from session_stats.py), full test-suite runs, errors found late,
trial rules. Compare trends over several features, not one run against another.

| Date | Feature | Wall = model + tools + background + user | Agents | Full suite | Found late | Trial rules |
|---|---|---|---|---|---|---|
| 2026-12-16 | A key, cck restart, cck skill/mcp on\|off | 893:21 = 13:18 + 28:50 + 22:09 + 829:04 (whole session; lean-dev-flow 1.4.0 loaded, 1.16.0 followed by hand) | 9, 1.7 at once | 7, all in the foreground (~20 min) | escape sequences in names reached the terminal (review); state changing between the y and the restart (2 review + 2 fix rounds); CJK text cut by wrap (real dry-run); lane.sh merge said "conflict" for a missing git identity; a stale .pyc let a hand-made mutation pass | step 0 skeleton then 2 parallel lanes: worked, one import-line conflict |
