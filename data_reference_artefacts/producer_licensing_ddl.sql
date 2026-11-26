-- T-SQL DDL transcribed from seven supplied screenshots.
-- Run in the target database using a client supporting GO batch separators.
-- Tables are ordered to satisfy the visible foreign-key dependencies.
-- No additional primary keys, foreign keys, or indexes have been inferred.
-- ONLINE = ON and dynamic data masking are preserved from the source.
-- The script assumes these tables do not already exist.
-- Not executed against a SQL Server or Azure SQL instance.

-- ====================================================================
-- PRODUCER_IND
-- ====================================================================
CREATE TABLE [dbo].[PRODUCER_IND] (
    [PRODUCER_IND_ID]      INT IDENTITY (1001, 1) NOT NULL,
    [MODIFIED_TIME]        DATETIME NULL,
    [MODIFIED_BY]          VARCHAR (50) NULL,
    [INSERTED_TIME]        DATETIME NULL,
    [INSERTED_BY]          VARCHAR (50) NULL,
    [PRODUCER_SHORT_NAME]  VARCHAR (20) NULL,
    [PRODUCER_DESC]        VARCHAR (100) NULL,
    PRIMARY KEY CLUSTERED ([PRODUCER_IND_ID] ASC)
);
GO


-- ====================================================================
-- PRODUCER_KEY
-- ====================================================================
CREATE TABLE [dbo].[PRODUCER_KEY] (
    [PRODUCER_KEY_ID]    BIGINT IDENTITY (1, 1) NOT NULL,
    [MODIFIED_TIME]      DATETIME NULL,
    [MODIFIED_BY]        VARCHAR (50) NULL,
    [INSERTED_TIME]      DATETIME NULL,
    [INSERTED_BY]        VARCHAR (50) NULL,
    [PRODUCER_USERID_C]  VARCHAR (50) NOT NULL,
    [PRODUCER_IND_ID]    INT NOT NULL,
    PRIMARY KEY CLUSTERED ([PRODUCER_USERID_C] ASC)
);
GO


-- ====================================================================
-- PRODUCER_LICENSES
-- ====================================================================
CREATE TABLE [dbo].[PRODUCER_LICENSES] (
    [PRODUCER_LICENSES_ID]   BIGINT IDENTITY (1, 1) NOT NULL,
    [MODIFIED_TIME]          DATETIME NULL,
    [MODIFIED_BY]            VARCHAR (50) NULL,
    [INSERTED_TIME]          DATETIME NULL,
    [INSERTED_BY]            VARCHAR (50) NULL,
    [PRODUCER_USERID_C]      VARCHAR (50) NOT NULL,
    [AGENT_AGENCY_LIC_ID_C]  BIGINT NOT NULL,
    [LIC_JURIS_ID_C]         VARCHAR (2) NULL,
    [LICENSE_TYPE_C]         VARCHAR (50) NULL,
    [LICENSE_NO_C]           VARCHAR (50) NULL,
    [RESI_JURIS_I]           VARCHAR (1) NULL,
    [TRAN_EFT_DATE_D]        DATE NULL,
    [LIC_STATUS_C]           INT NULL,
    [RENEWAL_DATE_D]         DATE NULL,
    [ORG_LIC_EFF_DATE_D]     DATE NULL,
    [CE_RENEWAL_DATE_D]      DATE NULL,
    [TRAN_REQ_DATE_D]        DATE NULL,
    [LIC_TERM_DATE_D]        DATE NULL,
    [LIC_NOTES]              VARCHAR (400) NULL,
    [END_Z]                  DATE NULL,
    [HOME_STATE_C]           CHAR (1) NULL,
    [DO_NOT_RENEW_I]         CHAR (1) NULL,
    CONSTRAINT [PK_PRODUCER_LICENSES]
        PRIMARY KEY CLUSTERED ([PRODUCER_USERID_C] ASC, [AGENT_AGENCY_LIC_ID_C] ASC),
    CONSTRAINT [FK_PRODUCER_LICENSES_PRODUCER_USERID_C]
        FOREIGN KEY ([PRODUCER_USERID_C])
        REFERENCES [dbo].[PRODUCER_KEY] ([PRODUCER_USERID_C])
);
GO


