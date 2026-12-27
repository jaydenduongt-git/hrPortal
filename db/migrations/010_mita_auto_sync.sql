-- 010_mita_auto_sync.sql
-- In-App Control + Background LAN Auto-Sync for MITACOSQL -> PostgreSQL 18.
-- Strictly READ-ONLY against MITACOSQL; zero writes to MITA ever.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Lightweight source fingerprint tracking (per MITA source table)
CREATE TABLE IF NOT EXISTS hr."coreMitaSourceFingerprint" (
    "sourceTable"      VARCHAR(80) PRIMARY KEY,
    "maxId"            BIGINT,
    "rowCount"         BIGINT NOT NULL DEFAULT 0,
    "sourceChecksum"   VARCHAR(64),
    "checkedDate"      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    "lastChangedDate"  TIMESTAMPTZ
);

-- 2. DB-backed sync request queue (written ONLY via fnRequestMitaSync RPC)
CREATE TABLE IF NOT EXISTS hr."coreMitaSyncRequest" (
    "requestId"       BIGSERIAL PRIMARY KEY,
    "requestedBy"     VARCHAR(120) NOT NULL,
    "requestedRole"   VARCHAR(30) NOT NULL,
    "reason"          TEXT,
    "statusCode"      VARCHAR(20) NOT NULL DEFAULT 'PENDING'
                      CHECK ("statusCode" IN ('PENDING', 'CLAIMED', 'OK', 'FAILED', 'COALESCED')),
    "changedSources"  TEXT,
    "requestedDate"   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    "claimedDate"     TIMESTAMPTZ,
    "finishedDate"    TIMESTAMPTZ,
    "errorMessage"    TEXT
);

CREATE INDEX IF NOT EXISTS "ixMitaSyncRequestStatusDate"
    ON hr."coreMitaSyncRequest" ("statusCode", "requestedDate" DESC);

-- 3. Read-only views for the HR Portal UI (app/db.py queries vw* only)
CREATE OR REPLACE VIEW hr."vwMitaSyncStatus" AS
WITH hb AS (
    SELECT
        "heartbeatId",
        "agentName",
        "watermarkDate",
        "pushedCount",
        "status",
        "reportedDate"
    FROM hr."coreAgentHeartbeat"
    ORDER BY "reportedDate" DESC, "heartbeatId" DESC
    LIMIT 1
),
req AS (
    SELECT
        "requestId",
        "requestedBy",
        "requestedRole",
        "statusCode",
        "changedSources",
        "requestedDate",
        "claimedDate",
        "finishedDate",
        "errorMessage"
    FROM hr."coreMitaSyncRequest"
    ORDER BY "requestedDate" DESC, "requestId" DESC
    LIMIT 1
),
active_req AS (
    SELECT
        "requestId",
        "statusCode",
        "requestedBy",
        "requestedDate"
    FROM hr."coreMitaSyncRequest"
    WHERE "statusCode" IN ('PENDING', 'CLAIMED')
    ORDER BY "requestedDate" ASC, "requestId" ASC
    LIMIT 1
),
sr AS (
    SELECT
        "syncRunId",
        "sourceTable",
        "statusCode",
        "sourceRowCount",
        "insertedCount",
        "updatedCount",
        "finishedDate"
    FROM hr."coreMitaSyncRun"
    ORDER BY "syncRunId" DESC
    LIMIT 1
),
fp AS (
    SELECT
        COUNT(*)::INTEGER AS "fingerprintCount",
        MAX("checkedDate") AS "lastProbeCheckedDate"
    FROM hr."coreMitaSourceFingerprint"
)
SELECT
    hb."heartbeatId" AS "lastHeartbeatId",
    hb."agentName" AS "lastAgentName",
    hb."watermarkDate" AS "lastWatermarkDate",
    COALESCE(hb."pushedCount", 0) AS "lastPushedCount",
    hb."status" AS "lastAgentStatus",
    hb."reportedDate" AS "lastHeartbeatDate",
    CASE
        WHEN hb."reportedDate" IS NULL THEN NULL
        ELSE GREATEST(0, ROUND(EXTRACT(EPOCH FROM (NOW() - hb."reportedDate")) / 60.0)::INTEGER)
    END AS "ageMinutes",
    CASE
        WHEN hb."reportedDate" IS NULL THEN 'RED'::VARCHAR(10)
        WHEN hb."status" = 'ERROR' THEN 'RED'::VARCHAR(10)
        WHEN NOW() - hb."reportedDate" < INTERVAL '2 hours' THEN 'GREEN'::VARCHAR(10)
        WHEN NOW() - hb."reportedDate" <= INTERVAL '24 hours' THEN 'AMBER'::VARCHAR(10)
        ELSE 'RED'::VARCHAR(10)
    END AS "freshnessTier",
    (active_req."requestId" IS NOT NULL) AS "isSyncActive",
    active_req."requestId" AS "activeRequestId",
    active_req."statusCode" AS "activeRequestStatus",
    active_req."requestedBy" AS "activeRequestBy",
    active_req."requestedDate" AS "activeRequestDate",
    req."requestId" AS "lastRequestId",
    req."statusCode" AS "lastRequestStatus",
    req."requestedBy" AS "lastRequestBy",
    req."requestedDate" AS "lastRequestDate",
    req."finishedDate" AS "lastRequestFinishedDate",
    req."changedSources" AS "lastRequestChangedSources",
    req."errorMessage" AS "lastRequestError",
    sr."syncRunId" AS "lastSyncRunId",
    sr."sourceTable" AS "lastSyncSourceTable",
    sr."statusCode" AS "lastSyncStatusCode",
    sr."sourceRowCount" AS "lastSyncRowCount",
    sr."insertedCount" AS "lastSyncInsertedCount",
    sr."updatedCount" AS "lastSyncUpdatedCount",
    sr."finishedDate" AS "lastSyncFinishedDate",
    fp."fingerprintCount",
    fp."lastProbeCheckedDate"
