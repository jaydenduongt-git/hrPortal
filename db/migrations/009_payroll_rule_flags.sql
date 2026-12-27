-- 009_payroll_rule_flags.sql
-- Store per-employee-day HR approval rule flags (allowEarly, allowLate, extraShiftFlag)
-- synced read-only from MITACOSQL.dbo.tbl_attendanceSchedDailyApproved so P0 recompute
-- runs 100% inside PostgreSQL with zero MSSQL dependency.

ALTER TABLE hr."corePayrollFinal"
    ADD COLUMN IF NOT EXISTS "allowEarly"     BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS "allowLate"      BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS "extraShiftFlag" BOOLEAN NOT NULL DEFAULT FALSE;

CREATE OR REPLACE VIEW hr."vwPayrollCurrent" AS
SELECT * FROM hr."corePayrollFinal" WHERE "isCurrent" = TRUE;

-- Update immutability trigger to also freeze allowEarly, allowLate, extraShiftFlag on SCD2 rows.
CREATE OR REPLACE FUNCTION hr."fnGuardPayrollFinalScd2Update"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NOT upper_inf(OLD."validPeriod") THEN
        RAISE EXCEPTION 'Cannot UPDATE closed SCD2 row payrollFinalId=%.', OLD."payrollFinalId" USING ERRCODE = '42501';
    END IF;
    IF upper_inf(NEW."validPeriod") THEN
        RAISE EXCEPTION 'SCD2 UPDATE on corePayrollFinal must close validPeriod upper bound.' USING ERRCODE = '42501';
    END IF;
    IF (OLD."payrollFinalId", OLD."employeeId", OLD."attendanceDate", OLD."shiftCode", OLD."totalWorkingMin", OLD."dayMin", OLD."nightMin", OLD."otMin", OLD."totalManDay", OLD."punchStatusFlag", OLD."allowEarly", OLD."allowLate", OLD."extraShiftFlag", OLD."versionNo", OLD."rowHash", OLD."changeType", lower(OLD."validPeriod"), OLD."syncRunId")
       IS DISTINCT FROM
       (NEW."payrollFinalId", NEW."employeeId", NEW."attendanceDate", NEW."shiftCode", NEW."totalWorkingMin", NEW."dayMin", NEW."nightMin", NEW."otMin", NEW."totalManDay", NEW."punchStatusFlag", NEW."allowEarly", NEW."allowLate", NEW."extraShiftFlag", NEW."versionNo", NEW."rowHash", NEW."changeType", lower(NEW."validPeriod"), NEW."syncRunId") THEN
        RAISE EXCEPTION 'SCD2 history columns on corePayrollFinal are immutable.' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $$;

ALTER VIEW hr."vwPayrollCurrent" OWNER TO hr_owner;
GRANT SELECT ON hr."vwPayrollCurrent" TO hr_app;
