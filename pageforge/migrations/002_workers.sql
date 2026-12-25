CREATE TABLE pf_worker (
    node_id TEXT PRIMARY KEY,
    slots INT NOT NULL,
    busy INT NOT NULL,
    touched_ms BIGINT NOT NULL
);
CREATE INDEX pf_worker_ttl ON pf_worker(touched_ms);
