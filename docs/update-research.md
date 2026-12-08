# "Update your research" — the standing recipe

When the user says **"update your research"** (or "refresh the research", "what's new"), run every step below, in order, and end with the **Coverage report**. Do not skip a step silently: a skipped step goes in the report as SKIPPED with the reason. Nothing is drafted or sent by this recipe; options come out the far end (step 7).

Last full run: 2026-12-07 (data/sessions/2026-12-07-research-refresh.md), #7564.

## Inputs that define "everything the user cares about"
1. `docs/issues-list.md` (LOCAL ONLY, gitignored, regenerate if missing) — the user's issues, built from his past letters, session notes, ROADMAP, memory and git history (first built 2026-11-30). **Maintain it:** at the end of every run add new topics from letters/asks/research requests since the last run; ask the user for additions about once a month.
2. The letters DB (`data/resist.db`, table `letters`) — status is the truth; letter-file `Status:` lines go stale.
3. anything the user asked the bot to research or track that is missing from the list (check `git log`, `ROADMAP.md`, `data/sessions/`, memory). Add it to the list.

## Steps
Fan steps 2-5 out to **Sonnet helpers in parallel** (pass `model: sonnet` on each Agent call; research only, no repo writes, each writes a file in the scratchpad and returns a <=15 line summary). Opus/Fable for the synthesis in step 7.

1. **Baseline** — read the latest `data/sessions/*.md`, `ROADMAP.md`, `docs/issues-list.md`; `python -m src.tracker check` (open asks, replies). Note the date of the last run: "news since" starts there.
2. **Votes + attendance** — `python -m src.rep_record refresh` (Senate, House, Oregon votes, statements, bills). Then query `voting_records` for each rep since the last run: every vote on a watchlist bill, and the count of `Not Voting` (attendance). Report the latest vote date per rep; a stale date (>7 days while in session) is a FAIL to flag, not hide.
3. **Public statements (print, broadcast, anything)** — `rep_record refresh` covers press releases, floor speeches (Congressional Record), official YouTube, media and Wayback. Add a helper sweep of print and broadcast (AP, Reuters, OPB, Register-Guard, Lookout Eugene-Springfield, KLCC, C-SPAN, TV/radio interviews) for each rep by name since the last run. Cite only `verified` items as quotes; label the rest "reported".
4. **News since last run** — federal and Oregon/local sweeps, one helper each, AP/Reuters-tier only; **never White House, State Dept or Trump-agency pages** as sources. Cover: legislation, floor votes, deadlines (funding, comment windows, hearings), courts, and uplifting wins. Dates and URLs on every item; single-sourced = "reported".
5. **Issue sweep** — one helper per cluster of `docs/issues-list.md` (economic/billionaire/Amazon-labor; democracy/RCV/NPVIC/Citizens United/redistricting/SCOTUS; war powers/ICE/DHS/Epstein; climate-energy-data centers-AI; healthcare/Medicaid/PeaceHealth; Oregon state; Eugene local). Each reports new developments, bill status and cosponsors (Congress.gov), and "nothing found" explicitly.
6. **Money/ethics trackers** — `src.rep_donors`, `src.rep_trades` (House PTR + Senate eFD), `src.fara`, `src.pac_groups`, FOIA (`src/foia`), committee windows (`src/committees.py`), regulations.gov comment windows (`src/regsgov.py`). Run what's cheap; mark the rest SKIPPED.
7. **Synthesize** — compare against what is already sent/pending/held (letters DB) and the open asks. Output **three ranked options** (ask, target reps, channel, why now, caveats), plus non-letter actions (town halls, comment periods). One topic per option.
8. **Close out** — update `docs/issues-list.md`, write `data/sessions/YYYY-MM-DD-research-refresh.md`, copy it to the private project-reports repo (see the global notes), and commit.

## Coverage report (always the last thing in the reply)
| Area | Covered | Skipped / failed | Newest data date |
|---|---|---|---|
| Votes (per rep) | | | |
| Attendance (Not Voting) | | | |
| Statements: official / print / broadcast | | | |
| News: federal / Oregon / local | | | |
| Issues (each cluster in issues-list) | | | |
| Money/ethics trackers, FOIA, reg comments | | | |
| Issues-list additions this run | | | |

Rule: every row filled in. "Nothing found" is a result; a blank is a bug.

## Known weak spots (as of 2026-11-30)
- Web search thins out for the last ~8 days; re-check anything dated in that window on Congress.gov / senate.gov before it goes in a letter.
- Capital Chronicle and some OPB pages return 403 to fetchers (headline only).
- Congress.gov member-votes endpoint 404s; GovTrack/Voteview/senate.gov fallbacks are in `rep_votes.py`.
- Only the RCV asks are in the outcome tracker; add new letters' asks to `asks` so they are auto-checked.
- Email sending is not activated (fax/Lob only).