FROM fp
LEFT JOIN hb ON TRUE
LEFT JOIN req ON TRUE
LEFT JOIN active_req ON TRUE
LEFT JOIN sr ON TRUE;

CREATE OR REPLACE VIEW hr."vwMitaSyncRuns" AS
SELECT
    "syncRunId",
    "sourceTable",
    "scopeStartDate",
    "scopeEndDate",
    "sourceRowCount",
    "insertedCount",
    "updatedCount",
    "missingCount",
    "statusCode",
    "errorMessage",
    "startedDate",
    "finishedDate"
FROM hr."coreMitaSyncRun"
ORDER BY "syncRunId" DESC
LIMIT 20;

CREATE OR REPLACE VIEW hr."vwMitaSyncRequests" AS
SELECT
    "requestId",
    "requestedBy",
    "requestedRole",
    "reason",
    "statusCode",
    "changedSources",
    "requestedDate",
    "claimedDate",
    "finishedDate",
    "errorMessage"
FROM hr."coreMitaSyncRequest"
ORDER BY "requestId" DESC
LIMIT 20;

CREATE OR REPLACE VIEW hr."vwMitaSourceFingerprints" AS
SELECT
    "sourceTable",
    "maxId",
    "rowCount",
    "sourceChecksum",
    "checkedDate",
    "lastChangedDate"
FROM hr."coreMitaSourceFingerprint"
ORDER BY "sourceTable" ASC;

