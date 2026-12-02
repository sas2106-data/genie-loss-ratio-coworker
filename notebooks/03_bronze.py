# Databricks notebook source
# MAGIC %md
# MAGIC # 03 · Bronze: load the raw files into the bronze tables
# MAGIC
# MAGIC Bronze keeps every record **as it landed**, plus where it came from. This notebook writes **only** to the bronze
# MAGIC tables created in step 02:
# MAGIC
# MAGIC | Table | From |
# MAGIC |---|---|
# MAGIC | `bronze_fnol` | `raw/claims_fnol/**` JSON, plus `source_file` and `ingested_at` |
# MAGIC | `bronze_premium` | `raw/premium_bordereaux/**` CSV, plus `source_file` and `ingested_at` |
# MAGIC
# MAGIC It loads **only files that are not in bronze yet**, so running it again after new files land adds just those files,
# MAGIC and running it twice adds nothing. The job in step 06 runs this same notebook after truncating the tables.

# COMMAND ----------

# MAGIC %run ./00_setup

# COMMAND ----------

# MAGIC %md ## 1 · Claims (first notice of loss), JSON lines

# COMMAND ----------

spark.sql(f"""
INSERT INTO {FQ}.bronze_fnol
  (claim_id, policy_id, line_of_business, region, loss_date, report_date, cause_of_loss, incurred_loss, paid_loss,
   case_reserve, claim_status, currency, event_tag, loss_description, source_system, _rescued_data, source_file, ingested_at)
SELECT claim_id, policy_id, line_of_business, region, loss_date, report_date, cause_of_loss, incurred_loss, paid_loss,
       case_reserve, claim_status, currency, event_tag, loss_description, source_system, _rescued_data,
       _metadata.file_path AS source_file, current_timestamp() AS ingested_at
FROM read_files('{RAW}/claims_fnol/', format => 'json',
                schemaHints => 'claim_id STRING, policy_id STRING, loss_date STRING, report_date STRING, incurred_loss DOUBLE, paid_loss DOUBLE, case_reserve DOUBLE, currency STRING')
WHERE _metadata.file_path NOT IN (SELECT DISTINCT source_file FROM {FQ}.bronze_fnol WHERE source_file IS NOT NULL)
""").show()

# COMMAND ----------

# MAGIC %md ## 2 · Premium bordereaux, CSV

# COMMAND ----------

spark.sql(f"""
INSERT INTO {FQ}.bronze_premium
  (bordereau_id, as_of_date, line_of_business, region, earned_premium, currency, _rescued_data, source_file, ingested_at)
SELECT bordereau_id, as_of_date, line_of_business, region, earned_premium, currency, _rescued_data,
       _metadata.file_path AS source_file, current_timestamp() AS ingested_at
FROM read_files('{RAW}/premium_bordereaux/', format => 'csv', header => true,
                schemaHints => 'bordereau_id STRING, as_of_date STRING, earned_premium DOUBLE')
WHERE _metadata.file_path NOT IN (SELECT DISTINCT source_file FROM {FQ}.bronze_premium WHERE source_file IS NOT NULL)
""").show()

# COMMAND ----------

# MAGIC %md ## 3 · Check what landed

# COMMAND ----------

display(spark.sql(f"""
  SELECT 'bronze_fnol' AS table_name, COUNT(*) AS records, COUNT(DISTINCT source_file) AS files FROM {FQ}.bronze_fnol
  UNION ALL
  SELECT 'bronze_premium', COUNT(*), COUNT(DISTINCT source_file) FROM {FQ}.bronze_premium"""))
display(spark.sql(f"SELECT * FROM {FQ}.bronze_fnol LIMIT 5"))

# COMMAND ----------

# MAGIC %md
# MAGIC Bronze has duplicates on purpose: some claims were resent in a later file. Silver keeps the latest version.

# COMMAND ----------

display(spark.sql(f"""
  SELECT COUNT(*) AS records, COUNT(DISTINCT claim_id) AS distinct_claims, COUNT(*) - COUNT(DISTINCT claim_id) AS resent_records
  FROM {FQ}.bronze_fnol"""))
