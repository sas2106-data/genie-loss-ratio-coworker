# Databricks notebook source
# MAGIC %md
# MAGIC # 04 · Silver: Gen AI data quality, rules and governance
# MAGIC
# MAGIC Silver is where the data becomes trustworthy. This notebook reads **only bronze** and writes **only** to the silver
# MAGIC tables created in step 02 (each one is overwritten with the current result):
# MAGIC
# MAGIC | Cell | Writes | How |
# MAGIC |---|---|---|
# MAGIC | 1 | (temporary view `claims_typed`) | typed columns, latest version of each claim |
# MAGIC | 2 | `claims_genai_checks` | **Gen AI**: `ai_classify` infers the peril from the free text, `ai_mask` finds personal data (newest ~2,000 claims only) |
# MAGIC | 3 | `silver_claims` | every claim with its Gen AI results; two **rules drop rows** (no claim id, report date in the future) |
# MAGIC | 4 | (checks) | the rule and Gen AI checks side by side: passed and failed per check |
# MAGIC | 5 | (governance) | what the row filter and column mask from step 02 do |
# MAGIC | 6 | `silver_premium` | earned premium per day, latest file wins; a non-positive premium drops the row |
# MAGIC | 7–8 | `dq_claims_issues`, `dq_daily_scorecard` | one row per issue with an `ai_query` explanation, and a daily pass rate |

# COMMAND ----------

# MAGIC %run ./00_setup

# COMMAND ----------

# MAGIC %md ## 1 · Typed, de-duplicated claims (temporary view)

# COMMAND ----------

spark.sql(f"""
CREATE OR REPLACE TEMPORARY VIEW claims_typed
AS SELECT claim_id, policy_id, line_of_business, region,
          CAST(loss_date AS DATE) AS loss_date, CAST(report_date AS DATE) AS report_date,
          cause_of_loss, incurred_loss, paid_loss, case_reserve, claim_status, currency, event_tag,
          loss_description, source_system, source_file, ingested_at
FROM {FQ}.bronze_fnol
QUALIFY ROW_NUMBER() OVER (PARTITION BY claim_id ORDER BY ingested_at DESC, source_file DESC) = 1
""")
display(spark.sql("SELECT COUNT(*) AS claims_latest_version FROM claims_typed"))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 2 · Gen AI checks on the free text
# MAGIC `ai_classify` reads each description and picks the peril; the coded cause of loss must agree with it. `ai_mask`
# MAGIC redacts names, phone numbers and emails: if the masked text differs from the original, personal data was typed in.
# MAGIC This cell calls the model about 2,000 times, so it takes a few minutes.

# COMMAND ----------

