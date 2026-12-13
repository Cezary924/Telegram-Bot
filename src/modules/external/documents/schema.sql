CREATE TABLE IF NOT EXISTS module_documents_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    file_id TEXT NOT NULL,
    wishes TEXT NOT NULL,
    read_turn TEXT,
    numbers TEXT NOT NULL DEFAULT '[]',
    conversation INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    sent_at TEXT
);

CREATE TABLE IF NOT EXISTS module_documents_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    document_id INTEGER REFERENCES module_documents_documents(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    name TEXT NOT NULL,
    file_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS module_documents_edits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES module_documents_documents(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS module_documents_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES module_documents_documents(id) ON DELETE CASCADE,
    block INTEGER NOT NULL,
    question TEXT NOT NULL,
    proposals TEXT NOT NULL,
    state TEXT NOT NULL,
    turn TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS module_documents_settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    keep_days INTEGER NOT NULL
);
