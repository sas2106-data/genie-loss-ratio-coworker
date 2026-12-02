# Genie Loss Ratio Coworker

Manage an insurance loss ratio **daily, not monthly**, and learn how it is built on Databricks by running one notebook
at a time, in the order the data flows: synthetic source files → bronze, silver (with Gen AI data quality) and gold
tables, loaded by hand and then by a Lakeflow Job → metric views → a Genie Agent and a dashboard → a Genie One morning brief → actions in Lakebase and a
Databricks App. All data is synthetic.

## Use case

The Chief Underwriting Officer of a European commercial P&C insurer (property, motor fleets, liability, marine across
five regions) is measured on the combined ratio against plan. Today, a deteriorating segment shows up in the month-end
pack three to six weeks after the claims arrived.

The coworker checks the book every morning instead:

1. **Trust the data.** Claim and premium files land in a raw volume. In the silver layer, Gen AI is part of the
   data-quality gate: it reads the free text that rules cannot, flags claims whose cause-of-loss
   code contradicts the description and personal data typed into the text, and explains each issue. Its verdicts sit
   next to the rule-based checks (dates, amounts, currency, duplicates). Unity Catalog masks that text and limits each claims team to
   its own region.
2. **Detect.** One governed loss-ratio definition marks each segment (line of business × region) RED, AMBER or GREEN
   on its 7-day and 30-day loss ratio against target, and names the driver: frequency, severity, catastrophe or a
   large loss.
3. **Explain and report.** A Genie Agent answers *why* in plain language, and a Genie One skill sends the morning brief
   to Slack and drafts one email per team.
4. **Act.** Each RED or AMBER segment maps to owned actions for Claims, Underwriting, Pricing, Reinsurance, Reserving
   and Finance. Teams work them in an app on Lakebase, and Pricing approves or rejects the proposed rate changes.

The synthetic book has three planted events for the coworker to find:

| Event | Segment | What the coworker should say |
|---|---|---|
| Hailstorm (last 6 days) | Property · DACH | RED, catastrophe: surge claims handling, notify cat reinsurers, book event IBNR |
| Frequency creep (last 3 weeks) | Motor · UK & Ireland | RED, frequency: review renewals and pricing, screen the claim cluster for fraud |
| One EUR 2.4m bodily-injury claim | Liability · Southern Europe | RED, large loss: senior handler, check the per-risk reinsurance attachment |

## Architecture

![Architecture](docs/architecture.png)

| Layer | Databricks feature | Notebooks |
|---|---|---|
| Landing | Unity Catalog volume with JSON claim files and CSV premium bordereaux | 00, 01 |
| Table definitions | managed Delta tables for bronze, silver and gold, created up front with types, comments, a row filter and a column mask | 02 |
| Bronze | `read_files` loads new raw files into `bronze_fnol` and `bronze_premium` | 03 |
| Silver with Gen AI data quality | `ai_classify` and `ai_mask` checks next to the rules, `ai_query` explanations, Unity Catalog row filter and column mask | 04 |
| Gold | `gold_daily_loss_run`, one row per day, line of business and region | 05 |
| Orchestration | Lakeflow Job on serverless: truncate → bronze → silver → gold, weekday schedule (paused) | 06, `_truncate_tables` |
| One loss-ratio definition | metric views `mv_loss_ratio` and `mv_loss_run`, the watchlist view and the action playbook | 07 |
| Explain and report | Genie Agent, AI/BI dashboard, Genie One skill with Slack and email connectors | 08, 09, 10 |
| Act | Lakebase Postgres (actions, quotes, rate actions, synced table) and a Databricks App | 11 to 14 |

## Step-by-step guide

### Before you start

- A Unity Catalog workspace with **serverless** notebooks, SQL warehouses and Lakeflow Jobs, plus **Genie**,
  **Genie One**, **Lakebase**, **Databricks Apps** and **Foundation Model APIs** (for `ai_classify`, `ai_mask` and
  `ai_query`).
- A catalog you can create a schema in, or the privilege to create the catalog.
- The Lakebase instance (CU_1) and the app keep running until you delete them: see *Clean up*.

### Set up

