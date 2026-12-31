-- 064_allow_self_revoke_proposed_adjustment.sql
-- Keep strict 4-eyes (Maker != Checker) for APPROVED and REJECTED adjustments,
-- while allowing a proposer to immediately undo/revoke (Hoàn tác) their own
-- PROPOSED adjustment (matching the original intent in fnRevokePunchAdjustment).

BEGIN;

ALTER TABLE hr."corePunchAdjustment"
    DROP CONSTRAINT IF EXISTS "corePunchAdjustment_check1";

ALTER TABLE hr."corePunchAdjustment"
    ADD CONSTRAINT "corePunchAdjustment_check1"
    CHECK (
        "statusCode"::text = 'REVOKED'::text
        OR "decidedBy" IS NULL
        OR lower(btrim("decidedBy"::text)) <> lower(btrim("proposedBy"::text))
    );

COMMIT;
