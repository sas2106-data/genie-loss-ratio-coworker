# Databricks notebook source
# MAGIC %md
# MAGIC # 02 · Create the bronze, silver and gold tables
# MAGIC
# MAGIC Before any data moves, define the tables: names, column types, comments and governance. This DDL is the
# MAGIC **contract** of the medallion layers. Steps 03, 04 and 05 only **write into** these tables (they never re-create
# MAGIC them), and the job in step 06 truncates and reloads them, so the definitions stay the same however the data is loaded.
# MAGIC
# MAGIC | Layer | Table | Written by |
# MAGIC |---|---|---|
# MAGIC | Bronze | `bronze_fnol`, `bronze_premium` | step 03 |
# MAGIC | Silver | `claims_genai_checks`, `silver_claims`, `silver_premium`, `dq_claims_issues`, `dq_daily_scorecard` | step 04 |
# MAGIC | Gold | `gold_daily_loss_run` | step 05 |
# MAGIC
# MAGIC `silver_claims` gets a Unity Catalog **row filter** (each claims team sees its own region) and a **column mask**
# MAGIC (raw free text only for `lrc_pii_readers`), so the policy is part of the table from the start. All statements use
# MAGIC `IF NOT EXISTS` / `OR REPLACE` for functions, so you can run this notebook again safely.

# COMMAND ----------

# MAGIC %run ./00_setup

# COMMAND ----------

# MAGIC %md ## 1 · Governance: region-access mapping and policy functions

# COMMAND ----------

spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.lrc_region_access (group_name STRING, region STRING)
COMMENT 'Row-filter mapping for claims tables: members of group_name may see claims in region.'
""")
spark.sql(f"""
INSERT INTO {FQ}.lrc_region_access VALUES
  ('lrc_claims_uk', 'UK & Ireland'), ('lrc_claims_france', 'France'), ('lrc_claims_dach', 'DACH'),
  ('lrc_claims_southern_europe', 'Southern Europe'), ('lrc_claims_benelux', 'Benelux'),
  ('lrc_claims_all', 'UK & Ireland'), ('lrc_claims_all', 'France'), ('lrc_claims_all', 'DACH'),
  ('lrc_claims_all', 'Southern Europe'), ('lrc_claims_all', 'Benelux')
""")

spark.sql(f"""
CREATE OR REPLACE FUNCTION {FQ}.lrc_region_filter(region STRING)
RETURNS BOOLEAN
COMMENT 'Row filter for claims tables: admins see all regions; others only regions mapped to a group they belong to.'
RETURN is_member('admins')
    OR EXISTS (SELECT 1 FROM {FQ}.lrc_region_access a
               WHERE a.region = lrc_region_filter.region AND is_account_group_member(a.group_name))
""")

spark.sql(f"""
CREATE OR REPLACE FUNCTION {FQ}.lrc_redact(s STRING)
RETURNS STRING
COMMENT 'Redacts email addresses, phone numbers and contact names from free text.'
RETURN regexp_replace(regexp_replace(regexp_replace(s,
         '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\\\.[A-Za-z]{{2,}}', '[email]'),
         '\\\\+?[0-9][0-9 ]{{7,}}[0-9]', '[phone]'),
         '([Cc]ontact|[Cc]all|[Aa]sk for|[Ss]peak to) [A-Z][a-z]+( [A-Z][A-Za-z\\']+)?', '$1 [name]')
