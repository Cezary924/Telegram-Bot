CREATE TABLE IF NOT EXISTS module_saleseeker_products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    failed_since TEXT,
    is_failure_told INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS module_saleseeker_watchers (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES module_saleseeker_products(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL,
    PRIMARY KEY (user_id, product_id)
);

CREATE TABLE IF NOT EXISTS module_saleseeker_offers (
    product_id INTEGER NOT NULL REFERENCES module_saleseeker_products(id) ON DELETE CASCADE,
    shop TEXT NOT NULL,
    price INTEGER NOT NULL,
    seen_at TEXT NOT NULL,
    missed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (product_id, shop)
);

CREATE TABLE IF NOT EXISTS module_saleseeker_prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES module_saleseeker_products(id) ON DELETE CASCADE,
    shop TEXT NOT NULL,
    price INTEGER,
    changed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS module_saleseeker_prices_by_product ON module_saleseeker_prices (product_id, id);

CREATE TABLE IF NOT EXISTS module_saleseeker_news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
