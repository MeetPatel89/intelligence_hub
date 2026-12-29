export type WorkbenchQuery = { sql: string; dialect: string; question: string };
export type Sample = WorkbenchQuery & { name: string };

export type WorkbenchState = {
  query: WorkbenchQuery;
  inspecting: boolean;
  scope: string | null;
  revision: string | null;
  result: any;
  decisions: Record<string, string>; // An empty label means "not needed".
};

export function newWorkbench({ sql, dialect, question }: WorkbenchQuery): WorkbenchState {
  return { query: { sql, dialect, question }, inspecting: false, scope: null, revision: null, result: null, decisions: {} };
}

export function restoreWorkbench(key: string, initial: Sample): WorkbenchState {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "null");
    if (saved && [saved.sql, saved.dialect, saved.question].every(v => typeof v === "string")) return newWorkbench(saved);
  } catch { /* Unreadable browser storage can be replaced by the profile default. */ }
  return newWorkbench(initial);
}

export const findingKey = (f: { kind: string; title: string; spans: number[][] }) => JSON.stringify([f.kind, f.title, f.spans]);

export const LICENSING_SAMPLES: Sample[] = [
  {
    name: "Licensing variant 1 (T-SQL, LEFT JOIN, CASE EXISTS in WHERE)",
    dialect: "tsql",
    question: "Get licenses for producer A9906586 in Ohio with accident and health",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, loa.PROMPT_BUS_CODE, m.ProductLine
FROM dbo.PRODUCER_LICENSES l
JOIN dbo.PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
LEFT JOIN dbo.RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.[State] = l.LIC_JURIS_ID_C
WHERE l.PRODUCER_USERID_C = 'A9906586'
  AND l.LIC_JURIS_ID_C = 'OH'
  AND m.Producer_Type = CASE WHEN EXISTS (SELECT 1 FROM dbo.PRODUCER_KEY d
        WHERE d.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND d.PRODUCER_IND_ID = '1001')
      THEN 'Agent' ELSE 'Agency' END
  AND m.ProductLine IN ('AH')`,
  },
  {
    name: "Licensing variant 2 (CASE EXISTS moved into ON)",
    dialect: "tsql",
    question: "Get licenses for producer A9906586 in Ohio with accident and health",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, loa.PROMPT_BUS_CODE, m.ProductLine
FROM dbo.PRODUCER_LICENSES l
JOIN dbo.PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
LEFT JOIN dbo.RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.[State] = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE WHEN EXISTS (SELECT 1 FROM dbo.PRODUCER_KEY d
        WHERE d.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND d.PRODUCER_IND_ID = '1001')
      THEN 'Agent' ELSE 'Agency' END
WHERE l.PRODUCER_USERID_C = 'A9906586'
  AND l.LIC_JURIS_ID_C = 'OH'
  AND m.ProductLine IN ('AH')`,
  },
  {
    name: "Licensing variant 3 (inner join to key table, per-key-row CASE)",
    dialect: "tsql",
    question: "Get licenses for producer A9906586 in Ohio with accident and health",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, d.PRODUCER_IND_ID, m.ProductLine
FROM dbo.PRODUCER_LICENSES l
JOIN dbo.PRODUCER_KEY d ON d.PRODUCER_USERID_C = l.PRODUCER_USERID_C
JOIN dbo.PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN dbo.RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.[State] = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE d.PRODUCER_IND_ID WHEN '1001' THEN 'Agent' WHEN '1002' THEN 'Agency' END
WHERE l.PRODUCER_USERID_C = 'A9906586'
  AND l.LIC_JURIS_ID_C = 'OH'
  AND m.ProductLine IN ('AH')`,
  },
  {
    name: "Licensing variant 4 (pre-filtered derived table)",
    dialect: "tsql",
    question: "Get licenses for producer A9906586 in Ohio with accident and health",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, m.ProductLine
FROM (SELECT * FROM dbo.PRODUCER_LICENSES
      WHERE PRODUCER_USERID_C = 'A9906586' AND LIC_JURIS_ID_C = 'OH') l
JOIN dbo.PRODUCER_KEY d ON d.PRODUCER_USERID_C = l.PRODUCER_USERID_C
JOIN dbo.PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN dbo.RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.[State] = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE d.PRODUCER_IND_ID WHEN '1001' THEN 'Agent' WHEN '1002' THEN 'Agency' END
WHERE m.ProductLine IN ('AH')`,
  },
  {
    name: "Holder type as written by another team",
    dialect: "sqlite",
    question: "Holder type per license",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C,
  CASE WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY k
                    WHERE k.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND k.PRODUCER_IND_ID = '1001') THEN 'Agent'
       ELSE 'Agency' END AS holder_type
FROM PRODUCER_LICENSES l`,
  },
  {
    name: "Status names via CASE (value mapping)",
    dialect: "sqlite",
    question: "Active and suspended licenses",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.LIC_JURIS_ID_C,
  CASE l.LIC_STATUS WHEN 'A' THEN 'Active' WHEN 'S' THEN 'Suspended' WHEN 'T' THEN 'Terminated' END AS status_name
FROM PRODUCER_LICENSES l
WHERE l.LIC_STATUS IN ('A', 'S')`,
  },
  {
    name: "Two-column join (table1/table2 pattern)",
    dialect: "sqlite",
    question: "Active appointments with a license in the same state",
    sql: `SELECT a.APPOINTMENT_ID, a.STATE, a.STATUS, l.AGENT_AGENCY_LIC_ID_C, l.LIC_STATUS
FROM PRODUCER_APPOINTMENTS a
JOIN PRODUCER_LICENSES l
  ON a.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND a.STATE = l.LIC_JURIS_ID_C
WHERE a.STATUS = 'A'`,
  },
  {
    name: "Producers with their active licenses (LEFT JOIN, technical condition)",
    dialect: "sqlite",
    question: "Producers and their active licenses",
    sql: `SELECT p.PRODUCER_USERID_C, p.PRODUCER_NAME, l.AGENT_AGENCY_LIC_ID_C
FROM PRODUCERS p
LEFT JOIN PRODUCER_LICENSES l
  ON l.PRODUCER_USERID_C = p.PRODUCER_USERID_C AND l.LIC_STATUS = 'A'`,
  },
  {
    name: "COUNT(DISTINCT) over a fan-out join",
    dialect: "sqlite",
    question: "Licenses with LOAs by state",
    sql: `SELECT l.LIC_JURIS_ID_C, COUNT(DISTINCT l.AGENT_AGENCY_LIC_ID_C) AS licenses
FROM PRODUCER_LICENSES l
JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
GROUP BY l.LIC_JURIS_ID_C`,
  },
  {
    name: "Latest license per producer and state (CTE + ROW_NUMBER)",
    dialect: "sqlite",
    question: "Latest license per producer and state",
    sql: `WITH ranked AS (
  SELECT l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, l.AGENT_AGENCY_LIC_ID_C, l.LIC_STATUS,
         ROW_NUMBER() OVER (PARTITION BY l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C
                            ORDER BY l.AGENT_AGENCY_LIC_ID_C DESC) AS rn
  FROM PRODUCER_LICENSES l)
SELECT r.PRODUCER_USERID_C, r.LIC_JURIS_ID_C, r.AGENT_AGENCY_LIC_ID_C, r.LIC_STATUS
FROM ranked r
WHERE r.rn = 1`,
  },
  {
    name: "Appointments and licenses stacked (UNION ALL)",
    dialect: "sqlite",
    question: "All producer records by state",
    sql: `SELECT PRODUCER_USERID_C, STATE AS state_code, 'appointment' AS record_type FROM PRODUCER_APPOINTMENTS
UNION ALL
SELECT PRODUCER_USERID_C, LIC_JURIS_ID_C, 'license' FROM PRODUCER_LICENSES`,
  },
];
