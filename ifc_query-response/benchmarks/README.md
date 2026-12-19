# IFC Desk paired benchmark

[Download the 60 paired trials](paired-trials.csv)

Both pipelines matched the IFC checker on all 60 trials. DuckDB had a slightly lower mean time, while CastorIQ had a lower median and was faster more often. These results do not establish a consistent speed advantage.

| Pipeline | Matches | Mean | Median | Faster trials |
| --- | ---: | ---: | ---: | ---: |
| A. CastorIQ | 60/60 | 0.644 s | 0.532 s | 36/60 |
| B. DuckDB | 60/60 | 0.631 s | 0.610 s | 24/60 |

The two answers and the shared check took 1.332 seconds on average. The check accounted for 55.9 ms.

## Method and limits

After a warm-up, IFC Desk ran the same 20 supported questions three times on one model. The questions covered counts, metadata, quantities, storey filters and combined counts. The pipelines ran sequentially on one workstation, alternating which went first. Both used Qwen3 4B Instruct through Ollama.

A used the enhanced CastorIQ workflow with full-file calculations. B used a Qwen query plan and local DuckDB execution. Each time includes the model call. Import, warm-up, the separate IFC check and browser rendering are excluded from individual answer times. The CSV reports seconds except for the check column in milliseconds.

The prompts were tuned on these questions. The checker shares its parser with A. This measures agreement on a known workload and cannot establish accuracy on unseen models.

The CSV retains question IDs, timing, order and verdicts. It omits the source model, question text, query plans, answers and reference quantities to protect project information. The app never reads this file to answer questions.
