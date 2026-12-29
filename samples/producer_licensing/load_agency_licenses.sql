-- Run in a test database loaded with reload_walkthrough.sql.
-- Adds fictional agency license lines and their open LOAs to the existing fixture.
SET NOCOUNT ON;
SET XACT_ABORT ON;

DECLARE @source VARCHAR(50) = 'SYN_AGENCY_LICENSE';
DECLARE @loaded_at DATETIME = GETUTCDATE();
DECLARE @licenses_inserted INT, @loas_inserted INT;
DECLARE @licenses TABLE (
    producer_user_id VARCHAR(50) NOT NULL,
    license_id BIGINT PRIMARY KEY,
    jurisdiction VARCHAR(2) NOT NULL,
    license_type VARCHAR(50) NOT NULL,
    license_number VARCHAR(50) NOT NULL,
    resident CHAR(1) NOT NULL,
    loa_code VARCHAR(30) NOT NULL
);

INSERT INTO @licenses (producer_user_id, license_id, jurisdiction, license_type, license_number, resident, loa_code)
VALUES
    ('10000643', 8100000001, 'AL', 'LTP_AL_SYN_AGENCY', 'SYN-AGENCY-AL-001', 'Y', 'LOA_AL_A'),
    ('10000643', 8100000002, 'CA', 'LTP_CA_SYN_AGENCY', 'SYN-AGENCY-CA-002', 'N', 'LOA_CA_SYN_LIFE'),
    ('10000157', 8100000003, 'TX', 'LTP_TX_SYN_AGENCY', 'SYN-AGENCY-TX-003', 'Y', 'LOA_TX_SYN_PC'),
    ('10000113', 8100000004, 'FL', 'LTP_FL_SYN_AGENCY', 'SYN-AGENCY-FL-004', 'Y', 'LOA_FL_SYN_HEALTH'),
    ('10000049', 8100000005, 'GA', 'LTP_GA_SYN_AGENCY', 'SYN-AGENCY-GA-005', 'Y', 'LOA_GA_SYN_PC'),
    ('10000774', 8100000006, 'NC', 'LTP_NC_SYN_AGENCY', 'SYN-AGENCY-NC-006', 'Y', 'LOA_NC_SYN_LIFE'),
    ('10001063', 8100000007, 'NY', 'LTP_NY_SYN_AGENCY', 'SYN-AGENCY-NY-007', 'Y', 'LOA_NY_SYN_HEALTH'),
    ('10000522', 8100000008, 'VA', 'LTP_VA_SYN_AGENCY', 'SYN-AGENCY-VA-008', 'Y', 'LOA_VA_SYN_PC'),
    ('10000142', 8100000009, 'AL', 'LTP_AL_SYN_AGENCY', 'SYN-AGENCY-AL-009', 'Y', 'LOA_AL_SYN_LIFE'),
    ('10000371', 8100000010, 'CA', 'LTP_CA_SYN_AGENCY', 'SYN-AGENCY-CA-010', 'Y', 'LOA_CA_SYN_PC'),
    ('10000409', 8100000011, 'TX', 'LTP_TX_SYN_AGENCY', 'SYN-AGENCY-TX-011', 'Y', 'LOA_TX_SYN_HEALTH'),
    ('10001089', 8100000012, 'FL', 'LTP_FL_SYN_AGENCY', 'SYN-AGENCY-FL-012', 'Y', 'LOA_FL_SYN_LIFE'),
    ('10000439', 8100000013, 'VA', 'LTP_VA_SYN_AGENCY', 'SYN-AGENCY-VA-013', 'Y', 'LOA_VA_SYN_HEALTH');

