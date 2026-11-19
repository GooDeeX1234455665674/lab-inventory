CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    faculty TEXT,
    study_group TEXT,
    role TEXT NOT NULL DEFAULT 'student' CHECK (role IN ('student', 'teacher'))
);

CREATE TABLE IF NOT EXISTS kits (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    contents TEXT NOT NULL,
    qr_token TEXT
);

CREATE TABLE IF NOT EXISTS loans (
    id INTEGER PRIMARY KEY,
    kit_id INTEGER NOT NULL REFERENCES kits(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    borrowed_at TEXT NOT NULL,
    due_at TEXT,
    returned_at TEXT,
    missing INTEGER NOT NULL DEFAULT 0 CHECK (missing IN (0, 1)),
    photo BLOB,
    return_photo BLOB,
    end_reason TEXT CHECK (end_reason IN ('regular', 'early')),
    checked_at TEXT,
    checked_by INTEGER REFERENCES users(id)
);
