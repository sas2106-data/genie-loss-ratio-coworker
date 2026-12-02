# Databricks notebook source
# MAGIC %md
# MAGIC # 05 · Gold: the daily loss run
# MAGIC
# MAGIC This notebook reads **only silver** and writes **only** to `gold_daily_loss_run` (created in step 02): one row per
# MAGIC day, line of business and region, with the incurred loss on the date it was reported and the premium earned that
# MAGIC day. It is the single table the metric views (step 07) build the governed loss ratio on. Claims with a negative
# MAGIC amount or a non-EUR currency stay out of gold until they are fixed.

# COMMAND ----------

# MAGIC %run ./00_setup

# COMMAND ----------

spark.sql(f"""
INSERT OVERWRITE {FQ}.gold_daily_loss_run
  (as_of_date, line_of_business, region, earned_premium, incurred_loss, paid_loss, case_reserve, claim_count,
   large_loss_incurred, large_loss_count, cat_incurred)
WITH c AS (
  SELECT report_date AS as_of_date, line_of_business, region,
         SUM(incurred_loss) AS incurred_loss, SUM(paid_loss) AS paid_loss, SUM(case_reserve) AS case_reserve,
         COUNT(*) AS claim_count,
         SUM(CASE WHEN large_loss_flag THEN incurred_loss ELSE 0 END) AS large_loss_incurred,
         SUM(CASE WHEN large_loss_flag THEN 1 ELSE 0 END) AS large_loss_count,
         SUM(CASE WHEN cat_event_flag THEN incurred_loss ELSE 0 END) AS cat_incurred
  FROM {FQ}.silver_claims WHERE incurred_loss >= 0 AND currency = 'EUR' GROUP BY ALL
)
SELECT p.as_of_date, p.line_of_business, p.region, p.earned_premium,
       COALESCE(c.incurred_loss, 0) incurred_loss, COALESCE(c.paid_loss, 0) paid_loss, COALESCE(c.case_reserve, 0) case_reserve,
       COALESCE(c.claim_count, 0) claim_count, COALESCE(c.large_loss_incurred, 0) large_loss_incurred,
       COALESCE(c.large_loss_count, 0) large_loss_count, COALESCE(c.cat_incurred, 0) cat_incurred
FROM {FQ}.silver_premium p
LEFT JOIN c ON p.as_of_date = c.as_of_date AND p.line_of_business = c.line_of_business AND p.region = c.region
""")

# COMMAND ----------

display(spark.sql(f"""
  SELECT line_of_business, region,
         ROUND(SUM(IF(as_of_date > current_date() - 7,  incurred_loss, 0)) / NULLIF(SUM(IF(as_of_date > current_date() - 7,  earned_premium, 0)), 0), 3) AS lr_7d,
         ROUND(SUM(IF(as_of_date > current_date() - 30, incurred_loss, 0)) / NULLIF(SUM(IF(as_of_date > current_date() - 30, earned_premium, 0)), 0), 3) AS lr_30d,
         SUM(IF(as_of_date > current_date() - 7, claim_count, 0)) AS claims_7d
  FROM {FQ}.gold_daily_loss_run GROUP BY ALL ORDER BY lr_7d DESC"""))
