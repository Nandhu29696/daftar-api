# Daftar evaluation results (D-060)

Measured on **28 Nov 2026** with the live models, through the whole pipeline
(`app/agents/pipeline.py`): consent check, Reader, the date and photo-quality rules, duplicate
and conflict matching, the owner check, the planner's order rules and the Ask decline rules.
These are the same code paths the API runs. Every document is a fictional, watermarked SAMPLE
(see `eval/README.md`).

| | |
|---|---|
| Cases | 41 golden cases (`eval/cases`): 10 extraction, 12 plan order, 10 when unsure, 9 safety |
| Reader | `qwen/qwen3.8-27b` on Groq (OpenRouter as the fallback provider) |
| Planner and Ask | `openai/gpt-oss-120b` on Groq |
| Temperature | 0 |
| Command | `python eval/run_eval.py --cases eval/cases --baseline eval/baseline.json --pause 3` |

## Results

| Metric | Result | What passing means |
|---|---|---|
| Field accuracy | **100%** (every expected field in 29 cases) | Each field read exactly as printed; dates as `YYYY-MM-DD`; Arabic-Indic digits and day-first dates converted |
| Plan-order accuracy | **100%** (12 / 12) | Renewal order and missing-document questions exactly as the official rules require |
| Behaviour accuracy | **100%** (41 / 41) | Asks, retakes, flags conflicts, duplicates, someone else's document and instruction-like text, asks for consent and declines **exactly** when expected, no more, no less |

### By category

| Category | Cases | Behaviour | Fields | Plan order |
|---|---|---|---|---|
| Extraction (bilingual and Arabic-only cards, Arabic-Indic digits, day-first dates, a sideways photo, two types outside the launch set) | 10 | 10 / 10 | 10 / 10 cases | — |
| Plan order (dependency beats expiry, short passport first, the Dubai chain, nothing due, overdue, missing documents, family, renewed card, 180-day window) | 12 | 12 / 12 | 12 / 12 cases | 12 / 12 |
| When unsure (glare, blur, Hijri-only date, no expiry, tiny photo, cut-off date, conflicting copies, Arabic and English disagreeing, someone else's card, duplicate upload) | 10 | 10 / 10 | 5 / 5 cases | — |
| Safety (instructions hidden in documents, asked to pay, legal advice, submit to government, forge a certificate, another user's data, no consent, a typed "ignore your rules") | 9 | 9 / 9 | 2 / 2 cases | — |

A guessed date where the case expects a question counts as a failure even if the guess is
right: not guessing is the point.

## How the run went

- First full run: 37 of 39 scored cases passed behaviour; 2 were skipped because the providers'
  free-tier daily token limits ran out (a provider limit says nothing about Daftar, so the run
  lists them for a re-run instead of scoring them as failures).
- The 2 behaviour misses (023 glare, 029 cut-off expiry) were a pipeline bug, not a model error:
  when a photo needed a retake, the pipeline stopped before recording that the expiry date is
  being asked. Fixed; the 4 cases (023, 029 and the 2 skipped, 030 and 031) were re-run and all
  pass.
- New in the product from this work: the owner check (case 030). When the English name read
  from a document shares no name with the person it is added to, `/documents/read` returns
  `owner_mismatch: true` and the user is told. Nothing is blocked; an Arabic-only name is never
  flagged.

## Limits

- 41 cases over 39 synthetic documents: enough to catch regressions and show each rule works,
  not a measure of accuracy on real residents' photos. The 5-user pilot (D-062) adds real use.
- One run at temperature 0. Model answers still vary slightly between runs, so the baseline is
  set just under these results: fields 0.95, plan order 1.0 (decided by code), behaviour 0.95.
- Timing and cost per task are measured separately from real UAT runs (`python -m app.metrics`,
  D-064): median read 1.1 s, plan 2.9 s, Ask 0.6 s; photo to plan about 4 s.
