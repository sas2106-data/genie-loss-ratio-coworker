# Databricks notebook source
# MAGIC %md
# MAGIC # 06 · Create the pipeline job and reload bronze, silver and gold
# MAGIC
# MAGIC Steps 03 to 05 loaded the layers by hand, one notebook at a time. In production the platform should run them: in
# MAGIC order, every morning, and stop if a step fails. This notebook creates a **Lakeflow Job** (serverless) that runs the
# MAGIC **same three notebooks** as tasks, after emptying the tables:
# MAGIC
# MAGIC ```
# MAGIC truncate_tables  →  bronze (03_bronze)  →  silver (04_silver)  →  gold (05_gold)
# MAGIC ```
# MAGIC
# MAGIC Each task starts only when the one before it succeeds. The job gets a weekday 06:00 schedule, **paused**, so it only
# MAGIC runs when you start it or switch the schedule on. The tables keep the definitions from step 02 (columns, comments,
# MAGIC row filter and column mask): `TRUNCATE` removes rows, and the notebooks write into the tables.
# MAGIC
# MAGIC Then the notebook runs the job once and checks that the reload produced the same rows as your manual run.

# COMMAND ----------

# MAGIC %run ./00_setup

# COMMAND ----------

import time
from databricks.sdk import WorkspaceClient

w = WorkspaceClient()

# COMMAND ----------

# MAGIC %md ## 1 · Remember what the manual run produced

# COMMAND ----------

COUNTS_SQL = {
    "bronze_fnol rows": "SELECT COUNT(*) FROM {FQ}.bronze_fnol",
    "bronze_premium rows": "SELECT COUNT(*) FROM {FQ}.bronze_premium",
    "silver_claims rows": "SELECT COUNT(*) FROM {FQ}.silver_claims",
    "silver_premium rows": "SELECT COUNT(*) FROM {FQ}.silver_premium",
    "claims checked by Gen AI": "SELECT COUNT(*) FROM {FQ}.claims_genai_checks",
    "gold_daily_loss_run rows": "SELECT COUNT(*) FROM {FQ}.gold_daily_loss_run",
    "gold incurred loss (EUR)": "SELECT ROUND(SUM(incurred_loss), 2) FROM {FQ}.gold_daily_loss_run",
    "gold earned premium (EUR)": "SELECT ROUND(SUM(earned_premium), 2) FROM {FQ}.gold_daily_loss_run",
    "Gen AI: cause code contradicts text": "SELECT COUNT_IF(peril_consistent = FALSE) FROM {FQ}.silver_claims",
    "Gen AI: personal data in text": "SELECT COUNT_IF(pii_detected) FROM {FQ}.silver_claims",
    "data-quality issues explained": "SELECT COUNT(*) FROM {FQ}.dq_claims_issues",
}
GENAI = {"Gen AI: cause code contradicts text", "Gen AI: personal data in text", "data-quality issues explained"}


def counts():
    return {k: spark.sql(q.format(FQ=FQ)).first()[0] for k, q in COUNTS_SQL.items()}


manual = counts()
display(spark.createDataFrame([(k, str(v)) for k, v in manual.items()], "measure STRING, manual_run STRING"))

# COMMAND ----------

# MAGIC %md ## 2 · Create (or update) the job

# COMMAND ----------

NB = f"{repo_root()}/notebooks"
JOB_NAME = f"[LRC] Daily loss ratio · {CATALOG}.{SCHEMA}"
job_spec = {
    "name": JOB_NAME,
    "description": "Truncates and reloads the loss-ratio medallion tables: bronze, silver (Gen AI data quality), gold.",
    "max_concurrent_runs": 1,
    "tasks": [
        {"task_key": "truncate_tables", "notebook_task": {"notebook_path": f"{NB}/_truncate_tables", "source": "WORKSPACE"}},
        {"task_key": "bronze", "depends_on": [{"task_key": "truncate_tables"}],
         "notebook_task": {"notebook_path": f"{NB}/03_bronze", "source": "WORKSPACE"}},
        {"task_key": "silver", "depends_on": [{"task_key": "bronze"}],
         "notebook_task": {"notebook_path": f"{NB}/04_silver", "source": "WORKSPACE"}},
        {"task_key": "gold", "depends_on": [{"task_key": "silver"}],
         "notebook_task": {"notebook_path": f"{NB}/05_gold", "source": "WORKSPACE"}},
    ],
    "schedule": {"quartz_cron_expression": "0 0 6 ? * MON-FRI", "timezone_id": "Europe/London", "pause_status": "PAUSED"},
    "tags": {"project": "loss-ratio-coworker"},
}
job_id = get_setting("job_id")
if job_id:
    try:
        w.api_client.do("POST", "/api/2.2/jobs/reset", body={"job_id": int(job_id), "new_settings": job_spec})
        print(f"updated job {job_id}")
    except Exception:
        job_id = ""
if not job_id:
    job_id = str(w.api_client.do("POST", "/api/2.2/jobs/create", body=job_spec)["job_id"])
    save_setting("job_id", job_id)
    print(f"created job {job_id}")
print(f"open it: {w.config.host}/jobs/{job_id}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 3 · Run it: truncate, then reload
# MAGIC The silver task calls the Gen AI functions again, so the run takes about 10 minutes. Open the link to watch the
# MAGIC tasks turn green one after the other.

# COMMAND ----------

run_id = w.api_client.do("POST", "/api/2.2/jobs/run-now", body={"job_id": int(job_id)})["run_id"]
print(f"run {run_id}: {w.config.host}/jobs/{job_id}/runs/{run_id}")
for _ in range(240):
    run = w.api_client.do("GET", "/api/2.2/jobs/runs/get", query={"run_id": run_id})
    if run["state"]["life_cycle_state"] in ("TERMINATED", "SKIPPED", "INTERNAL_ERROR"):
        break
    time.sleep(15)
for t in sorted(run.get("tasks", []), key=lambda t: t.get("start_time", 0)):
    mins = (t.get("end_time", 0) - t.get("start_time", 0)) / 60000
    print(f"  {t['task_key']:16} {t['state'].get('result_state', t['state']['life_cycle_state'])} ({mins:.1f} min)")
result = run["state"].get("result_state")
print(f"job run {run_id}: {result}")
assert result == "SUCCESS", "Open the run link above to see which task failed"

# COMMAND ----------

# MAGIC %md
# MAGIC ## 4 · Manual run vs job run
# MAGIC Bronze, silver and gold row counts and totals must match exactly. The Gen AI counts can differ by a claim or two:
# MAGIC the model runs again on the reload.

# COMMAND ----------

job = counts()
rows = [(k, str(manual[k]), str(job[k]), "same" if manual[k] == job[k] else ("Gen AI re-run" if k in GENAI else "DIFFERENT"))
        for k in COUNTS_SQL]
display(spark.createDataFrame(rows, "measure STRING, manual_run STRING, job_run STRING, result STRING"))
assert all(r[3] != "DIFFERENT" for r in rows), "the reload does not match the manual run"