""")

spark.sql(f"""
CREATE OR REPLACE FUNCTION {FQ}.lrc_mask_free_text(s STRING)
RETURNS STRING
COMMENT 'Column mask for claim free text: raw text for admins and lrc_pii_readers, redacted for everyone else.'
RETURN CASE WHEN is_member('admins') OR is_account_group_member('lrc_pii_readers') THEN s ELSE {FQ}.lrc_redact(s) END
""")
display(spark.table(f"{FQ}.lrc_region_access"))

# COMMAND ----------

# MAGIC %md ## 2 · Bronze: records exactly as they landed

# COMMAND ----------

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {FQ}.bronze_fnol (
  claim_id STRING COMMENT 'Claim identifier from the FNOL system.',
  policy_id STRING, line_of_business STRING, region STRING,
  loss_date STRING COMMENT 'Loss date as landed (text); typed in silver.',
  report_date STRING COMMENT 'Report date as landed (text); typed in silver.',
  cause_of_loss STRING, incurred_loss DOUBLE, paid_loss DOUBLE, case_reserve DOUBLE,
  claim_status STRING, currency STRING, event_tag STRING,
  loss_description STRING COMMENT 'Free text typed at first notice of loss (may contain personal data).',
  source_system STRING,
  _rescued_data STRING COMMENT 'Fields that did not match the expected schema.',
  source_file STRING COMMENT 'Raw file the record came from.',
  ingested_at TIMESTAMP COMMENT 'When the record was loaded into bronze.'
)
COMMENT 'Bronze: first-notice-of-loss claim records exactly as landed in the raw volume (JSON), with source file and ingestion time.'
""")

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {FQ}.bronze_premium (
  bordereau_id STRING, as_of_date STRING COMMENT 'Day the premium was earned, as landed (text).',
  line_of_business STRING, region STRING, earned_premium DOUBLE, currency STRING,
  _rescued_data STRING, source_file STRING, ingested_at TIMESTAMP
)
COMMENT 'Bronze: premium bordereaux exactly as landed in the raw volume (CSV), with source file and ingestion time.'
""")

# COMMAND ----------

# MAGIC %md ## 3 · Silver: trusted, checked and governed

# COMMAND ----------

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {FQ}.claims_genai_checks (
  claim_id STRING,
  ai_peril STRING COMMENT 'Peril inferred from the free text by ai_classify.',
  loss_description_masked STRING COMMENT 'Free text with personal data redacted by ai_mask.',
  peril_consistent BOOLEAN COMMENT 'The coded cause of loss agrees with the peril in the description.',
  pii_detected BOOLEAN COMMENT 'ai_mask found personal data (names, phone numbers, emails) in the free text.'
)
COMMENT 'Gen AI data-quality checks on the newest claims: peril inferred from the description (ai_classify) and personal data (ai_mask).'
""")

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {FQ}.silver_claims (
  claim_id STRING, policy_id STRING, line_of_business STRING, region STRING,
  loss_date DATE COMMENT 'Date the loss event happened.',
  report_date DATE COMMENT 'Date the claim was reported to the insurer. The daily loss ratio uses this date.',
  cause_of_loss STRING COMMENT 'Peril that caused the loss as coded by the handler (e.g. Hail, Collision, Bodily Injury).',
  incurred_loss DOUBLE COMMENT 'Paid loss plus case reserve for the claim (EUR), before recoveries.',
  paid_loss DOUBLE, case_reserve DOUBLE, claim_status STRING, currency STRING,
  event_tag STRING COMMENT 'Named event the claim belongs to, null for attritional claims.',
  large_loss_flag BOOLEAN COMMENT 'True when incurred loss is EUR 250k or more.',
  cat_event_flag BOOLEAN COMMENT 'True when the claim belongs to a catastrophe event.',
  loss_description STRING MASK {FQ}.lrc_mask_free_text COMMENT 'Free text typed at first notice of loss (masked for non-PII readers).',
  genai_checked BOOLEAN COMMENT 'True when the Gen AI checks ran on this claim (the newest claims, see MAX_AI_CLAIMS).',
  ai_peril STRING COMMENT 'Peril inferred from the free text by ai_classify.',
  peril_consistent BOOLEAN COMMENT 'Gen AI: the coded cause of loss agrees with the peril in the description.',
  pii_detected BOOLEAN COMMENT 'Gen AI: ai_mask found personal data (names, phone numbers, emails) in the free text.',
  loss_description_masked STRING COMMENT 'Free text with personal data redacted by ai_mask.',
  source_system STRING, source_file STRING, ingested_at TIMESTAMP
)
WITH ROW FILTER {FQ}.lrc_region_filter ON (region)
COMMENT 'Silver: one row per claim (latest version) with rule-based and Gen AI data-quality checks. Row filter by region; free text masked for non-PII readers.'
""")

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {FQ}.silver_premium (
  as_of_date DATE COMMENT 'Day the premium was earned.',
  line_of_business STRING, region STRING,
  earned_premium DOUBLE COMMENT 'Premium earned on the day (EUR).',
  currency STRING, bordereau_id STRING, source_file STRING
)
COMMENT 'Silver: earned premium per day, line of business and region from the bordereaux (latest file wins).'
""")

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {FQ}.dq_claims_issues (
  claim_id STRING, report_date DATE, line_of_business STRING, region STRING, cause_of_loss STRING,
  ai_peril STRING, incurred_loss DOUBLE, loss_description_masked STRING,
  check_name STRING COMMENT 'peril_mismatch, pii_in_free_text, negative_amount, loss_after_report or non_eur_currency.',
  check_type STRING COMMENT 'Gen AI or Rule.',
  severity STRING,
  ai_explanation STRING COMMENT 'Two-sentence explanation and suggested fix written by ai_query.'
)
COMMENT 'One row per data-quality issue on the Gen AI-checked claims: Gen AI checks and rule-based checks, each with a plain-English explanation and suggested fix written by ai_query (personal data already masked).'
""")

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {FQ}.dq_daily_scorecard (
  report_date DATE, check_name STRING, check_type STRING, severity STRING,
  issues BIGINT COMMENT 'Claims with this issue on the day.',
  records_checked BIGINT COMMENT 'Claims checked on the day.',
  pass_rate DOUBLE COMMENT '1 - issues / records_checked.'
)
COMMENT 'Daily data-quality scorecard: records checked, issues and pass rate per check (rules and Gen AI). Read by the dashboard, the Genie Agent and the Genie One brief.'
""")