1. In the workspace, go to **Workspace → Create → Git folder** and clone this repository.
2. Open `notebooks/00_setup`, set `CATALOG` (and `WAREHOUSE_ID` if you don't want the first serverless warehouse), and
   run it. Every other notebook runs `00_setup` first, so this is the only place you change settings.
3. Attach each notebook to **serverless** compute and run it, cell by cell or with **Run all**. Run the steps in order
   and check the output before you move on.

Step 02 creates every bronze, silver and gold table up front, with column types, comments and governance. Steps 03 to 05
then load the layers **by hand**, one notebook per layer, each writing only into its own tables. Step 06 turns the same
three notebooks into a **Lakeflow Job** (truncate → bronze → silver → gold), runs it once and checks the reload matches
your manual run. Everything from step 07 on reads these tables.

### Run the steps

| Step | Notebook | What it does | Check before moving on |
|---|---|---|---|
| 0 | `00_setup` | Creates the catalog (if missing and allowed), the schema and the `raw` volume | It prints the target catalog, schema and volume |
| 1 | `01_generate_synthetic_data` | Generates the synthetic book and lands this year of it as files (about 38,000 claims): monthly files, then daily drops for the last 30 days, with the three planted events and planted data-quality defects | It prints the records and files landed (about 38,500 claim records in about 110 files), the events and the defects |
| 2 | `02_create_tables` | Creates the region-access mapping, the row-filter and column-mask functions, and the empty tables: `bronze_fnol`, `bronze_premium`, `claims_genai_checks`, `silver_claims` (with the row filter and mask), `silver_premium`, `dq_claims_issues`, `dq_daily_scorecard`, `gold_daily_loss_run` | The eight tables are listed with their comments, and `silver_claims` shows its row filter and column mask |
| 3 | `03_bronze` | Loads the raw files that are not in bronze yet into `bronze_fnol` and `bronze_premium` (running it twice adds nothing) | About 38,500 claim records from 71 files and 6,700 premium rows from 41 files; about 330 resent claim records |
| 4 | `04_silver` | Reads bronze and overwrites the silver tables: typed and de-duplicated claims, Gen AI checks (`ai_classify`, `ai_mask`) on the ~2,000 newest claims, `silver_claims`, the rule and Gen AI checks side by side, `silver_premium`, `dq_claims_issues` explained by `ai_query`, `dq_daily_scorecard` (about 6 minutes) | About 38,200 claims in silver, 2,000 checked by Gen AI with a few dozen cause-code mismatches and about 100 with personal data, a few future-dated claims dropped, the masked text, claims visible per region group |
| 5 | `05_gold` | Reads silver and overwrites `gold_daily_loss_run`, one row per day, line of business and region | 7-day loss ratio by segment: Property DACH at the top (well above 200%), then Liability Southern Europe; Motor UK & Ireland above its 70% target |
| 6 | `06_create_and_run_job` | Creates the Lakeflow Job `[LRC] Daily loss ratio · <catalog>.<schema>` with the tasks `truncate_tables` → `bronze` → `silver` → `gold` (the notebooks of steps 03 to 05), a paused weekday schedule, runs it once and compares the reload with the manual run | Job run SUCCESS with four green tasks; bronze, silver and gold counts and totals the same as after step 05 (Gen AI counts can differ by a claim or two) |
| 7 | `07_metric_views` | Targets, public benchmarks, the metric views, the RED/AMBER/GREEN watchlist, the action playbook and `v_todays_actions`, tags | The watchlist includes the three planted segments as RED (another can breach by chance) |
| 8 | `08_genie_agent` | Creates the **Loss Ratio Coworker** Genie Agent on the metric views, watchlist, actions and data-quality tables | Open the link and ask *"Why did DACH Property loss ratio jump this week?"* |
| 9 | `09_dashboard` | Creates and publishes the **Daily Loss Ratio Watch** AI/BI dashboard | Open the printed link |
| 10 | `10_genie_one_brief` | Instructions to create the `loss-ratio-daily-brief` skill in Genie One, run it, schedule it and connect Slack and email; a cell with today's governed numbers to compare | Genie One's brief matches the numbers in the notebook |
| 11 | `11_lakebase_setup` | Creates the Lakebase instance, the `lrc_ops` database, the `ops` and `pricing` schemas, and seeds quotes | The first run waits until the new instance is available |
| 12 | `12_publish_actions_and_pricing` | Publishes `v_todays_actions` into `ops.lr_actions`, records today's quotes and proposed rate actions in one Postgres transaction, syncs the watchlist to Lakebase | It prints the actions published and the synced table state |
| 13 | `13_action_desk_app` | Deploys the Streamlit **Action Desk** app on Lakebase and grants its service principal access | Open the app and set an action to IN_PROGRESS |
| 14 | `14_snapshot_to_delta` | Copies actions, quotes and rate actions back to Delta, and builds `gold_rate_adequacy` (indicated vs achieved rate change) | Your app change appears in `lr_action_status` |
| 15 | `15_refresh_genie_agent` | Re-runs step 08 so the agent also covers team status and rate adequacy | Ask *"Which actions are still open for Reinsurance?"* |

New files in the raw volume (for example after re-running step 01) are picked up by running step 03 again, or the job.
The job always starts from empty tables: it truncates and reloads everything.

### Optional modules (not needed for the main flow)

| Notebook | What it does | Run after |
|---|---|---|
| `optional/ml_frequency_forecast` | Trains a next-7-day claim-frequency model on the gold table, registers it in Unity Catalog and escalates rising segments whose Lakebase action is still open | step 05 (step 14 for the escalations) |
| `optional/genie_why_and_llm_judge` | Asks the Genie Agent *why* for each RED or AMBER segment through the Conversation API, then has an independent model grade each answer into `lr_explanation_judge` | step 08 |
| `optional/evaluate_genai_dq` | Scores the Gen AI data-quality checks against the planted defects (precision, recall, F1) and has an LLM judge grade the `ai_query` explanations | step 04 |

### Clean up

Delete what the notebooks created, in this order: the `lrc-action-desk` app, the `lrc-lakebase` Lakebase instance,
the `[LRC] Daily loss ratio` job, the dashboard, the Genie Agent, the Genie One skill, the `lrc_frequency_forecast`
model if you ran the ML module, and finally the schema: `DROP SCHEMA <catalog>.loss_ratio_coworker CASCADE`.
