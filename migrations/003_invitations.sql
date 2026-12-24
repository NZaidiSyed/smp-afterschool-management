CREATE TABLE invitations (
    account uuid PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    digest bytea NOT NULL UNIQUE,
    expires timestamptz NOT NULL
);
