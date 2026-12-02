# Databricks notebook source
# MAGIC %md
# MAGIC # Truncate the bronze, silver and gold tables (first task of the job in step 06)
# MAGIC
# MAGIC Empties every medallion table so the job reloads them from the raw files. The tables, their columns, comments and
# MAGIC policies stay exactly as step 02 created them: `TRUNCATE` removes rows, not definitions.

# COMMAND ----------

# MAGIC %run ./00_setup

# COMMAND ----------

for t in BRONZE_TABLES + SILVER_TABLES + GOLD_TABLES:
    before = spark.sql(f"SELECT COUNT(*) FROM {FQ}.{t}").first()[0]
    spark.sql(f"TRUNCATE TABLE {FQ}.{t}")
    print(f"truncated {t} ({before:,} rows)")
