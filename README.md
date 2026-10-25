# Harness Ticket Dashboard

Turn a support-ticket CSV into a validated analysis artifact and an interactive dashboard through two specialist workers. An analyst computes ticket metrics; a builder consumes the analyst's artifact and designs a bounded dashboard specification. Trusted local code compiles the final HTML, so worker output never becomes executable code.

This project demonstrates the orchestration pattern supported by [HarnessRouter Community Edition](https://github.com/HarnessRouter/harnessrouter): different native agent harnesses retain their own sessions, models, and tools while a coordinator hands artifacts between them. The offline demonstration runs immediately with deterministic workers and 24 synthetic tickets. The explicit `live` mode uses two real UHP sessions on your configured instance.

## Run the offline demo

Requires **Python 3.11+**. No packages, model downloads, network services, or API keys are required for the demo.

```powershell
python -B -m ticket_dashboard demo --output-dir artifacts
Start-Process artifacts/dashboard.html
```

On other platforms, run the Python command and open `artifacts/dashboard.html` in a browser. Each run needs a fresh output directory; existing artifacts are never overwritten. To use another CSV:

```powershell
python -B -m ticket_dashboard demo --csv path/to/tickets.csv --output-dir artifacts-custom
```

The page filters by category, team, priority, and status. Counts, mean resolution time, category/team charts, and the ticket ledger all recompute from the selected records. The sample contains **24 tickets, 12 unresolved, 12 resolved**, with a mean resolved duration of **7.583 hours** (displayed as 7.6 h). All dates shown are UTC. The offline page explicitly identifies its deterministic workers.

## Run with actual harness sessions

First configure an existing HarnessRouter instance, its provider credentials, and two suitable file-capable harness setups. Use the IDs and model names your instance actually supports. The coordinator itself is a Python program; it does not impersonate or automatically connect to a separate chat product.

See `.env.example` for variable names; the application reads process environment variables and does **not** automatically load that file. Set them in your shell, using your own values:

```powershell
$env:HARNESSROUTER_BASE_URL = 'http://127.0.0.1:3000'
$env:HARNESSROUTER_API_KEY = 'your-instance-api-key'
$env:ANALYST_HARNESS_ID = 'your-analyst-harness-id'
$env:ANALYST_MODEL = 'your-supported-analyst-model'
$env:BUILDER_HARNESS_ID = 'your-builder-harness-id'
$env:BUILDER_MODEL = 'your-supported-builder-model'
python -B -m ticket_dashboard live --csv data/tickets.csv --output-dir artifacts-live --timeout 120
```

`live` submits paid/provider-backed work to your chosen instance. Only run it when you intend those tasks. Provider keys stay configured on your instance; the instance API key stays in this process and is never written to the output or page.

The client targets **UHP 2026-10-19**, checked against [upstream revision edca78b](https://github.com/HarnessRouter/harnessrouter/tree/edca78bffa40418a00f3c7bc524b2ba9890caecc). Its contract is documented in [tasks](https://github.com/HarnessRouter/harnessrouter/blob/edca78bffa40418a00f3c7bc524b2ba9890caecc/protocol/versions/2026-10-19/tasks.md), [files](https://github.com/HarnessRouter/harnessrouter/blob/edca78bffa40418a00f3c7bc524b2ba9890caecc/protocol/versions/2026-10-19/files.md), and [lifecycle](https://github.com/HarnessRouter/harnessrouter/blob/edca78bffa40418a00f3c7bc524b2ba9890caecc/protocol/versions/2026-10-19/lifecycle.md).

1. Discover version and input/output-file/cancellation capabilities.
2. Start the analyst with `POST /v1/responses`, `metadata.harness_id`, an explicit model, and an inline `input_file` CSV. Poll a background response until completed.
3. Download its cited `analysis.json` through a same-origin container-file endpoint. Independently recompute the CSV facts and reject any mismatched field, count, duration, or type.
4. Start a separate builder session with the validated analysis file. Download and validate `dashboard.json`, allowing a bounded title plus the required chart/table specification.
5. Render the interactive HTML locally and record actual response/session/harness/model IDs in `run.json`.

The application rejects substitutions, ignored request fields, unsuccessful terminal states, repeated session IDs, unexpected artifact names, redirects, cross-origin download URLs, unsafe protocol identifiers, and unbounded files. Requests do not inherit proxy environment variables. HTTPS is required except for literal loopback hosts. Each task has a local time budget; cancellation is attempted when a known running response times out or is interrupted, with up to five additional seconds for that attempt. A lost initial submission response may leave a remote task running because its ID is unknown; the app never retries it automatically. It does not delete remote sessions or artifacts.

## Architecture

```mermaid
flowchart LR
    CSV[Synthetic or user CSV] --> C[Python coordinator]
    C --> A[Analyst worker / native session A]
    A --> J[analysis.json]
    J --> V[Independent CSV validation]
    V --> B[Builder worker / native session B]
    B --> S[Bounded dashboard.json]
    S --> R[Trusted local renderer]
    V --> R
    R --> H[Interactive dashboard.html]
    C --> M[run.json audit manifest]
```

In demo mode the two workers are deterministic local stages. In live mode both worker stages use the real HTTP client and distinct native sessions; their only handoff is the validated analysis file.

## CODE MAP

| File | Responsibility and connections |
|---|---|
| `ticket_dashboard/__init__.py` | Declares the application package. |
| `ticket_dashboard/__main__.py` | Parses demo/live commands, validates environment configuration, constructs the HTTP client, and calls the coordinator. |
| `ticket_dashboard/analytics.py` | Validates CSV records, calculates reference metrics, encodes bounded JSON, and checks analyst/builder artifacts. |
| `ticket_dashboard/uhp.py` | Implements discovery, task submission/polling/cancellation, and same-origin artifact downloads using the pinned UHP wire contract. |
| `ticket_dashboard/workflow.py` | Coordinates the two stages, verifies the artifact handoff, prevents overwrites, and writes the page and audit manifest. |
| `ticket_dashboard/dashboard.py` | Contains the trusted HTML/CSS/JavaScript renderer, responsive charts, filters, metrics, and table. Dynamic values use escaped JSON and DOM text nodes. |
| `data/tickets.csv` | Synthetic, nonpersonal input records with seven required columns. |
| `tests/test_workflow.py` | Tests record invariants, handoff verification, HTML escaping, and actual HTTP requests against an isolated synthetic UHP fixture. |
| `.env.example` | Placeholder process-configuration variables for explicit live use. |
| `requirements.txt` | Documents the standard-library-only Python requirement. |
| `.gitignore` | Excludes generated pages/data, caches, local configuration, environments, and logs. |

## Input and output contracts

CSV columns must appear in this order:

```text
ticket_id,created_at,closed_at,category,priority,status,team
```

IDs must be unique. Timestamps require an explicit timezone. `status` is `open`, `pending`, or `resolved`; `priority` is `low`, `medium`, `high`, or `urgent`. Only resolved tickets require a closure timestamp, which cannot precede creation. CSV size is at most 1 MB/5,000 records; fields are at most 160 printable characters. Category and team are arbitrary text and are rendered safely. No personal ticket text is needed.

Generated artifacts are `analysis.json` (validated records and metrics), `dashboard.json` (bounded presentation spec), `dashboard.html` (standalone interactive page), and `run.json` (input hash and stage identities). These files are excluded from Git.

## Verify

```powershell
python -B -m unittest discover -s tests -v
```

The suite exercises the offline path and real HTTP client against a local test server, including two-session handoff, fabricated metrics, worker failure, model substitution, ignored fields, redirect rejection, and cancellation. It does not contact a model provider.

## Limits

This is a functional recreation of a two-specialist ticket-dashboard workflow using synthetic data, rather than a copy of a particular dashboard's unreleased source or private CSV. It does not include SLA/follow-up fields, ticket contents, or customer data. The builder produces a constrained JSON specification, and the local renderer produces the page; arbitrary generated HTML, scripts, or shell commands are never executed. The analyst's metrics must exactly match the local contract, so incompatible worker output fails visibly.

Real provider-backed harness execution, model quality, native agent tools, deployment, browser automation by a remote coordinator, and remote costs were not exercised during local verification. Tests use a synthetic UHP server rather than a running full HarnessRouter installation. No Grok-specific bridge, streaming UI, automatic retries/resume, or remote cleanup is implemented.
