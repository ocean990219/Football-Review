-- 足球复盘软件 V0.2 | SQLite schema 2 | UTF-8
-- 仅在空的本地文件库、事务外执行一次，执行器遇错须立即停止并回滚。
-- 每个新连接都须先启用并核验 foreign_keys，核验文件库 journal_mode 返回 wal。
-- user_version=0 且无用户表才初始化。版本 2 直接打开，未来按 N -> N+1 逐级迁移。
-- 迁移先做 SQLite 在线备份，DDL、数据变更与升版同事务提交。拒写未知或更高版本。
-- 所有 *_ms 均为 INTEGER。媒体位置相对各自素材起点，created_at_ms 为 UTC Unix 毫秒。
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;

BEGIN IMMEDIATE;

-- 一个 .fproj 对应一场比赛。路径由应用规范化，按文件内容去重。
CREATE TABLE assets (
    id              INTEGER PRIMARY KEY,
    path            TEXT NOT NULL UNIQUE CHECK (length(trim(path)) > 0),
    size_bytes      INTEGER NOT NULL CHECK (size_bytes > 0),
    sha256          TEXT NOT NULL UNIQUE CHECK (
        length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    duration_ms     INTEGER NOT NULL CHECK (duration_ms > 0),
    width           INTEGER NOT NULL CHECK (width > 0),
    height          INTEGER NOT NULL CHECK (height > 0),
    has_audio       INTEGER NOT NULL CHECK (has_audio IN (0, 1)),
    created_at_ms   INTEGER NOT NULL CHECK (created_at_ms >= 0)
) STRICT;

-- Relink 只允许改路径，不能通过替换时长使已有事件或片段越界。
CREATE TRIGGER assets_lock_identity
BEFORE UPDATE OF id, size_bytes, sha256, duration_ms, width, height, has_audio ON assets
WHEN NEW.id <> OLD.id OR NEW.size_bytes <> OLD.size_bytes OR NEW.sha256 <> OLD.sha256
  OR NEW.duration_ms <> OLD.duration_ms OR NEW.width <> OLD.width
  OR NEW.height <> OLD.height OR NEW.has_audio <> OLD.has_audio
BEGIN
    SELECT RAISE(ABORT, 'asset identity is immutable');
END;

-- event_type 直接使用数字键值 0..9。team 为空串表示未指定。
CREATE TABLE events (
    id              INTEGER PRIMARY KEY,
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE RESTRICT,
    at_ms           INTEGER NOT NULL CHECK (at_ms >= 0),
    event_type      INTEGER NOT NULL CHECK (event_type BETWEEN 0 AND 9),
    team            TEXT NOT NULL DEFAULT '',
    tags_json       TEXT NOT NULL DEFAULT '[]' CHECK (
        CASE WHEN json_valid(tags_json) THEN json_type(tags_json) = 'array' ELSE 0 END
    ),
    note            TEXT NOT NULL DEFAULT '',
    created_at_ms   INTEGER NOT NULL CHECK (created_at_ms >= 0),
    UNIQUE (id, asset_id)
) STRICT;

CREATE INDEX events_by_time ON events(asset_id, at_ms, id);
CREATE INDEX events_by_type ON events(event_type, team);

CREATE TRIGGER events_check_insert
BEFORE INSERT ON events
WHEN NEW.at_ms >= (SELECT duration_ms FROM assets WHERE id = NEW.asset_id)
BEGIN
    SELECT RAISE(ABORT, 'event outside asset');
END;

CREATE TRIGGER events_check_update
BEFORE UPDATE OF at_ms, asset_id ON events
WHEN NEW.at_ms >= (SELECT duration_ms FROM assets WHERE id = NEW.asset_id)
BEGIN
    SELECT RAISE(ABORT, 'event outside asset');
END;

-- 球员继承事件球队。应用先规范化输入，一条关联至少给出号码或姓名。
CREATE TABLE event_players (
    id              INTEGER PRIMARY KEY,
    event_id        INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    shirt_no        INTEGER CHECK (shirt_no BETWEEN 0 AND 999),
    name            TEXT NOT NULL DEFAULT '' CHECK (name = trim(name)),
    CHECK (shirt_no IS NOT NULL OR length(name) > 0),
    UNIQUE (event_id, shirt_no)
) STRICT;

-- SQLite 的 UNIQUE 允许多个 NULL，故为仅有姓名的球员单独去重。
CREATE UNIQUE INDEX event_players_name_only
    ON event_players(event_id, name COLLATE NOCASE) WHERE shirt_no IS NULL;
CREATE INDEX event_players_by_number ON event_players(shirt_no, event_id);
CREATE INDEX event_players_by_name ON event_players(name COLLATE NOCASE, event_id);

-- 区间 [start_ms, end_ms)，允许 end_ms = duration_ms。
-- 手选片段的 event_id 为 NULL。自动片段至多一个，且必须和来源事件同素材。
CREATE TABLE clips (
    id              INTEGER PRIMARY KEY,
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE RESTRICT,
    event_id        INTEGER UNIQUE,
    start_ms        INTEGER NOT NULL CHECK (start_ms >= 0),
    end_ms          INTEGER NOT NULL CHECK (end_ms > start_ms),
    created_at_ms   INTEGER NOT NULL CHECK (created_at_ms >= 0),
    FOREIGN KEY (event_id, asset_id) REFERENCES events(id, asset_id) ON DELETE CASCADE
) STRICT;

CREATE INDEX clips_by_range ON clips(asset_id, start_ms, end_ms);

CREATE TRIGGER clips_check_insert
BEFORE INSERT ON clips
WHEN NEW.end_ms > (SELECT duration_ms FROM assets WHERE id = NEW.asset_id)
BEGIN
    SELECT RAISE(ABORT, 'clip outside asset');
END;

CREATE TRIGGER clips_check_update
BEFORE UPDATE OF start_ms, end_ms, asset_id ON clips
WHEN NEW.end_ms > (SELECT duration_ms FROM assets WHERE id = NEW.asset_id)
BEGIN
    SELECT RAISE(ABORT, 'clip outside asset');
END;

-- 两张表的业务主键须显式传入，WITHOUT ROWID 防止 SQLite 自动分配键值。
-- 单集锦。同一片段仅入选一次。应用在同一事务重排为 0..N-1，读取须 ORDER BY position。
CREATE TABLE playlist_items (
    position        INTEGER PRIMARY KEY CHECK (position >= 0),
    clip_id         INTEGER NOT NULL UNIQUE REFERENCES clips(id) ON DELETE CASCADE
) STRICT, WITHOUT ROWID;

-- 用户偏好库 settings.sqlite 复用本脚本，仅该库的 app_settings 生效。
-- 项目库此表留空。每行覆盖一类默认窗，删除覆盖即恢复规格默认值。
CREATE TABLE app_settings (
    event_type      INTEGER PRIMARY KEY CHECK (event_type BETWEEN 0 AND 9),
    before_ms       INTEGER NOT NULL CHECK (before_ms BETWEEN 0 AND 60000 AND before_ms % 1000 = 0),
    after_ms        INTEGER NOT NULL CHECK (after_ms BETWEEN 1000 AND 60000 AND after_ms % 1000 = 0)
) STRICT, WITHOUT ROWID;

-- v2 增量。入出点微调只改变生效范围，不影响这里的原片时刻。
CREATE TABLE freeze_frames (
    id              INTEGER PRIMARY KEY,
    clip_id         INTEGER NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
    at_ms           INTEGER NOT NULL CHECK (at_ms >= 0),
    duration_ms     INTEGER NOT NULL CHECK (
        duration_ms BETWEEN 500 AND 30000 AND duration_ms % 100 = 0
    ),
    enabled         INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    created_at_ms   INTEGER NOT NULL CHECK (created_at_ms >= 0),
    UNIQUE (clip_id, at_ms),
    UNIQUE (id, clip_id)
) STRICT;

CREATE INDEX freezes_by_state ON freeze_frames(clip_id, enabled, at_ms);

CREATE TABLE annotations (
    id              INTEGER PRIMARY KEY,
    clip_id         INTEGER NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
    freeze_id       INTEGER,
    show_start_ms   INTEGER,
    show_end_ms     INTEGER,
    shape_type      TEXT NOT NULL CHECK (
        shape_type IN ('path', 'ellipse', 'rect', 'polygon', 'magnifier', 'text')
    ),
    z_index         INTEGER NOT NULL,
    visible         INTEGER NOT NULL CHECK (visible IN (0, 1)),
    locked          INTEGER NOT NULL CHECK (locked IN (0, 1)),
    geometry_json   TEXT NOT NULL CHECK (
        CASE WHEN json_valid(geometry_json) THEN json_type(geometry_json) = 'object' ELSE 0 END
    ),
    style_json      TEXT NOT NULL CHECK (
        CASE WHEN json_valid(style_json) THEN json_type(style_json) = 'object' ELSE 0 END
    ),
    created_at_ms   INTEGER NOT NULL CHECK (created_at_ms >= 0),
    CHECK (
        (freeze_id IS NOT NULL AND show_start_ms IS NULL AND show_end_ms IS NULL)
        OR (freeze_id IS NULL AND show_start_ms IS NOT NULL AND show_end_ms IS NOT NULL
            AND show_start_ms >= 0 AND show_end_ms > show_start_ms)
    ),
    FOREIGN KEY (freeze_id, clip_id) REFERENCES freeze_frames(id, clip_id) ON DELETE CASCADE
) STRICT;

CREATE INDEX annotations_by_layer ON annotations(clip_id, freeze_id, z_index, id);
CREATE INDEX annotations_by_time ON annotations(clip_id, show_start_ms, show_end_ms)
    WHERE freeze_id IS NULL;

PRAGMA user_version = 2;
COMMIT;