BEGIN TRY
    BEGIN TRANSACTION;

    IF EXISTS (
        SELECT 1 FROM @licenses AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dbo.PRODUCER_KEY AS k WITH (HOLDLOCK)
            WHERE k.PRODUCER_USERID_C = s.producer_user_id AND k.PRODUCER_IND_ID = 1002
        )
    )
        THROW 51001, 'Expected agency producer keys are missing. Use the loaded walkthrough fixture.', 1;

    IF EXISTS (
        SELECT 1 FROM @licenses AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dbo.RegEd_LOA_Codes_Licenses AS m WITH (HOLDLOCK)
            WHERE m.[State] = s.jurisdiction AND m.RegEd_LOA_Codes = s.loa_code AND m.Producer_Type = 'Agency'
        )
    )
        THROW 51002, 'Expected RegEd Agency mappings are missing. Use the loaded walkthrough fixture.', 1;

    -- LOAs join on the license ID alone, so check for collisions across all producers.
    IF EXISTS (
        SELECT 1 FROM @licenses AS s
        JOIN dbo.PRODUCER_LICENSES AS l WITH (TABLOCKX, HOLDLOCK) ON l.AGENT_AGENCY_LIC_ID_C = s.license_id
        WHERE l.PRODUCER_USERID_C <> s.producer_user_id
           OR ISNULL(l.LIC_JURIS_ID_C, '') <> s.jurisdiction
           OR ISNULL(l.LICENSE_NO_C, '') <> s.license_number
           OR ISNULL(l.INSERTED_BY, '') <> @source
    )
        THROW 51003, 'A synthetic agency license ID conflicts with an existing license.', 1;

    IF EXISTS (
        SELECT 1 FROM @licenses AS s
        JOIN dbo.PRODUCER_LOA AS c WITH (TABLOCKX, HOLDLOCK) ON c.AGENT_AGENCY_LIC_ID_C = s.license_id
        WHERE ISNULL(c.PROMPT_BUS_CODE, '') <> s.loa_code
           OR ISNULL(c.INSERTED_BY, '') <> @source
           OR c.AGENT_AGENCY_APPOINTMENT_ID_C IS NOT NULL
           OR c.END_DATE IS NOT NULL
    )
        THROW 51004, 'A synthetic agency license ID conflicts with an existing LOA.', 1;

    INSERT INTO dbo.PRODUCER_LICENSES (
        MODIFIED_TIME, MODIFIED_BY, INSERTED_TIME, INSERTED_BY, PRODUCER_USERID_C, AGENT_AGENCY_LIC_ID_C,
        LIC_JURIS_ID_C, LICENSE_TYPE_C, LICENSE_NO_C, RESI_JURIS_I, TRAN_EFT_DATE_D, LIC_STATUS_C,
        RENEWAL_DATE_D, ORG_LIC_EFF_DATE_D, HOME_STATE_C, DO_NOT_RENEW_I, LIC_NOTES
    )
    SELECT @loaded_at, @source, @loaded_at, @source, s.producer_user_id, s.license_id,
           s.jurisdiction, s.license_type, s.license_number, s.resident, '2025-12-01', 7013,
           '2027-01-01', '2025-12-01', s.resident, 'N', 'Synthetic agency license for the walkthrough'
    FROM @licenses AS s
    WHERE NOT EXISTS (
        SELECT 1 FROM dbo.PRODUCER_LICENSES AS l WHERE l.AGENT_AGENCY_LIC_ID_C = s.license_id
    );
    SET @licenses_inserted = @@ROWCOUNT;

    INSERT INTO dbo.PRODUCER_LOA (
        MODIFIED_TIME, MODIFIED_BY, INSERTED_TIME, INSERTED_BY, AGENT_AGENCY_LIC_ID_C, PROMPT_BUS_CODE
    )
    SELECT @loaded_at, @source, @loaded_at, @source, s.license_id, s.loa_code
    FROM @licenses AS s
    WHERE NOT EXISTS (
        SELECT 1 FROM dbo.PRODUCER_LOA AS c WHERE c.AGENT_AGENCY_LIC_ID_C = s.license_id
    );
    SET @loas_inserted = @@ROWCOUNT;

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;

SELECT @licenses_inserted AS agency_license_rows_inserted, @loas_inserted AS agency_loa_rows_inserted;
