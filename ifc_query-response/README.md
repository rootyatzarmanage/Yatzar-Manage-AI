# IFC Query Response

A single-user desktop web application for exploring IFC models and checking local AI answers against the open file. Built with CastorIQ, Ollama, Qwen3 4B Instruct, IfcOpenShell, PostgreSQL with pgvector and DuckDB.

## Quick start on Windows x64

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) if needed. Start it and wait for the Linux container engine to be ready.
2. Clone or extract this repository to a short, writable local path, such as C:\IFCDesk. Double-click **Start IFC Desk.cmd** and keep the terminal open. Use the same launcher on subsequent runs.
3. In the browser, select **Try sample**. Once ready, ask **How many walls are there?** and select **Run both**. The sample house has five walls. Use **Upload IFC** for your own model.

The Windows launcher fetches a checksum-verified uv executable, which provisions Python 3.12 if needed. Setup retrieves a verified CastorIQ snapshot, installs Python packages, starts PostgreSQL and Ollama, downloads Qwen3 4B Instruct and mxbai-embed-large, and runs database migrations. No API key, manual database setup or separate Ollama installation is required.

Allow approximately **7.10 GB of downloads** for first setup, excluding Docker Desktop. See [dependency versions and sizes](dependencies/README.md) or [open the CSV inventory](dependencies/sizes.csv). The first run may take several minutes. Later launches reuse the packages, containers and model volumes. The default setup uses CPU inference. Image and model tags can change over time.

Select **End session** to stop the app and its two containers. Your imported data and models persist. Close other IFC Desk sessions first. Run only one instance of the project on each workstation.

## Terminal option

With [uv](https://docs.astral.sh/uv/) and Docker Compose v2 available, run this from the repository root on Windows, macOS or Linux.

    uv run --no-project --python 3.12 python desk.py start

For maintenance, replace start with setup to repeat setup, test to run the synthetic tests after installation, or stop to stop the background services. On a fresh GitHub clone, the optional **Full stack smoke test** workflow runs setup and an end-to-end sample query on a hosted runner. It downloads public models and uses no client data.

## Troubleshooting

- If the browser stays closed, open the private loopback URL shown in the terminal. Keep that URL and logs private.
- If Docker cannot start, check that Docker Desktop is running Linux containers and that ports 55743 and 11479 are free. Stop any older demo before starting this clone.
- If downloads fail, check access to GitHub, PyPI, the Python distribution host, Docker Hub and the Ollama registry. Retry with the same launcher. On a managed PC, ask IT to approve blocked dependencies.
- Use a trusted single-project STEP .ifc file up to 100 MB. The last successful file reopens at startup. The sample is the public Ifc4_SampleHouse fixture distributed with CastorIQ.

## What the comparison means

1. The server identifies revisions by SHA-256. CastorIQ persists model records and embeddings. The browser displays a limited 3D preview, which may omit elements without usable geometry.
2. For recognized counts, quantities and metadata, the application calculates facts from the whole model. CastorIQ sends those facts to local Qwen for a concise answer. Other questions use CastorIQ retrieval and can miss records.
3. The independent DuckDB path uses Qwen to plan a query from the question alone. Python validates the operation, classes and storey before executing fixed, parameterized SQL over an in-memory index. It does not call CastorIQ. The combined UI requires both dependencies. The paths run sequentially and alternate order to share one Ollama instance.
4. The verifier reopens the same IFC, checks the revision and compares the requested facts against the response. CastorIQ full-file calculations and the checker share a question parser. DuckDB uses a separate model-generated plan. A match cannot detect a shared interpretation error.
5. Counts require exact equality. Measured totals allow an absolute difference of 0.01 in the displayed units. Other numeric similarity uses the smaller value divided by the larger. Ambiguous answers, unsupported units and unsupported questions can remain unscored. Similarity does not measure confidence.

Click **Run both** once per question. **Save results** downloads a JSON file containing questions, model details, answers, plans and timings. Keep exports private. Answer time includes model generation. The interface reports direct check time separately. Session totals count scored and unscored questions separately. The repository excludes client models and stored answers.

## Benchmark results

[Compare the two pipelines across 60 paired trials](benchmarks/README.md) or [open the sanitized CSV](benchmarks/paired-trials.csv).

## Source map

| Path | Purpose |
| --- | --- |
| desk.py and compose.yaml | Setup, start, tests and service shutdown |
| scripts/castor.py | Upstream snapshot selection using scripts/castor.sha256 |
| app/server.py | Browser session, upload, revision guard and question endpoints |
| app/engine.py and app/settings.py | CastorIQ, PostgreSQL and local model configuration |
| app/analytics.py and app/paired.py | DuckDB indexing, Qwen query planning, alternating execution and timing |
| app/inventory.py | Geometry preview and full-model computations |
| app/verify_answer.py | Question parsing, direct IFC checks and scoring |
| app/web/ | Browser UI, viewer and example prompts |
| tests/ | Synthetic models built at test time |

## Deployment scope

This is a local workstation build. See [SECURITY.md](SECURITY.md) before using sensitive models. Automatic checks use synthetic files. The optional full-stack test uses the upstream sample. For a release, test setup on a clean machine, upload two approved models with different counts and verify the switch, then benchmark representative unseen questions against independently reviewed references.

## Third-party software

CastorIQ is fetched from [CarloCogni/CastorIQ](https://github.com/CarloCogni/CastorIQ). Its upstream license identifies AGPL-3.0-or-later. Review the upstream license and the terms for IfcOpenShell, Qwen, mxbai-embed-large, Ollama and the container images before distribution. This repository assigns no new license to your application code.
