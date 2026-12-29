-- One database for the production-like run, set up the way an administrator sets up Azure SQL for the app:
-- three logins, each with only what its job needs. Safe to run again.
--
--   catalog_loader   creates and fills the public ClinVar sample tables, once
--   catalog_reader   what the running app reads the source with: SELECT, and the right to see definitions
--   catalog_store    owns the schema that holds the app's own state (catalog, runs, conversations, word index)
--
-- $(LOCAL_PASSWORD) is filled in by sqlcmd from the environment of the service that runs this file.
IF DB_ID('ihub') IS NULL CREATE DATABASE ihub;
GO
-- Azure SQL allows snapshot isolation already; a SQL Server instance does once it is told to.
ALTER DATABASE ihub SET ALLOW_SNAPSHOT_ISOLATION ON;
GO
USE ihub;
GO
IF SUSER_ID('catalog_loader') IS NULL CREATE LOGIN catalog_loader WITH PASSWORD = '$(LOCAL_PASSWORD)', CHECK_POLICY = OFF;
IF SUSER_ID('catalog_reader') IS NULL CREATE LOGIN catalog_reader WITH PASSWORD = '$(LOCAL_PASSWORD)', CHECK_POLICY = OFF;
IF SUSER_ID('catalog_store') IS NULL CREATE LOGIN catalog_store WITH PASSWORD = '$(LOCAL_PASSWORD)', CHECK_POLICY = OFF;
IF USER_ID('catalog_loader') IS NULL CREATE USER catalog_loader FOR LOGIN catalog_loader;
IF USER_ID('catalog_reader') IS NULL CREATE USER catalog_reader FOR LOGIN catalog_reader;
IF USER_ID('catalog_store') IS NULL CREATE USER catalog_store FOR LOGIN catalog_store;
GO
-- The source: the grants of "Load and serve on Azure SQL" in the README.
IF SCHEMA_ID('clinvar_sample') IS NULL EXEC('CREATE SCHEMA clinvar_sample AUTHORIZATION dbo');
GO
GRANT CREATE TABLE TO catalog_loader;
GRANT ALTER, SELECT, INSERT, REFERENCES ON SCHEMA::clinvar_sample TO catalog_loader;
GRANT SELECT, VIEW DEFINITION ON SCHEMA::clinvar_sample TO catalog_reader;
GO
-- The store: a schema of its own, and what the app needs to create its tables and word index in it.
IF SCHEMA_ID('ihub') IS NULL EXEC('CREATE SCHEMA ihub AUTHORIZATION catalog_store');
GO
GRANT CREATE TABLE, CREATE FULLTEXT CATALOG TO catalog_store;
GO
