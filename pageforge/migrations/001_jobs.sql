CREATE TABLE pf_tenant (
    tenant TEXT PRIMARY KEY,
    last_claim_ms BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE pf_job (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL REFERENCES pf_tenant(tenant),
    filename TEXT NOT NULL,
    file_kind TEXT NOT NULL,
    digest TEXT NOT NULL,
    size_bytes BIGINT NOT NULL,
    ocr INT NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('queued','running','done','failed','cancelled')),
    created_ms BIGINT NOT NULL,
    updated_ms BIGINT NOT NULL,
    available_ms BIGINT NOT NULL,
    attempt INT NOT NULL DEFAULT 0,
    unit_count INT NOT NULL DEFAULT 0,
    written INT NOT NULL DEFAULT 0,
    error_code TEXT,
    lease TEXT,
    expires_ms BIGINT,
    UNIQUE(tenant,digest,file_kind,ocr),
    CHECK ((phase='running' AND lease IS NOT NULL AND expires_ms IS NOT NULL)
           OR (phase!='running' AND lease IS NULL AND expires_ms IS NULL))
);
CREATE INDEX pf_poll ON pf_job(phase,available_ms,tenant);
CREATE INDEX pf_expiry ON pf_job(phase,expires_ms);
CREATE INDEX pf_recent ON pf_job(tenant,created_ms DESC,id);

CREATE TABLE pf_request (
    tenant TEXT NOT NULL,
    request_key TEXT NOT NULL,
    job_id TEXT NOT NULL REFERENCES pf_job(id) ON DELETE CASCADE,
    PRIMARY KEY(tenant,request_key)
);

CREATE TABLE pf_unit (
    job_id TEXT NOT NULL REFERENCES pf_job(id) ON DELETE CASCADE,
    ordinal INT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    method TEXT NOT NULL,
    PRIMARY KEY(job_id,ordinal)
);

CREATE TABLE pf_activity (
    job_seq INT NOT NULL,
    job_id TEXT NOT NULL REFERENCES pf_job(id) ON DELETE CASCADE,
    at_ms BIGINT NOT NULL,
    phase TEXT NOT NULL,
    attempt INT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY(job_id,job_seq)
);
