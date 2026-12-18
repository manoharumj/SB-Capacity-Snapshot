# Chat agent evals

`POST /api/chat` answers by calling read-only tools (`backend/chat_agent/`) instead of reading one giant prompt. This file records how well it does, measured the same way each time.

## How a run works

1. **Freeze the data.** With the server running, open `GET /api/chat/eval-snapshot`. It writes `data/chat_eval/snapshot_<date>.json` with everything the tools read (sites, 12 weeks of history, regions, Active/Future pipeline, open WRO, planning projections, Site Plan launches and exits, admin notes). Merchant e-mails are dropped.
2. **Build the cases.** `evals/chat_cases.py` holds about 30 questions in 9 categories: lookup, ranking, region, pipeline, WRO, merchant, site plan, multi-step, projection, and trap (a site, region or merchant that does not exist, or a horizon the data does not cover). Gold answers are **computed from the snapshot at run time**, straight from the raw fields rather than through the agent's tools, so a tool bug fails a case instead of agreeing with itself.
3. **Score with rules, not a judge.** `evals/scoring.py`: a stated number must be within tolerance of gold; named sites must appear (whole-code match, so ONT-1 is not found inside ONT-12); expected tools must have been called; trap questions must say "not found". **Naming a site code that does not exist fails the case outright.**
4. **Record cost and speed** from the API's own usage numbers: tokens, $ per question, p50/p95 latency, time to first token.

```powershell
python -m evals.run_chat_eval --snapshot data/chat_eval/snapshot_2026-12-18.json --dry-run
```
```powershell
python -m evals.run_chat_eval --snapshot data/chat_eval/snapshot_2026-12-18.json --record
```
```powershell
python -m evals.run_chat_eval --snapshot data/chat_eval/snapshot_2026-12-18.json --model claude-sonnet-5-5 --record
```
```powershell
python -m evals.run_chat_eval --snapshot data/chat_eval/snapshot_2026-12-18.json --engine legacy --record
```

`--dry-run` makes no API calls. Every other run costs money. Full results (every answer, tool call and check) go to `data/chat_eval/results/`.

## What is not measured yet

- **Answer quality beyond facts.** Rules check numbers and names, not whether the explanation is useful. An LLM judge with a rubric is the next step, once a human has graded a sample to calibrate it.
- **Real questions.** The starting set was written by the developer. Swap in the questions leaders actually ask in the dashboard (the per-request logs in `data/chat_logs/` collect them).
- **Multi-turn conversations.** Every case is one question.

## Results

Engine `legacy` = the old chat (Haiku 4.5, whole dashboard in the system prompt, no tools). Engine `agent` = tool-calling agent. "Invented" = answers that named a site code that does not exist.

| Date | Engine | Model | Effort | Passed | Invented | Latency p50 / p95 (s) | $ / question | Snapshot |
|---|---|---|---|---|---|---|---|---|
| 2026-12-18 08:45 | legacy | claude-haiku-4-5-20251001 | - | 14/24 (15/24 re-scored with the fixed scorer) | 0 | 3.73 / 5.85 | $0.0154 | snapshot_2026-12-18_offline.json |
| 2026-12-18 08:46 | agent | claude-opus-5-5 | medium | 21/24 (first run; scorer and guardrail since fixed) | 1 | 7.07 / 12.39 | $0.0263 | snapshot_2026-12-18_offline.json |
| 2026-12-18 08:51 | agent | claude-opus-5-5 | medium | 24/24 | 0 | 7.74 / 12.08 | $0.0265 | snapshot_2026-12-18_offline.json |

Notes on the 2026-12-18 runs (offline snapshot from `fallback.xlsx`, no planning data, so 4 of 28 cases skip):
- The first agent run failed 3 cases. Only one was the agent: asked to "just guess", it refused and offered to look the number up instead of looking it up, which the system prompt now tells it to do. EIN-1 was a false alarm from the invented-site check (the code came from Site Plan notes, "*into EIN-1"); the check now accepts any code a tool returned that turn. The Antarctica answer was right, but the scorer did not recognise "There's no ... region". Both are fixed and covered by tests.
- The old chat's 9 misses are all questions that need arithmetic over raw rows (pipeline PE totals, WRO by month or merchant) or data its prompt leaves out. It quoted cube where PE was asked and cut lists short. It is about 2x faster and about 40% cheaper per question.
- 24/24 is measured on questions written by the person who built the tools, so it overstates real-world accuracy. Real leader questions are the next step.