-- 4. SECURITY DEFINER RPC to request a background sync (rate-limited 1 req / 5 min)
CREATE OR REPLACE FUNCTION hr."fnRequestMitaSync"(
    p_actor_email VARCHAR,
    p_actor_role  VARCHAR,
    p_reason      TEXT DEFAULT 'MANUAL_UI'
)
RETURNS TABLE (
    "requestId"     BIGINT,
    "statusCode"    VARCHAR,
    "coalesced"     BOOLEAN,
    "requestedDate" TIMESTAMPTZ,
    "message"       TEXT
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30);
    v_email     VARCHAR(120);
    v_existing  RECORD;
    v_new_id    BIGINT;
    v_now       TIMESTAMPTZ;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));

    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % is not permitted to request MITA sync.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Actor email is required to request MITA sync.'
            USING ERRCODE = '22023';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended('hr_request_mita_sync', 0));
    v_now := clock_timestamp();

    SELECT r."requestId", r."statusCode", r."requestedDate"
      INTO v_existing
    FROM hr."coreMitaSyncRequest" r
    WHERE r."statusCode" IN ('PENDING', 'CLAIMED')
       OR (
           r."statusCode" IN ('OK', 'FAILED')
           AND r."requestedDate" >= v_now - INTERVAL '5 minutes'
       )
    ORDER BY r."requestedDate" DESC, r."requestId" DESC
    LIMIT 1;

    IF FOUND THEN
        RETURN QUERY SELECT
            v_existing."requestId",
            'COALESCED'::VARCHAR,
            TRUE,
            v_existing."requestedDate",
            ('Đã có yêu cầu đồng bộ #' || v_existing."requestId"::TEXT
             || ' (' || v_existing."statusCode" || '). Giới hạn 1 lần / 5 phút.')::TEXT;
        RETURN;
    END IF;

    INSERT INTO hr."coreMitaSyncRequest" (
        "requestedBy", "requestedRole", "reason", "statusCode", "requestedDate"
    )
    VALUES (
        v_email, v_role, NULLIF(TRIM(COALESCE(p_reason, '')), ''), 'PENDING', v_now
    )
    RETURNING hr."coreMitaSyncRequest"."requestId" INTO v_new_id;

    PERFORM pg_notify('mitaSync', v_new_id::TEXT);

    RETURN QUERY SELECT
        v_new_id,
        'PENDING'::VARCHAR,
        FALSE,
        v_now,
        ('Đã gửi yêu cầu đồng bộ #' || v_new_id::TEXT || ' tới dịch vụ nền LAN.')::TEXT;
END $$;

-- 5. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreMitaSourceFingerprint" TO hr_owner;
GRANT SELECT ON hr."coreMitaSyncRequest" TO hr_owner;
GRANT SELECT ON hr."coreMitaSyncRun" TO hr_owner;
GRANT SELECT ON hr."coreAgentHeartbeat" TO hr_owner;

ALTER VIEW hr."vwMitaSyncStatus" OWNER TO hr_owner;
ALTER VIEW hr."vwMitaSyncRuns" OWNER TO hr_owner;
ALTER VIEW hr."vwMitaSyncRequests" OWNER TO hr_owner;
ALTER VIEW hr."vwMitaSourceFingerprints" OWNER TO hr_owner;

GRANT SELECT ON hr."vwMitaSyncStatus" TO hr_app;
GRANT SELECT ON hr."vwMitaSyncRuns" TO hr_app;
GRANT SELECT ON hr."vwMitaSyncRequests" TO hr_app;
GRANT SELECT ON hr."vwMitaSourceFingerprints" TO hr_app;

GRANT SELECT, INSERT, UPDATE ON hr."coreMitaSourceFingerprint" TO hr_ingest;
GRANT SELECT, INSERT, UPDATE ON hr."coreMitaSyncRequest" TO hr_ingest;
GRANT USAGE, SELECT ON SEQUENCE hr."coreMitaSyncRequest_requestId_seq" TO hr_ingest;

GRANT SELECT, INSERT, UPDATE ON hr."coreMitaSyncRequest" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreMitaSyncRequest_requestId_seq" TO hr_adjust_owner;

ALTER FUNCTION hr."fnRequestMitaSync"(VARCHAR, VARCHAR, TEXT) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnRequestMitaSync"(VARCHAR, VARCHAR, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnRequestMitaSync"(VARCHAR, VARCHAR, TEXT) TO hr_portal_rw;
