BEGIN TRANSACTION;
CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE records (
    rid            INTEGER PRIMARY KEY,
    id             TEXT NOT NULL UNIQUE,
    kind           TEXT NOT NULL CHECK (kind IN ('fact','decision','anchor','preference','reference','plan')),
    text           TEXT NOT NULL,
    text_norm      TEXT NOT NULL,
    source         TEXT NOT NULL CHECK (source IN ('stated','verified','inferred')),
    subject        TEXT,
    tags           TEXT NOT NULL DEFAULT '[]',
    pinned         INTEGER NOT NULL DEFAULT 0,
    session        TEXT,
    surface        TEXT,
    seat           TEXT,
    created_at     TEXT NOT NULL,
    supersedes     TEXT,
    refs           TEXT NOT NULL DEFAULT '[]',
    sighting_count INTEGER NOT NULL DEFAULT 1,
    last_sighted   TEXT,
    origin_file    TEXT,
    origin_line    INTEGER,
    system         TEXT,
    gist           TEXT NOT NULL DEFAULT '',
    keywords       TEXT NOT NULL DEFAULT '',
    search_queries TEXT NOT NULL DEFAULT '',
    enrichment     TEXT,
    enriched_at    TEXT,
    categories         TEXT NOT NULL DEFAULT '[]',
    categories_version TEXT,
    use_count      INTEGER NOT NULL DEFAULT 0,
    last_used      TEXT,
    model          TEXT,
    model_from     TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background')),
    prompt_version TEXT
);
CREATE VIRTUAL TABLE records_fts USING fts5(
    text, gist, keywords, search_queries, tags, subject,
    content='records', content_rowid='rid', tokenize='porter unicode61'
);
CREATE TABLE journal (
    jid            INTEGER PRIMARY KEY,
    id             TEXT NOT NULL UNIQUE,
    kind           TEXT NOT NULL CHECK (kind IN ('checkpoint','handoff','note')),
    text           TEXT NOT NULL,
    tags           TEXT NOT NULL DEFAULT '[]',
    for_           TEXT,
    subject        TEXT,
    session        TEXT,
    surface        TEXT,
    seat           TEXT,
    created_at     TEXT NOT NULL,
    turns_from     INTEGER,
    turns_to       INTEGER,
    gist           TEXT NOT NULL DEFAULT '',
    keywords       TEXT NOT NULL DEFAULT '',
    search_queries TEXT NOT NULL DEFAULT '',
    enrichment     TEXT,
    enriched_at    TEXT,
    categories         TEXT NOT NULL DEFAULT '[]',
    categories_version TEXT,
    model          TEXT,
    model_from     TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background')),
    prompt_version TEXT
);
CREATE VIRTUAL TABLE journal_fts USING fts5(
    text, gist, keywords, search_queries, tags,
    content='journal', content_rowid='jid', tokenize='porter unicode61'
);
CREATE TABLE passages (
    pid        INTEGER PRIMARY KEY,
    parent     TEXT NOT NULL,
    version    TEXT NOT NULL,
    n          INTEGER NOT NULL,
    span_start INTEGER NOT NULL,
    span_end   INTEGER NOT NULL,
    UNIQUE (parent, version, n)
);
CREATE TABLE sessions (
    id                   TEXT PRIMARY KEY,
    surface              TEXT NOT NULL DEFAULT 'unknown',
    seat                 TEXT,
    started_at           TEXT NOT NULL,
    last_seen            TEXT NOT NULL,
    turn_count           INTEGER NOT NULL DEFAULT 0,
    last_checkpoint_turn INTEGER NOT NULL DEFAULT 0,
    last_read_at         TEXT,
    ingest_on            INTEGER NOT NULL DEFAULT 1,
    subject              TEXT,
    ended_at             TEXT,
    model                TEXT,
    model_from           TEXT CHECK (model_from IS NULL OR model_from IN ('open','client')),
    model_at             TEXT,
    nokeep_at            TEXT,     -- when a prompt marked the whole session not to keep (#no-session, marks.py)
    focus_on             INTEGER NOT NULL DEFAULT 0   -- focus mode (layout 24): 1 while the session reads its own project
);
CREATE TABLE pages (
    session    TEXT PRIMARY KEY,
    text       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE turns (
    tid        INTEGER PRIMARY KEY,
    session    TEXT NOT NULL,
    n          INTEGER NOT NULL,
    prompt     TEXT NOT NULL DEFAULT '',
    reply      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    model      TEXT,
    nokeep     INTEGER NOT NULL DEFAULT 0,   -- 1: marked not to keep (marks.py); its prompt and reply stay empty
    UNIQUE (session, n)
);
CREATE VIRTUAL TABLE turns_fts USING fts5(
    prompt, reply, content='turns', content_rowid='tid', tokenize='porter unicode61'
);
CREATE TABLE turns_archive (
    aid         INTEGER PRIMARY KEY,
    session     TEXT NOT NULL,
    n           INTEGER NOT NULL,
    prompt      TEXT NOT NULL DEFAULT '',
    reply       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    archived_at TEXT NOT NULL,
    model       TEXT,
    nokeep      INTEGER NOT NULL DEFAULT 0,
    UNIQUE (session, n)
);
CREATE VIRTUAL TABLE turns_archive_fts USING fts5(
    prompt, reply, content='turns_archive', content_rowid='aid', tokenize='porter unicode61'
);
CREATE TABLE import_seen (
    origin_file TEXT NOT NULL,
    origin_line INTEGER NOT NULL,
    record_id   TEXT NOT NULL,
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (origin_file, origin_line)
);
CREATE TABLE codex_turns (
    session       TEXT NOT NULL,
    turn_id       TEXT NOT NULL,
    n             INTEGER NOT NULL,
    prompt_hash   TEXT,
    reply_hash    TEXT,
    interrupted   INTEGER NOT NULL DEFAULT 0,
    completion_noted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session, turn_id),
    UNIQUE (session, n)
);
CREATE TABLE codex_events (
    session       TEXT NOT NULL,
    event_id      TEXT NOT NULL,
    turn_id       TEXT NOT NULL,
    event         TEXT NOT NULL,
    payload_hash  TEXT NOT NULL,
    n             INTEGER NOT NULL,
    stored        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (session, event_id)
);
CREATE TABLE jobs (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('enrich','checkpoint','ingest','archive','link_check')),
    target        TEXT NOT NULL,
    state         TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','done','failed')),
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TEXT NOT NULL,
    done_at       TEXT,
    priority      INTEGER NOT NULL DEFAULT 0,
    run_after     TEXT,
    started_at    TEXT,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cleared_at    TEXT,
    cleared_by    TEXT
);
CREATE TABLE calls (
    id            INTEGER PRIMARY KEY,
    job_id        INTEGER,
    purpose       TEXT NOT NULL,
    model         TEXT NOT NULL,
    effort        TEXT,
    key_label     TEXT,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL,
    outcome       TEXT NOT NULL,
    detail        TEXT,
    created_at    TEXT NOT NULL
);
CREATE TABLE sightings (
    id          INTEGER PRIMARY KEY,
    record_id   TEXT NOT NULL,
    how         TEXT,
    similarity  REAL,
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    source      TEXT,
    refs        TEXT NOT NULL DEFAULT '[]',
    text        TEXT,
    created_at  TEXT NOT NULL,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE TABLE ingest_receipts (
    session        TEXT NOT NULL,
    turns_from     INTEGER NOT NULL,
    turns_to       INTEGER NOT NULL,
    outcome        TEXT NOT NULL,
    records        TEXT NOT NULL DEFAULT '[]',
    sightings      INTEGER NOT NULL DEFAULT 0,
    at             TEXT NOT NULL,
    job            INTEGER,
    model          TEXT,
    prompt_version TEXT,
    PRIMARY KEY (session, turns_from, turns_to)
);
CREATE TABLE links (
    lid              INTEGER PRIMARY KEY,
    id               TEXT NOT NULL UNIQUE,
    kind             TEXT NOT NULL CHECK (kind IN ('updates','challenges','related','supports','summarizes')),
    from_id          TEXT NOT NULL,
    to_id            TEXT NOT NULL,
    proposed_by      TEXT NOT NULL CHECK (proposed_by IN ('writer','rule','model')),
    source           TEXT NOT NULL CHECK (source IN ('stated','verified','inferred')),
    basis            TEXT NOT NULL DEFAULT '',
    session          TEXT,
    surface          TEXT,
    created_at       TEXT NOT NULL,
    confirmed_by     TEXT CHECK (confirmed_by IS NULL OR confirmed_by IN ('writer','rule','model')),
    confirmed_at     TEXT,
    reversed_by      TEXT CHECK (reversed_by IS NULL OR reversed_by IN ('writer','rule','model')),
    reversed_at      TEXT,
    reversed_session TEXT,
    reversed_basis   TEXT NOT NULL DEFAULT '',
    model            TEXT,
    model_from       TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background')),
    reversed_model   TEXT,
    confirmed_model  TEXT,
    confirmed_basis  TEXT NOT NULL DEFAULT '',
    checked_prompt   TEXT,
    CHECK (from_id != to_id)
);
CREATE TABLE oauth_clients (
    id            TEXT PRIMARY KEY,
    name          TEXT,
    redirect_uris TEXT NOT NULL,
    auth_method   TEXT NOT NULL CHECK (auth_method IN ('none','client_secret_post','client_secret_basic')),
    secret_hash   TEXT,
    created_at    TEXT NOT NULL,
    last_seen     TEXT
);
CREATE TABLE oauth_grants (
    id          TEXT PRIMARY KEY,
    client_id   TEXT NOT NULL REFERENCES oauth_clients(id),
    scope       TEXT NOT NULL,
    resource    TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    revoked_at  TEXT,
    revoked_by  TEXT
);
CREATE TABLE oauth_tokens (
    hash         TEXT PRIMARY KEY,
    grant_id     TEXT NOT NULL REFERENCES oauth_grants(id),
    kind         TEXT NOT NULL CHECK (kind IN ('code','access','refresh')),
    redirect_uri TEXT,
    challenge    TEXT,
    expires_at   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    used_at      TEXT,
    replaced_at  TEXT,
    last_used_at TEXT,
    uses         INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE board_items (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL CHECK (type IN ('decision','task','project','post')),
    name        TEXT NOT NULL,
    status      TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    subject     TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    closed_at   TEXT
);
CREATE TABLE board_changes (
    cid         INTEGER PRIMARY KEY,
    item        TEXT NOT NULL REFERENCES board_items(id),
    at          TEXT NOT NULL,
    what        TEXT NOT NULL CHECK (what IN ('added','status','name','description','subject')),
    before      TEXT,
    after       TEXT,
    quote       TEXT NOT NULL,
    quote_found INTEGER,
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE TABLE board_links (
    item        TEXT NOT NULL REFERENCES board_items(id),
    n           INTEGER NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('document','repo','pr','page','issue','commit','branch','file','release',
                                              'site','dataset','entry','record','item','session','chat','meeting',
                                              'other')),
    title       TEXT NOT NULL,
    address     TEXT NOT NULL,
    PRIMARY KEY (item, n)
);
CREATE TABLE note_status (
    nid         INTEGER PRIMARY KEY,
    entry       TEXT NOT NULL REFERENCES journal(id),
    at          TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('open','in progress','on hold','seen','answered','closed')),
    how         TEXT NOT NULL CHECK (how IN ('stamped','set')),
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE TABLE turn_readings (
    session        TEXT NOT NULL,
    n              INTEGER NOT NULL,
    reading        TEXT NOT NULL CHECK (reading IN ('middle','late')),
    state          TEXT NOT NULL CHECK (state IN ('due','written','empty')),
    chars          INTEGER NOT NULL DEFAULT 0,
    records        TEXT NOT NULL DEFAULT '[]',
    sightings      INTEGER NOT NULL DEFAULT 0,
    queued_at      TEXT NOT NULL,
    at             TEXT,
    job            INTEGER,
    model          TEXT,
    prompt_version TEXT,
    PRIMARY KEY (session, n, reading)
);
CREATE TABLE pin_events (
    pid         INTEGER PRIMARY KEY,
    entry       TEXT NOT NULL,
    action      TEXT NOT NULL CHECK (action IN ('pin','unpin')),
    project     TEXT,
    quote       TEXT NOT NULL,
    at          TEXT NOT NULL,
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background')),
    turn        INTEGER,
    sentence    TEXT,
    moved       TEXT
);
CREATE TABLE pin_refusals (
    fid         INTEGER PRIMARY KEY,
    entry       TEXT,
    action      TEXT NOT NULL CHECK (action IN ('pin','unpin')),
    tool        TEXT NOT NULL,
    quote       TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL,
    at          TEXT NOT NULL,
    session     TEXT,
    surface     TEXT,
    caller      TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE TABLE subject_colors (
    cid         INTEGER PRIMARY KEY,
    subject     TEXT NOT NULL,
    color       TEXT NOT NULL,
    at          TEXT NOT NULL,
    quote       TEXT NOT NULL,
    quote_found INTEGER,
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE TABLE transport_sessions (
    tid            INTEGER PRIMARY KEY,
    id             TEXT NOT NULL UNIQUE,
    client_name    TEXT,
    client_version TEXT,
    protocol       TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    ended_at       TEXT
);
INSERT INTO "meta" ("key", "value") VALUES ('schema_version', '26');
INSERT INTO "records" ("rid", "id", "kind", "text", "text_norm", "source", "subject", "tags", "pinned", "session", "surface", "seat", "created_at", "supersedes", "refs", "sighting_count", "last_sighted", "origin_file", "origin_line", "system", "gist", "keywords", "search_queries", "enrichment", "enriched_at", "categories", "categories_version", "use_count", "last_used", "model", "model_from", "prompt_version") VALUES (1, 'r_0123456789', 'fact', 'The release tests keep one record, and this is it', 'the release tests keep one record, and this is it', 'stated', NULL, '[]', 0, NULL, NULL, NULL, '2026-12-08T21:59:43.279266Z', NULL, '[]', 1, NULL, NULL, NULL, NULL, '', '', '', NULL, NULL, '[]', 'categories-2', 0, NULL, NULL, NULL, NULL);
INSERT INTO "journal" ("jid", "id", "kind", "text", "tags", "for_", "subject", "session", "surface", "seat", "created_at", "turns_from", "turns_to", "gist", "keywords", "search_queries", "enrichment", "enriched_at", "categories", "categories_version", "model", "model_from", "prompt_version") VALUES (1, 'j_0000000000', 'note', 'The release tests keep one journal entry, and this is it', '[]', NULL, NULL, NULL, NULL, NULL, '2026-12-08T21:59:43.280786Z', NULL, NULL, '', '', '', NULL, NULL, '[]', 'categories-2', NULL, NULL, NULL);
INSERT INTO "oauth_clients" ("id", "name", "redirect_uris", "auth_method", "secret_hash", "created_at", "last_seen") VALUES ('c_48s7t_sOEt3AJCN2v7ADEXiD', 'ChatGPT', '["https://chatgpt.com/connector_platform_oauth_redirect"]', 'none', NULL, '2026-12-08T21:59:43.191016Z', '2026-12-08T21:59:43.200540Z');
INSERT INTO "oauth_clients" ("id", "name", "redirect_uris", "auth_method", "secret_hash", "created_at", "last_seen") VALUES ('c_EXWxjbKWECx_S79PUCL_Ievk', 'Claude', '["https://chatgpt.com/connector_platform_oauth_redirect"]', 'none', NULL, '2026-09-10T21:59:43.284602Z', '2026-09-10T21:59:43.284602Z');
INSERT INTO "oauth_clients" ("id", "name", "redirect_uris", "auth_method", "secret_hash", "created_at", "last_seen") VALUES ('c_YHig6JNWgOouUVAsXCDPOcLe', 'Ended by hand', '["https://chatgpt.com/connector_platform_oauth_redirect"]', 'none', NULL, '2026-12-08T21:59:43.257114Z', '2026-12-08T21:59:43.264635Z');
INSERT INTO "oauth_clients" ("id", "name", "redirect_uris", "auth_method", "secret_hash", "created_at", "last_seen") VALUES ('c_bbnmwJXfHXzBuIsMmu77pLNi', 'An old connector', '["https://chatgpt.com/connector_platform_oauth_redirect"]', 'none', NULL, '2026-05-22T21:59:43.284602Z', '2026-05-22T21:59:43.284602Z');
INSERT INTO "oauth_grants" ("id", "client_id", "scope", "resource", "approved_at", "revoked_at", "revoked_by") VALUES ('g_2f00ae523059', 'c_48s7t_sOEt3AJCN2v7ADEXiD', 'journal', 'https://chronicle.example.com/mcp', '2026-12-08T21:59:43.200540Z', NULL, NULL);
INSERT INTO "oauth_grants" ("id", "client_id", "scope", "resource", "approved_at", "revoked_at", "revoked_by") VALUES ('g_5cd712f4f40a', 'c_EXWxjbKWECx_S79PUCL_Ievk', 'journal', 'https://chronicle.example.com/mcp', '2026-09-10T21:59:43.284602Z', NULL, NULL);
INSERT INTO "oauth_grants" ("id", "client_id", "scope", "resource", "approved_at", "revoked_at", "revoked_by") VALUES ('g_785eee512b70', 'c_YHig6JNWgOouUVAsXCDPOcLe', 'journal', 'https://chronicle.example.com/mcp', '2026-12-08T21:59:43.264635Z', '2026-12-08T21:59:43.277654Z', 'operator');
INSERT INTO "oauth_grants" ("id", "client_id", "scope", "resource", "approved_at", "revoked_at", "revoked_by") VALUES ('g_f22ef00e7184', 'c_bbnmwJXfHXzBuIsMmu77pLNi', 'journal', 'https://chronicle.example.com/mcp', '2026-05-22T21:59:43.284602Z', NULL, NULL);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('0b8d43e029dccab45d65a7373071ea5c1b21c866cd0bef6d7c41363183bf09af', 'g_785eee512b70', 'code', 'https://chatgpt.com/connector_platform_oauth_redirect', 'HcMbRZJIfYplqpjKbKybGn4pDoaWxG0iisBlQpvZL_0', '2026-12-08T22:09:43.264635Z', '2026-12-08T21:59:43.264635Z', '2026-12-08T21:59:43.269261Z', NULL, NULL, 0);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('2d8226f41a1286f50e6ae71f5b2ba3bdf49daff367d968c844fbdd25e48f9f9a', 'g_5cd712f4f40a', 'code', 'https://chatgpt.com/connector_platform_oauth_redirect', 'H3Ez9fJMErIZkBvahciYBGn_fDO5GZUGus_7Dlgrihc', '2026-12-08T22:09:43.222374Z', '2026-09-10T21:59:43.284602Z', '2026-12-08T21:59:43.227660Z', NULL, NULL, 0);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('31cc2f4124b06011770f9088758ac3a38ba7150639ccbf472b9408377e7a7bd9', 'g_5cd712f4f40a', 'access', NULL, NULL, '9999-12-31T23:59:59.999999Z', '2026-09-10T21:59:43.284602Z', NULL, NULL, '2026-09-10T21:59:43.284602Z', 1);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('34b23e7f727cd318deb4ad8e6846913dcdcb12be0428291d89a962586080a49e', 'g_2f00ae523059', 'code', 'https://chatgpt.com/connector_platform_oauth_redirect', 'NSG0d35vkoZ_ROx7YHqLEBGq4RAptjjQ-j1_FoN7TLA', '2026-12-08T22:09:43.200540Z', '2026-12-08T21:59:43.200540Z', '2026-12-08T21:59:43.205804Z', NULL, NULL, 0);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('414844dfcf24734f6f47a746685424e4eee463d043e65ab4495aef9c7f7b33b9', 'g_5cd712f4f40a', 'refresh', NULL, NULL, '2027-03-08T21:59:43.227660Z', '2026-09-10T21:59:43.284602Z', NULL, NULL, NULL, 0);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('478ac5020d3e5045e9391b8ead6c2a2f55052dacf2c4318654f4790bb629a7a1', 'g_2f00ae523059', 'access', NULL, NULL, '9999-12-31T23:59:59.999999Z', '2026-12-08T21:59:43.205804Z', NULL, NULL, '2026-12-08T21:59:43.210066Z', 1);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('887fa2f762541e5637a50e908221d4f75a847c46d8d79c44836e1358e0f48688', 'g_f22ef00e7184', 'refresh', NULL, NULL, '2027-03-08T21:59:43.248942Z', '2026-05-22T21:59:43.284602Z', NULL, NULL, NULL, 0);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('891d5cc23f6626ca484ae21c4dea8f30f5092eb73622b77c66c2f6823a66be01', 'g_f22ef00e7184', 'access', NULL, NULL, '9999-12-31T23:59:59.999999Z', '2026-05-22T21:59:43.284602Z', NULL, NULL, '2026-05-22T21:59:43.284602Z', 1);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('a1ddc2b23407396131f173142d73755f3db96e58f47aa46afa90b6efe13ddd20', 'g_f22ef00e7184', 'code', 'https://chatgpt.com/connector_platform_oauth_redirect', 'GjPFtejeIOjQgfYU7t9JMPtu5lfaalYubIOkT3RtpfA', '2026-12-08T22:09:43.243957Z', '2026-05-22T21:59:43.284602Z', '2026-12-08T21:59:43.248942Z', NULL, NULL, 0);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('a92b4ab16bf94a6b6d615a54dbfab833048632045d2e42d57ec0bfb506e3cbf6', 'g_785eee512b70', 'refresh', NULL, NULL, '2027-03-08T21:59:43.269261Z', '2026-12-08T21:59:43.269261Z', NULL, NULL, NULL, 0);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('ad640e7642e7f72a10bea387bfbfe75bb21515e81c26bbb1a6674660d2f90bfe', 'g_785eee512b70', 'access', NULL, NULL, '9999-12-31T23:59:59.999999Z', '2026-12-08T21:59:43.269261Z', NULL, NULL, '2026-12-08T21:59:43.272995Z', 1);
INSERT INTO "oauth_tokens" ("hash", "grant_id", "kind", "redirect_uri", "challenge", "expires_at", "created_at", "used_at", "replaced_at", "last_used_at", "uses") VALUES ('d8ff7952deb54db13cd5de2efb733b7edb2b9e1e2e5352dea16c9d491910d52f', 'g_2f00ae523059', 'refresh', NULL, NULL, '2027-03-08T21:59:43.205804Z', '2026-12-08T21:59:43.205804Z', NULL, NULL, NULL, 0);
INSERT INTO records_fts(records_fts) VALUES ('rebuild');
INSERT INTO journal_fts(journal_fts) VALUES ('rebuild');
INSERT INTO turns_fts(turns_fts) VALUES ('rebuild');
INSERT INTO turns_archive_fts(turns_archive_fts) VALUES ('rebuild');
CREATE UNIQUE INDEX records_text_project ON records(text_norm, COALESCE(subject, ''));
CREATE INDEX records_created ON records(created_at);
CREATE INDEX records_supersedes ON records(supersedes);
CREATE INDEX records_subject ON records(subject);
CREATE INDEX records_session ON records(session, created_at);
CREATE INDEX records_origin ON records(origin_file, origin_line);
CREATE TRIGGER records_ai AFTER INSERT ON records BEGIN
    INSERT INTO records_fts(rowid, text, gist, keywords, search_queries, tags, subject)
    VALUES (new.rid, new.text, new.gist, new.keywords, new.search_queries, new.tags, coalesce(new.subject, ''));
END;
CREATE TRIGGER records_ad AFTER DELETE ON records BEGIN
    INSERT INTO records_fts(records_fts, rowid, text, gist, keywords, search_queries, tags, subject)
    VALUES ('delete', old.rid, old.text, old.gist, old.keywords, old.search_queries, old.tags, coalesce(old.subject, ''));
END;
CREATE TRIGGER records_au AFTER UPDATE ON records BEGIN
    INSERT INTO records_fts(records_fts, rowid, text, gist, keywords, search_queries, tags, subject)
    VALUES ('delete', old.rid, old.text, old.gist, old.keywords, old.search_queries, old.tags, coalesce(old.subject, ''));
    INSERT INTO records_fts(rowid, text, gist, keywords, search_queries, tags, subject)
    VALUES (new.rid, new.text, new.gist, new.keywords, new.search_queries, new.tags, coalesce(new.subject, ''));
END;
CREATE INDEX journal_created ON journal(created_at);
CREATE INDEX journal_kind_created ON journal(kind, created_at);
CREATE INDEX journal_session ON journal(session, created_at);
CREATE TRIGGER journal_ai AFTER INSERT ON journal BEGIN
    INSERT INTO journal_fts(rowid, text, gist, keywords, search_queries, tags)
    VALUES (new.jid, new.text, new.gist, new.keywords, new.search_queries, new.tags);
END;
CREATE TRIGGER journal_ad AFTER DELETE ON journal BEGIN
    INSERT INTO journal_fts(journal_fts, rowid, text, gist, keywords, search_queries, tags)
    VALUES ('delete', old.jid, old.text, old.gist, old.keywords, old.search_queries, old.tags);
END;
CREATE TRIGGER journal_au AFTER UPDATE ON journal BEGIN
    INSERT INTO journal_fts(journal_fts, rowid, text, gist, keywords, search_queries, tags)
    VALUES ('delete', old.jid, old.text, old.gist, old.keywords, old.search_queries, old.tags);
    INSERT INTO journal_fts(rowid, text, gist, keywords, search_queries, tags)
    VALUES (new.jid, new.text, new.gist, new.keywords, new.search_queries, new.tags);
END;
CREATE TRIGGER turns_ai AFTER INSERT ON turns BEGIN
    INSERT INTO turns_fts(rowid, prompt, reply) VALUES (new.tid, new.prompt, new.reply);
END;
CREATE TRIGGER turns_ad AFTER DELETE ON turns BEGIN
    INSERT INTO turns_fts(turns_fts, rowid, prompt, reply) VALUES ('delete', old.tid, old.prompt, old.reply);
END;
CREATE TRIGGER turns_au AFTER UPDATE ON turns BEGIN
    INSERT INTO turns_fts(turns_fts, rowid, prompt, reply) VALUES ('delete', old.tid, old.prompt, old.reply);
    INSERT INTO turns_fts(rowid, prompt, reply) VALUES (new.tid, new.prompt, new.reply);
END;
CREATE TRIGGER turns_archive_ai AFTER INSERT ON turns_archive BEGIN
    INSERT INTO turns_archive_fts(rowid, prompt, reply) VALUES (new.aid, new.prompt, new.reply);
END;
CREATE TRIGGER turns_archive_ad AFTER DELETE ON turns_archive BEGIN
    INSERT INTO turns_archive_fts(turns_archive_fts, rowid, prompt, reply) VALUES ('delete', old.aid, old.prompt, old.reply);
END;
CREATE TRIGGER turns_archive_au AFTER UPDATE ON turns_archive BEGIN
    INSERT INTO turns_archive_fts(turns_archive_fts, rowid, prompt, reply)
    VALUES ('delete', old.aid, old.prompt, old.reply);
    INSERT INTO turns_archive_fts(rowid, prompt, reply) VALUES (new.aid, new.prompt, new.reply);
END;
CREATE INDEX jobs_state ON jobs(state, created_at);
CREATE INDEX calls_created ON calls(created_at);
CREATE INDEX sightings_record ON sightings(record_id, created_at);
CREATE INDEX links_from ON links(from_id, kind);
CREATE INDEX links_to ON links(to_id, kind);
CREATE UNIQUE INDEX links_live ON links(kind, from_id, to_id) WHERE reversed_at IS NULL;
CREATE INDEX oauth_tokens_grant ON oauth_tokens(grant_id, kind);
CREATE INDEX board_changes_item ON board_changes(item, cid);
CREATE INDEX note_status_entry ON note_status(entry, nid);
CREATE INDEX turn_readings_state ON turn_readings(state, session, n);
CREATE INDEX pin_events_entry ON pin_events(entry, pid);
CREATE INDEX pin_events_words ON pin_events(session, turn);
CREATE INDEX pin_refusals_at ON pin_refusals(at, fid);
CREATE INDEX subject_colors_subject ON subject_colors(subject, cid);
CREATE INDEX journal_subject ON journal(subject, kind, created_at);
CREATE INDEX jobs_claim ON jobs(state, priority, id);
COMMIT;