-- ====================================================================
-- PRODUCER_LOA
-- ====================================================================
CREATE TABLE [dbo].[PRODUCER_LOA] (
    [PRODUCER_LOA_ID]                BIGINT IDENTITY (1, 1) NOT NULL,
    [MODIFIED_TIME]                  DATETIME NULL,
    [MODIFIED_BY]                    VARCHAR (50) NULL,
    [INSERTED_TIME]                  DATETIME NULL,
    [INSERTED_BY]                    VARCHAR (50) NULL,
    [AGENT_AGENCY_LIC_ID_C]          BIGINT NULL,
    [AGENT_AGENCY_APPOINTMENT_ID_C]  BIGINT NULL,
    [PROMPT_BUS_CODE]                VARCHAR (30) NULL,
    [END_DATE]                       DATE NULL
);
GO

CREATE NONCLUSTERED INDEX [PRODUCER_LOA_APNTID]
    ON [dbo].[PRODUCER_LOA] ([AGENT_AGENCY_APPOINTMENT_ID_C])
    INCLUDE (
        [AGENT_AGENCY_LIC_ID_C],
        [END_DATE],
        [INSERTED_BY],
        [INSERTED_TIME],
        [MODIFIED_BY],
        [MODIFIED_TIME],
        [PRODUCER_LOA_ID],
        [PROMPT_BUS_CODE]
    )
    WITH (ONLINE = ON);
GO

CREATE NONCLUSTERED INDEX [PRODUCER_LOA_APNTID_IDX2]
    ON [dbo].[PRODUCER_LOA] ([AGENT_AGENCY_APPOINTMENT_ID_C])
    INCLUDE ([PROMPT_BUS_CODE]);
GO

CREATE NONCLUSTERED INDEX [PRODUCER_LOA_LICID_IDX3]
    ON [dbo].[PRODUCER_LOA] ([AGENT_AGENCY_LIC_ID_C])
    INCLUDE ([PROMPT_BUS_CODE]);
GO

ALTER TABLE [dbo].[PRODUCER_LOA]
    ADD CONSTRAINT [UC_PRODUCER_LOA] UNIQUE (
        [AGENT_AGENCY_LIC_ID_C],
        [AGENT_AGENCY_APPOINTMENT_ID_C],
        [PROMPT_BUS_CODE],
        [END_DATE]
    );
GO


-- ====================================================================
-- RegEd_LOA_Codes_Licenses
-- ====================================================================
CREATE TABLE [dbo].[RegEd_LOA_Codes_Licenses] (
    [ID]                       INT IDENTITY (1, 1) NOT NULL,
    [State]                    VARCHAR (5) NULL,
    [ProductLine]              VARCHAR (50) NULL,
    [RegEd_LOA_Codes]          VARCHAR (50) NULL,
    [RegEd_Line_Of_Authority]  VARCHAR (200) NULL,
    [Producer_Type]            VARCHAR (20) NULL,
    PRIMARY KEY CLUSTERED ([ID] ASC)
);
GO

CREATE NONCLUSTERED INDEX [RegEd_LOA_LICID_IDX]
    ON [dbo].[RegEd_LOA_Codes_Licenses] ([ProductLine], [State])
    INCLUDE ([RegEd_LOA_Codes])
    WITH (ONLINE = ON);
GO


