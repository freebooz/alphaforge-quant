CREATE TABLE IF NOT EXISTS ws_roles (
    uid TEXT NOT NULL REFERENCES ws_users(id),
    role TEXT NOT NULL CHECK (role IN ('viewer','risk','validator','trader')),
    secret TEXT NOT NULL,
    PRIMARY KEY(uid,role)
);