spark.sql(f"""
INSERT OVERWRITE {FQ}.claims_genai_checks (claim_id, ai_peril, loss_description_masked, peril_consistent, pii_detected)
WITH recent AS (
  SELECT * FROM claims_typed
  WHERE claim_id IS NOT NULL AND report_date <= current_date()
    AND report_date >= date_sub(current_date(), {int(AI_LOOKBACK_DAYS)})
  QUALIFY ROW_NUMBER() OVER (ORDER BY report_date DESC, claim_id) <= {int(MAX_AI_CLAIMS)}
),
ai AS (
  SELECT claim_id, cause_of_loss, loss_description,
         ai_classify(loss_description, ARRAY('hail', 'fire', 'flood', 'storm or wind', 'water damage', 'theft',
                                             'vehicle collision', 'bodily injury', 'third-party property damage',
                                             'professional error', 'product defect', 'cargo damage', 'cargo theft',
                                             'vessel collision', 'heavy weather at sea')) AS ai_peril,
         ai_mask(loss_description, ARRAY('person', 'phone number', 'email')) AS loss_description_masked
  FROM recent
)
SELECT claim_id, ai_peril, loss_description_masked,
       CASE ai_peril
         WHEN 'hail' THEN cause_of_loss IN ('Hail', 'Weather')
         WHEN 'fire' THEN cause_of_loss IN ('Fire', 'Product Liability')
         WHEN 'flood' THEN cause_of_loss = 'Flood'
         WHEN 'storm or wind' THEN cause_of_loss IN ('Storm/Wind', 'Weather', 'Heavy Weather')
         WHEN 'water damage' THEN cause_of_loss IN ('Water Damage', 'Cargo Damage')
         WHEN 'theft' THEN cause_of_loss IN ('Theft', 'Cargo Theft')
         WHEN 'vehicle collision' THEN cause_of_loss IN ('Collision', 'Third-Party PD', 'Third-Party BI')
         WHEN 'bodily injury' THEN cause_of_loss IN ('Bodily Injury', 'Third-Party BI')
         WHEN 'third-party property damage' THEN cause_of_loss IN ('Property Damage', 'Third-Party PD', 'Product Liability')
         WHEN 'professional error' THEN cause_of_loss IN ('Professional Error', 'Property Damage')
         WHEN 'product defect' THEN cause_of_loss = 'Product Liability'
         WHEN 'cargo damage' THEN cause_of_loss IN ('Cargo Damage', 'Heavy Weather', 'Water Damage')
         WHEN 'cargo theft' THEN cause_of_loss = 'Cargo Theft'
         WHEN 'vessel collision' THEN cause_of_loss = 'Vessel Collision'
         WHEN 'heavy weather at sea' THEN cause_of_loss = 'Heavy Weather'
         ELSE TRUE END                                AS peril_consistent,
       loss_description_masked <> loss_description   AS pii_detected
FROM ai
""")
display(spark.sql(f"""
  SELECT COUNT(*) AS checked_by_gen_ai, COUNT_IF(NOT peril_consistent) AS cause_code_contradicts_text,
         COUNT_IF(pii_detected) AS personal_data_in_text FROM {FQ}.claims_genai_checks"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 3 · Silver claims
# MAGIC Every claim with its Gen AI results and two flags. Two rules **drop** the row (no claim id, report date in the
# MAGIC future); the other checks only **record** the issue, so a handler can fix it.

# COMMAND ----------

spark.sql(f"""
INSERT OVERWRITE {FQ}.silver_claims
  (claim_id, policy_id, line_of_business, region, loss_date, report_date, cause_of_loss, incurred_loss, paid_loss,
   case_reserve, claim_status, currency, event_tag, large_loss_flag, cat_event_flag, loss_description, genai_checked,
   ai_peril, peril_consistent, pii_detected, loss_description_masked, source_system, source_file, ingested_at)
SELECT c.claim_id, c.policy_id, c.line_of_business, c.region, c.loss_date, c.report_date,
       c.cause_of_loss, c.incurred_loss, c.paid_loss, c.case_reserve, c.claim_status, c.currency, c.event_tag,
       c.incurred_loss >= 250000 AS large_loss_flag, c.event_tag = 'Hailstorm DACH' AS cat_event_flag,
       c.loss_description,
       g.claim_id IS NOT NULL AS genai_checked, g.ai_peril, g.peril_consistent, g.pii_detected, g.loss_description_masked,
       c.source_system, c.source_file, c.ingested_at
FROM claims_typed c
LEFT JOIN {FQ}.claims_genai_checks g USING (claim_id)
WHERE c.claim_id IS NOT NULL                 -- rule has_claim_id: drop
  AND c.report_date <= current_date()        -- rule report_not_future: drop
""")
display(spark.sql(f"SELECT COUNT(*) AS claims_in_silver, COUNT_IF(genai_checked) AS checked_by_gen_ai FROM {FQ}.silver_claims"))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 4 · Data-quality checks, rules and Gen AI side by side
# MAGIC The two "drop" rules are counted on the typed claims (before silver); the others on `silver_claims`.

# COMMAND ----------

display(spark.sql(f"""
  SELECT 'has_claim_id' AS check_name, 'Rule · drops row' AS check_type,
         COUNT_IF(claim_id IS NOT NULL) AS passed, COUNT_IF(claim_id IS NULL) AS failed FROM claims_typed
  UNION ALL
  SELECT 'report_not_future', 'Rule · drops row',
         COUNT_IF(report_date <= current_date()), COUNT_IF(report_date > current_date()) FROM claims_typed
  UNION ALL
  SELECT 'loss_before_report', 'Rule · recorded',
         COUNT_IF(loss_date <= report_date), COUNT_IF(loss_date > report_date) FROM {FQ}.silver_claims
  UNION ALL
  SELECT 'non_negative_amount', 'Rule · recorded',
         COUNT_IF(incurred_loss >= 0), COUNT_IF(incurred_loss < 0) FROM {FQ}.silver_claims
  UNION ALL
  SELECT 'currency_is_eur', 'Rule · recorded',
         COUNT_IF(currency = 'EUR'), COUNT_IF(currency <> 'EUR') FROM {FQ}.silver_claims
  UNION ALL
  SELECT 'genai_peril_matches_text', 'Gen AI · recorded',
         COUNT_IF(peril_consistent IS NOT FALSE), COUNT_IF(peril_consistent = FALSE) FROM {FQ}.silver_claims
  UNION ALL
  SELECT 'genai_no_personal_data', 'Gen AI · recorded',
         COUNT_IF(pii_detected IS NOT TRUE), COUNT_IF(pii_detected = TRUE) FROM {FQ}.silver_claims"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 5 · What the row filter and column mask do
# MAGIC Left: the raw text an authorised reader sees. Right: what any other analyst, Genie user or report sees. Below: how
# MAGIC many claims each claims-team group would see.

# COMMAND ----------

display(spark.sql(f"""
  SELECT claim_id, region, loss_description AS seen_by_pii_readers, {FQ}.lrc_redact(loss_description) AS seen_by_everyone_else
  FROM {FQ}.silver_claims WHERE loss_description RLIKE '@|\\\\+44' LIMIT 8"""))
display(spark.sql(f"""
  SELECT a.group_name, COUNT(*) AS claims_visible
  FROM {FQ}.silver_claims c JOIN {FQ}.lrc_region_access a ON a.region = c.region
  GROUP BY a.group_name ORDER BY a.group_name"""))

# COMMAND ----------

# MAGIC %md ## 6 · Silver premium (latest bordereau wins; a non-positive premium drops the row)

# COMMAND ----------

spark.sql(f"""
INSERT OVERWRITE {FQ}.silver_premium (as_of_date, line_of_business, region, earned_premium, currency, bordereau_id, source_file)
SELECT CAST(as_of_date AS DATE) AS as_of_date, line_of_business, region, earned_premium, currency, bordereau_id, source_file
FROM {FQ}.bronze_premium
WHERE earned_premium > 0                                  -- rule positive_premium: drop
QUALIFY ROW_NUMBER() OVER (PARTITION BY as_of_date, line_of_business, region ORDER BY ingested_at DESC) = 1
""")
display(spark.sql(f"""
  SELECT COUNT(*) AS premium_rows, COUNT_IF(currency <> 'EUR') AS non_eur_rows,
         (SELECT COUNT_IF(earned_premium <= 0) FROM {FQ}.bronze_premium) AS dropped_non_positive
  FROM {FQ}.silver_premium"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 7 · One row per issue, explained by Gen AI
# MAGIC `ai_query` writes a two-sentence explanation and fix for every issue, from the masked text only.

# COMMAND ----------

spark.sql(f"""
INSERT OVERWRITE {FQ}.dq_claims_issues
  (claim_id, report_date, line_of_business, region, cause_of_loss, ai_peril, incurred_loss, loss_description_masked,
   check_name, check_type, severity, ai_explanation)
WITH checked AS (SELECT * FROM {FQ}.silver_claims WHERE genai_checked),
issues AS (
  SELECT claim_id, report_date, line_of_business, region, cause_of_loss, ai_peril, incurred_loss,
         loss_description_masked, 'peril_mismatch' AS check_name, 'Gen AI' AS check_type, 'High' AS severity
  FROM checked WHERE NOT peril_consistent
  UNION ALL
  SELECT claim_id, report_date, line_of_business, region, cause_of_loss, ai_peril, incurred_loss,
         loss_description_masked, 'pii_in_free_text', 'Gen AI', 'High'
  FROM checked WHERE pii_detected
  UNION ALL
  SELECT claim_id, report_date, line_of_business, region, cause_of_loss, ai_peril, incurred_loss,
         loss_description_masked, 'negative_amount', 'Rule', 'Medium'
  FROM checked WHERE incurred_loss < 0
  UNION ALL
  SELECT claim_id, report_date, line_of_business, region, cause_of_loss, ai_peril, incurred_loss,
         loss_description_masked, 'loss_after_report', 'Rule', 'Medium'
  FROM checked WHERE loss_date > report_date
  UNION ALL
  SELECT claim_id, report_date, line_of_business, region, cause_of_loss, ai_peril, incurred_loss,
         loss_description_masked, 'non_eur_currency', 'Rule', 'Medium'
  FROM checked WHERE currency <> 'EUR'
)
SELECT *,
       ai_query('{LLM_ENDPOINT}',
         concat('You are a claims data-quality analyst at a P&C insurer. In at most two short sentences, explain the issue ',
                'and suggest the fix a claims handler should make. Do not invent facts. ',
                'Check failed: ', check_name, '. Coded cause of loss: ', cause_of_loss,
                '. Peril inferred from the description: ', coalesce(ai_peril, 'n/a'),
                '. Incurred amount: ', cast(round(incurred_loss, 0) AS STRING),
                '. Description (personal data masked): ', loss_description_masked)) AS ai_explanation
FROM issues
""")
display(spark.sql(f"""
  SELECT check_name, claim_id, line_of_business, region, cause_of_loss AS coded_cause, ai_peril AS peril_in_text,
         loss_description_masked, ai_explanation
  FROM {FQ}.dq_claims_issues WHERE check_type = 'Gen AI' LIMIT 10"""))

# COMMAND ----------

# MAGIC %md ## 8 · Daily scorecard

# COMMAND ----------

spark.sql(f"""
INSERT OVERWRITE {FQ}.dq_daily_scorecard (report_date, check_name, check_type, severity, issues, records_checked, pass_rate)
WITH checked AS (
  SELECT report_date, COUNT(*) AS records_checked FROM {FQ}.silver_claims WHERE genai_checked GROUP BY report_date
),
issues AS (
  SELECT report_date, check_name, check_type, severity, COUNT(DISTINCT claim_id) AS issues
  FROM {FQ}.dq_claims_issues GROUP BY ALL
)
SELECT i.report_date, i.check_name, i.check_type, i.severity, i.issues, c.records_checked,
       ROUND(1 - i.issues / c.records_checked, 4) AS pass_rate
FROM issues i JOIN checked c USING (report_date)
""")
display(spark.sql(f"""
  SELECT check_name, check_type, SUM(issues) AS claims_with_issue, ROUND(AVG(pass_rate), 4) AS avg_pass_rate
  FROM {FQ}.dq_daily_scorecard GROUP BY ALL ORDER BY claims_with_issue DESC"""))
