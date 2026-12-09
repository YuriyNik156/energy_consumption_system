CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    original_name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    stored_name TEXT NOT NULL UNIQUE,
    row_count INTEGER NOT NULL,
    total_kwh REAL NOT NULL,
    UNIQUE (id, session_id)
);

CREATE INDEX IF NOT EXISTS uploads_by_session ON uploads(session_id, id);

CREATE TABLE IF NOT EXISTS readings (
    session_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    consumption_kwh REAL NOT NULL CHECK (consumption_kwh >= 0),
    upload_id INTEGER NOT NULL,
    PRIMARY KEY (session_id, timestamp),
    FOREIGN KEY (upload_id, session_id) REFERENCES uploads(id, session_id)
);