# COMMAND ----------

# MAGIC %md ## 4 · Gold: the daily loss run

# COMMAND ----------

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {FQ}.gold_daily_loss_run (
  as_of_date DATE COMMENT 'Report date (the day losses hit the books).',
  line_of_business STRING, region STRING,
  earned_premium DOUBLE COMMENT 'Premium earned on the day (EUR).',
  incurred_loss DOUBLE COMMENT 'Incurred loss reported on the day (EUR).',
  paid_loss DOUBLE, case_reserve DOUBLE, claim_count BIGINT,
  large_loss_incurred DOUBLE, large_loss_count BIGINT, cat_incurred DOUBLE
)
COMMENT 'Gold: incurred loss on the date reported and earned premium per day × line of business × region. The metric views read this table. Claims with a negative amount or non-EUR currency are excluded until fixed.'
""")

# COMMAND ----------

# MAGIC %md ## 5 · Check: the empty tables and their policies

# COMMAND ----------

display(spark.sql(f"""
  SELECT table_name, table_type, comment FROM `{CATALOG}`.information_schema.tables
  WHERE table_schema = '{SCHEMA}' AND table_name IN ({', '.join(repr(t) for t in BRONZE_TABLES + SILVER_TABLES + GOLD_TABLES)})
  ORDER BY CASE WHEN table_name LIKE 'bronze%' THEN 1 WHEN table_name LIKE 'gold%' THEN 3 ELSE 2 END, table_name"""))
pol = [(r[0], r[1]) for r in spark.sql(f"DESCRIBE TABLE EXTENDED {FQ}.silver_claims").collect()
       if any(k in (r[0] or "") for k in ("Row Filter", "Column Mask"))]
print("silver_claims policies:", pol)
