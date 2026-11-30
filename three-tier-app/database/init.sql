-- Runs automatically the FIRST time the database is created (empty volume).

CREATE TABLE IF NOT EXISTS servers (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    ip_address  TEXT,
    environment TEXT,
    created_at  TIMESTAMP DEFAULT NOW()
);

-- Example data so the app isn't empty
INSERT INTO servers (name, ip_address, environment) VALUES
    ('web-01', '10.0.1.10', 'prod'),
    ('web-02', '10.0.1.11', 'prod'),
    ('db-dev', '10.0.3.20', 'dev');