-- ====================================================================
-- AGENT_CONTRACTS
-- ====================================================================
-- The referenced column at the right edge of the photo is clipped.
-- Completed as PRODUCER_KEY.PRODUCER_USERID_C, the visible primary key.
CREATE TABLE [dbo].[AGENT_CONTRACTS] (
    [AGENT_CONTRACTS_ID]              BIGINT IDENTITY (1, 1) NOT NULL,
    [MODIFIED_TIME]                   DATETIME NULL,
    [MODIFIED_BY]                     VARCHAR (50) NULL,
    [INSERTED_TIME]                   DATETIME NULL,
    [INSERTED_BY]                     VARCHAR (50) NULL,
    [PRODUCER_USERID_C]               VARCHAR (50) NOT NULL,
    [AGENCY_INTERNAL_CODE_C]          VARCHAR (30) NULL,
    [AGENCY_CONTRACT_ID]              VARCHAR (100) NULL,
    [INDIVIDUAL_CONTRACT_ID]          VARCHAR (100) NULL,
    [INDIVIDUAL_CONTRACT_STATUS]      VARCHAR (100) NULL,
    [TYPE]                            VARCHAR (100) NULL,
    [START_DATE]                      DATE NULL,
    [TERMINATION_DATE]                DATE NULL,
    [PRINCIPAL_YN]                    CHAR (3) NULL,
    [TITLE_C]                         VARCHAR (50) NULL,
    [PRODUCTS]                        VARCHAR (4000) NULL,
    [LINE_OF_BUSINESS]                VARCHAR (4000) NULL,
    [PREFERRED_COMMUNICATION_METHOD]  VARCHAR (100) NULL,
    [LAST_MODIFIED_BY]                VARCHAR (100) NULL,
    [LAST_MODIFIED_DATE]              DATE NULL,
    [WRITING_COMPANY]                 VARCHAR (100) MASKED WITH (FUNCTION = 'default()') NULL,
    [CONTRACT_TYPE]                   VARCHAR (50) NULL,
    [CONTRACT_COMMENTS]               VARCHAR (MAX) NULL,
    CONSTRAINT [FK_AGENT_CONTRACTS_PRODUCER_USERID_C]
        FOREIGN KEY ([PRODUCER_USERID_C])
        REFERENCES [dbo].[PRODUCER_KEY] ([PRODUCER_USERID_C])
);
GO


-- ====================================================================
-- AGENCY_CONTRACTS
-- ====================================================================
CREATE TABLE [dbo].[AGENCY_CONTRACTS] (
    [AGENCY_CONTRACTING_ID]           BIGINT IDENTITY (1, 1) NOT NULL,
    [MODIFIED_TIME]                   DATETIME NULL,
    [MODIFIED_BY]                     VARCHAR (50) NULL,
    [INSERTED_TIME]                   DATETIME NULL,
    [INSERTED_BY]                     VARCHAR (50) NULL,
    [PRODUCER_USERID_C]               VARCHAR (50) NOT NULL,
    [AGENCY_CONTRACT_ID]              VARCHAR (100) NOT NULL,
    [CONTRACT_TYPE]                   VARCHAR (100) NULL,
    [FIRM_CONTRACT_STATUS]            VARCHAR (100) NULL,
    [START_DATE]                      DATE NULL,
    [TERMINATION_DATE]                DATE NULL,
    [PRODUCTS]                        VARCHAR (4000) NULL,
    [LINE_OF_BUSINESS]                VARCHAR (4000) NULL,
    [PREFERRED_COMMUNICATION_METHOD]  VARCHAR (100) NULL,
    [LAST_MODIFIED_BY]                VARCHAR (100) NULL,
    [LAST_MODIFIED_DATE]              DATE NULL,
    [WRITING_COMPANY]                 VARCHAR (100) NULL,
    [CONTRACT_TYPE_CUST2]             VARCHAR (50) NULL,
    CONSTRAINT [FK_AGENCY_CONTRACTING_PRODUCER_USERID_C]
        FOREIGN KEY ([PRODUCER_USERID_C])
        REFERENCES [dbo].[PRODUCER_KEY] ([PRODUCER_USERID_C])
);
GO

