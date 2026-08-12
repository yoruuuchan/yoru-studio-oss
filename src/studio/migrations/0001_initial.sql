-- 0001_initial: complete core data model for Yoru's creation studio (milestone 1A).
--
-- Authority: PRD v0.6 (frozen baseline) + Tech Assessment v1.2 Q1 table list.
-- Hard constraints from Assessment Appendix B, enforced in this DDL:
--   B.1  Explicit foreign keys everywhere; no polymorphic "owner_type + owner_id"
--        soft references. Dual nullable FKs + CHECK for ownership.
--   B.2  Per-event reminders in event_reminders; notification generation made
--        idempotent by UNIQUE(event_reminder_id, scheduled_for).
--   B.3  Tri-state time (datetime / all_day / fuzzy). all_day stores a local
--        date string + timezone and is NEVER converted to midnight UTC.
--   Q9   Integer `revision` optimistic locking on conflict-checked entities.
--   Q1/Q12  Low-cost collaboration reserve: minimal users/workspaces tables,
--        workspace_id + created_by on core tables, unique constraints and
--        indexes scoped by workspace_id. No permission logic.
--
-- Conventions:
--   * Timestamps are UTC ISO8601 TEXT ("YYYY-MM-DDTHH:MM:SSZ") except
--     schedule_events.local_date / fuzzy_anchor which are LOCAL date strings
--     ("YYYY-MM-DD") by design (B.3).
--   * Booleans are INTEGER 0/1 with CHECK.
--   * Status enums that encode PRD state machines are locked with CHECK;
--     extensible vocabularies (platform, deadline_type, asset_type, columns)
--     stay free TEXT validated at the application layer (PRD 11 extensibility).
--   * updated_at is maintained by the application layer (no triggers),
--     matching the proven Radar pattern.

-- ---------------------------------------------------------------------------
-- Collaboration reserve (minimal, no permission logic)
-- ---------------------------------------------------------------------------

CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE workspaces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    owner_user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- ---------------------------------------------------------------------------
-- Inbox (PRD 2.1): staging area before projects; 7-day recycle on discard
-- ---------------------------------------------------------------------------

CREATE TABLE inbox_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'radar')),
    first_reaction TEXT,
    links TEXT,
    -- Triple dedup keys (PRD 2.1, Assessment Q8). Uniqueness enforced by
    -- partial indexes below; NULLs allowed and not compared.
    radar_topic_id TEXT,
    canonical_url TEXT,
    idempotency_key TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'discarded', 'converted')),
    -- Discard = no projectization burden; kept 7 days for undo, then purged.
    discarded_at TEXT,
    purge_after TEXT,
    converted_mother_project_id INTEGER
        REFERENCES mother_projects(id) ON DELETE SET NULL,
    converted_via TEXT CHECK (converted_via IN ('standard', 'fast_track')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK (status <> 'discarded' OR (discarded_at IS NOT NULL AND purge_after IS NOT NULL))
);

CREATE UNIQUE INDEX ux_inbox_radar_topic
    ON inbox_items(workspace_id, radar_topic_id)
    WHERE radar_topic_id IS NOT NULL;
CREATE UNIQUE INDEX ux_inbox_canonical_url
    ON inbox_items(workspace_id, canonical_url)
    WHERE canonical_url IS NOT NULL;
CREATE UNIQUE INDEX ux_inbox_idempotency_key
    ON inbox_items(workspace_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE INDEX idx_inbox_status_time
    ON inbox_items(workspace_id, status, created_at DESC);

-- ---------------------------------------------------------------------------
-- Mother projects (PRD 2.2, 4.1): five-state lifecycle, no production stages
-- ---------------------------------------------------------------------------

CREATE TABLE mother_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    -- PRD 3.1 three formal categories + transitional 'unclassified' (PRD 2.2)
    category TEXT NOT NULL DEFAULT 'unclassified'
        CHECK (category IN ('personal', 'creation_spread', 'business', 'unclassified')),
    topic TEXT,
    creative_intent TEXT,
    core_view TEXT,
    target_audience TEXT,
    narrative_direction TEXT,
    -- Optional default column inherited by new sub-projects (PRD 3.2).
    -- Free TEXT slug validated at app layer: ai_hotspot / ai_coding /
    -- solo_works / special (= "特别项目/暂不归栏").
    default_column TEXT,
    -- Shared facts (PRD 2.2, all optional)
    source_info TEXT,
    test_environment TEXT,
    conclusions TEXT,
    risks TEXT,
    uncertainties TEXT,
    version_region TEXT,
    next_step TEXT,
    -- Five-state lifecycle (PRD 4.1)
    lifecycle TEXT NOT NULL DEFAULT 'unsorted'
        CHECK (lifecycle IN ('unsorted', 'active', 'paused', 'ended', 'archived')),
    -- End reason is mandatory-with-ended per PRD 4.1 (enforced at app layer;
    -- kept nullable here so lifecycle can be corrected without data loss).
    end_reason TEXT
        CHECK (end_reason IN ('completed', 'abandoned', 'discontinued', 'other')),
    end_note TEXT,
    -- Pause bookkeeping (PRD 4.3, all optional). next_check_at feeds the
    -- overview hint "paused projects that reached their check time" (PRD 6.2).
    pause_reason TEXT,
    next_check_at TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    deleted_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX idx_mother_lifecycle
    ON mother_projects(workspace_id, lifecycle);
CREATE INDEX idx_mother_category
    ON mother_projects(workspace_id, category);

-- ---------------------------------------------------------------------------
-- Sub-projects (PRD 2.3, 4.2): lifecycle x publish intent; publish progress
-- is DERIVED at query time from platform_versions (Assessment Q2), never stored.
-- ---------------------------------------------------------------------------

CREATE TABLE sub_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    mother_project_id INTEGER NOT NULL REFERENCES mother_projects(id),
    name TEXT NOT NULL,
    sub_type TEXT NOT NULL
        CHECK (sub_type IN ('video', 'xhs_post', 'article', 'asset_delivery', 'other')),
    -- Six-state lifecycle (PRD 4.2). 'active' is the only state that puts a
    -- sub-project into calendar, countdowns and stats (PRD 4.4).
    lifecycle TEXT NOT NULL DEFAULT 'candidate'
        CHECK (lifecycle IN ('candidate', 'active', 'completed', 'paused', 'abandoned', 'archived')),
    publish_intent TEXT NOT NULL DEFAULT 'undecided'
        CHECK (publish_intent IN ('undecided', 'planned', 'not_planned')),
    -- Column slug; defaults from mother.default_column at creation, else
    -- 'special' (= 暂不归栏). Free TEXT, app-layer vocabulary (PRD 11).
    content_column TEXT NOT NULL DEFAULT 'special',
    goal TEXT,
    completion_criteria TEXT,
    target_reader TEXT,
    content_structure TEXT,
    next_step TEXT,
    -- Review status (PRD 8.4): only 'pending' enters the overview list.
    review_status TEXT NOT NULL DEFAULT 'none'
        CHECK (review_status IN ('none', 'pending', 'done', 'skipped')),
    -- Pause / abandon bookkeeping (PRD 4.3, all optional)
    pause_reason TEXT,
    next_check_at TEXT,
    abandon_reason TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    deleted_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX idx_sub_mother
    ON sub_projects(mother_project_id);
CREATE INDEX idx_sub_lifecycle
    ON sub_projects(workspace_id, lifecycle);
CREATE INDEX idx_sub_review
    ON sub_projects(workspace_id, review_status);

-- Checklist: the sole carrier of production progress inside a sub-project
-- (PRD 2.3 / 4.2 — no production-stage enum on sub-projects).

CREATE TABLE checklist_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    sub_project_id INTEGER NOT NULL REFERENCES sub_projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    is_done INTEGER NOT NULL DEFAULT 0 CHECK (is_done IN (0, 1)),
    done_at TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX idx_checklist_sub
    ON checklist_items(sub_project_id, sort_order);

-- ---------------------------------------------------------------------------
-- Platform versions (PRD 2.4, 7.4): adaptation layer under a sub-project
-- ---------------------------------------------------------------------------

CREATE TABLE platform_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    sub_project_id INTEGER NOT NULL REFERENCES sub_projects(id) ON DELETE CASCADE,
    -- Free TEXT platform slug (extensible per PRD 11); app-layer vocabulary:
    -- douyin / shipinhao / bilibili / xiaohongshu / gongzhonghao / other.
    platform TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'scheduled', 'published', 'cancelled')),
    title TEXT,
    description TEXT,
    tags TEXT,
    -- Planned or actual publish time depending on status; UTC ISO8601.
    publish_at TEXT,
    -- Required when status = 'published' unless publish_note substitutes
    -- (PRD 7.4 link rule) — enforced at the application layer.
    link TEXT,
    publish_note TEXT,
    diff_note TEXT,
    -- Ultra-light metrics backfill (PRD 7.4): free text, always optional.
    metrics_note TEXT,
    cover_attachment_id INTEGER REFERENCES attachments(id) ON DELETE SET NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX idx_pv_sub
    ON platform_versions(sub_project_id);
CREATE INDEX idx_pv_status
    ON platform_versions(workspace_id, status);

-- ---------------------------------------------------------------------------
-- Schedule events (PRD 5.1/5.2, Assessment Q3, B.1, B.3)
-- ---------------------------------------------------------------------------

CREATE TABLE schedule_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    event_type TEXT NOT NULL
        CHECK (event_type IN ('execution', 'deadline', 'publish', 'review')),
    title TEXT NOT NULL,
    -- B.1: sole primary owner = mother XOR sub project. Mother projects may
    -- own deadline events directly (PRD 5.1) — no fake sub-projects.
    mother_project_id INTEGER REFERENCES mother_projects(id) ON DELETE CASCADE,
    sub_project_id INTEGER REFERENCES sub_projects(id) ON DELETE CASCADE,
    -- B.3 tri-state time. Exactly one representation per mode:
    --   datetime: starts_at (UTC ISO8601), rendered in user timezone
    --   all_day:  local_date "YYYY-MM-DD" + timezone; overdue only after
    --             23:59:59 of that date IN THAT TIMEZONE (never midnight UTC)
    --   fuzzy:    fuzzy_type + fuzzy_anchor (local date of the period start:
    --             Monday for week, 1st for month, Saturday for weekend);
    --             no precise countdown is shown
    time_mode TEXT NOT NULL
        CHECK (time_mode IN ('datetime', 'all_day', 'fuzzy')),
    starts_at TEXT,
    local_date TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    fuzzy_type TEXT CHECK (fuzzy_type IN ('week', 'month', 'weekend')),
    fuzzy_anchor TEXT,
    -- Five states (PRD 5.1). Overdue is COMPUTED (planned + time passed),
    -- never stored. Postponement path 2 sets 'superseded' + a new event.
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned', 'done', 'cancelled', 'missed', 'superseded')),
    -- Deadline-only fields (PRD 5.1), nullable for other event types.
    is_hard INTEGER CHECK (is_hard IN (0, 1)),
    deadline_type TEXT,
    deadline_reason TEXT,
    consequence_note TEXT,
    missed_reason TEXT,
    supersedes_id INTEGER REFERENCES schedule_events(id) ON DELETE SET NULL,
    note TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK ((mother_project_id IS NULL) <> (sub_project_id IS NULL)),
    CHECK (
        (time_mode = 'datetime' AND starts_at IS NOT NULL)
        OR (time_mode = 'all_day' AND local_date IS NOT NULL)
        OR (time_mode = 'fuzzy' AND fuzzy_type IS NOT NULL AND fuzzy_anchor IS NOT NULL)
    )
);

CREATE INDEX idx_events_status
    ON schedule_events(workspace_id, status);
CREATE INDEX idx_events_mother
    ON schedule_events(mother_project_id);
CREATE INDEX idx_events_sub
    ON schedule_events(sub_project_id);
CREATE INDEX idx_events_supersedes
    ON schedule_events(supersedes_id);
CREATE INDEX idx_events_datetime
    ON schedule_events(workspace_id, time_mode, starts_at);
CREATE INDEX idx_events_local_date
    ON schedule_events(workspace_id, time_mode, local_date);

-- B.1: explicit association tables instead of polymorphic references.

CREATE TABLE event_platform_versions (
    event_id INTEGER NOT NULL REFERENCES schedule_events(id) ON DELETE CASCADE,
    platform_version_id INTEGER NOT NULL REFERENCES platform_versions(id) ON DELETE CASCADE,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (event_id, platform_version_id)
);

CREATE INDEX idx_epv_pv
    ON event_platform_versions(platform_version_id);

CREATE TABLE event_execution_records (
    event_id INTEGER NOT NULL REFERENCES schedule_events(id) ON DELETE CASCADE,
    execution_record_id INTEGER NOT NULL REFERENCES execution_records(id) ON DELETE CASCADE,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (event_id, execution_record_id)
);

CREATE INDEX idx_eer_er
    ON event_execution_records(execution_record_id);

-- ---------------------------------------------------------------------------
-- Reminders & notifications (B.2: layered, idempotent generation)
-- ---------------------------------------------------------------------------

CREATE TABLE event_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    event_id INTEGER NOT NULL REFERENCES schedule_events(id) ON DELETE CASCADE,
    -- Preset kind drives recalculation of remind_at when the event time
    -- changes (custom reminders keep their absolute time).
    offset_kind TEXT NOT NULL DEFAULT 'custom'
        CHECK (offset_kind IN ('d7', 'd3', 'd1', 'day_of', 'custom')),
    remind_at TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'in_app',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    -- Set when the notification row is written; cleared when remind_at is
    -- recalculated so the reminder fires again for the new time.
    generated_at TEXT,
    failure_reason TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX idx_reminders_event
    ON event_reminders(event_id);
-- Scheduler scan: due reminders not yet generated.
CREATE INDEX idx_reminders_due
    ON event_reminders(remind_at)
    WHERE enabled = 1 AND generated_at IS NULL;

CREATE TABLE notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    -- SET NULL keeps notification history if a reminder setting is deleted;
    -- deleting the event cascades and removes its notifications entirely.
    event_reminder_id INTEGER REFERENCES event_reminders(id) ON DELETE SET NULL,
    event_id INTEGER NOT NULL REFERENCES schedule_events(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    body TEXT,
    -- Snapshot of remind_at at generation time. The UNIQUE below is the B.2
    -- idempotency guarantee: rescans, restarts and overlapping ticks cannot
    -- produce duplicate notifications for the same reminder occurrence.
    scheduled_for TEXT NOT NULL,
    generated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    read_at TEXT,
    failure_reason TEXT,
    UNIQUE (event_reminder_id, scheduled_for)
);

CREATE INDEX idx_notifications_unread
    ON notifications(workspace_id, read_at, generated_at DESC);
CREATE INDEX idx_notifications_event
    ON notifications(event_id);

-- ---------------------------------------------------------------------------
-- Execution records (PRD 8.3): owned by mother XOR sub project (B.1 pattern;
-- mother-level shoots feed multiple sub-projects, PRD 6.3)
-- ---------------------------------------------------------------------------

CREATE TABLE execution_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    mother_project_id INTEGER REFERENCES mother_projects(id) ON DELETE CASCADE,
    sub_project_id INTEGER REFERENCES sub_projects(id) ON DELETE CASCADE,
    -- Free TEXT: 主拍/补拍/录屏/测试/写作/排版/custom (PRD 8.3, extensible)
    record_type TEXT NOT NULL,
    title TEXT,
    planned_note TEXT,
    actual_at TEXT,
    actual_note TEXT,
    -- Resources & environment (PRD 8.3, all optional)
    location TEXT,
    weather TEXT,
    network TEXT,
    equipment TEXT,
    tools TEXT,
    people TEXT,
    props TEXT,
    preparation TEXT,
    result TEXT CHECK (result IN ('completed', 'partial', 'failed', 'cancelled')),
    problems_next TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK ((mother_project_id IS NULL) <> (sub_project_id IS NULL))
);

CREATE INDEX idx_er_mother
    ON execution_records(mother_project_id);
CREATE INDEX idx_er_sub
    ON execution_records(sub_project_id);

-- ---------------------------------------------------------------------------
-- Storyboard shots (PRD 7.2; primary UI lands in 1B, schema complete now)
-- ---------------------------------------------------------------------------

CREATE TABLE storyboard_shots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    sub_project_id INTEGER NOT NULL REFERENCES sub_projects(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    -- Everything optional except the picture description (PRD 7.2).
    description TEXT NOT NULL,
    shot_size TEXT,
    camera_position TEXT,
    movement TEXT,
    equipment TEXT,
    location TEXT,
    props TEXT,
    sound TEXT,
    -- Field-mode status marks (PRD 7.2): 未拍/完成/需补拍/失败/取消
    shot_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (shot_status IN ('pending', 'done', 'retake', 'failed', 'cancelled')),
    field_note TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX idx_shots_sub
    ON storyboard_shots(sub_project_id, sort_order);

-- ---------------------------------------------------------------------------
-- Long-term assets (PRD 2.5) + explicit reuse links (B.1)
-- ---------------------------------------------------------------------------

CREATE TABLE assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    -- Free TEXT: prompt/skill/template/script_structure/shot_method/... (PRD 2.5)
    asset_type TEXT,
    -- Birthplace (B.1 relaxed CHECK: at most one owner; both NULL = an
    -- independent asset not born from any project).
    mother_project_id INTEGER REFERENCES mother_projects(id) ON DELETE SET NULL,
    sub_project_id INTEGER REFERENCES sub_projects(id) ON DELETE SET NULL,
    -- Text-bodied assets (prompts, snippets) live here; files attach via
    -- attachments; external/local artifacts tracked by location_note.
    content TEXT,
    location_note TEXT,
    source_note TEXT,
    version TEXT,
    license TEXT,
    reuse_note TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK (mother_project_id IS NULL OR sub_project_id IS NULL)
);

CREATE INDEX idx_assets_ws
    ON assets(workspace_id, created_at DESC);
CREATE INDEX idx_assets_mother
    ON assets(mother_project_id);
CREATE INDEX idx_assets_sub
    ON assets(sub_project_id);

-- Reuse references: which project pulls in which asset (PRD 2.5 "mother and
-- sub projects can both link assets"). Exactly one referrer per row (B.1).

CREATE TABLE asset_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    mother_project_id INTEGER REFERENCES mother_projects(id) ON DELETE CASCADE,
    sub_project_id INTEGER REFERENCES sub_projects(id) ON DELETE CASCADE,
    reuse_note TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK ((mother_project_id IS NULL) <> (sub_project_id IS NULL))
);

-- Partial unique indexes: NULLs never collide in SQLite UNIQUE, so dedup
-- must be scoped per owner column.
CREATE UNIQUE INDEX ux_asset_links_mother
    ON asset_links(asset_id, mother_project_id)
    WHERE mother_project_id IS NOT NULL;
CREATE UNIQUE INDEX ux_asset_links_sub
    ON asset_links(asset_id, sub_project_id)
    WHERE sub_project_id IS NOT NULL;
CREATE INDEX idx_asset_links_mother
    ON asset_links(mother_project_id);
CREATE INDEX idx_asset_links_sub
    ON asset_links(sub_project_id);

-- ---------------------------------------------------------------------------
-- Review records (PRD 8.4): one per sub-project, light fields + full extras,
-- everything nullable — structure, not obligation.
-- ---------------------------------------------------------------------------

CREATE TABLE review_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    sub_project_id INTEGER NOT NULL UNIQUE REFERENCES sub_projects(id) ON DELETE CASCADE,
    review_kind TEXT NOT NULL DEFAULT 'light'
        CHECK (review_kind IN ('light', 'full')),
    -- Light review (PRD 8.4)
    satisfaction TEXT,
    intent_realized TEXT,
    biggest_problem TEXT,
    next_adjustment TEXT,
    reusable_assets_note TEXT,
    -- Full review extras (PRD 8.4)
    production_time_note TEXT,
    publish_data_note TEXT,
    platform_diff_note TEXT,
    packaging_note TEXT,
    workflow_issues TEXT,
    derived_content_note TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- ---------------------------------------------------------------------------
-- Attachments (Assessment Q6, 5.2): uploaded images + path refs + external
-- links + text notes, mounted on exactly one host via explicit FKs (B.1).
-- ---------------------------------------------------------------------------

CREATE TABLE attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    -- Mount points: exactly one non-NULL. Covers shared material on mothers,
    -- galleries/covers on subs, shot reference images, asset files.
    mother_project_id INTEGER REFERENCES mother_projects(id),
    sub_project_id INTEGER REFERENCES sub_projects(id),
    storyboard_shot_id INTEGER REFERENCES storyboard_shots(id),
    asset_id INTEGER REFERENCES assets(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('uploaded', 'path_ref', 'external_link', 'text_note')),
    role TEXT NOT NULL DEFAULT 'general',
    caption TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    -- kind = 'uploaded': random storage name, original name kept only in DB
    -- (Assessment 5.2 — no client path components ever).
    storage_name TEXT,
    original_name TEXT,
    relative_path TEXT,
    sha256 TEXT,
    byte_size INTEGER,
    mime_type TEXT,
    thumb_path TEXT,
    image_width INTEGER,
    image_height INTEGER,
    -- kind = 'path_ref' | 'external_link': location string, never verified.
    location TEXT,
    -- kind = 'text_note': inline text material (e.g. shared prompts).
    text_content TEXT,
    -- Soft delete; physical file moves to a recycle dir for 30 days (5.2).
    deleted_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK (
        (mother_project_id IS NOT NULL) + (sub_project_id IS NOT NULL)
        + (storyboard_shot_id IS NOT NULL) + (asset_id IS NOT NULL) = 1
    ),
    CHECK (kind <> 'uploaded'
        OR (storage_name IS NOT NULL AND relative_path IS NOT NULL AND sha256 IS NOT NULL)),
    CHECK (kind NOT IN ('path_ref', 'external_link') OR location IS NOT NULL),
    CHECK (kind <> 'text_note' OR text_content IS NOT NULL)
);

CREATE INDEX idx_att_mother ON attachments(mother_project_id);
CREATE INDEX idx_att_sub ON attachments(sub_project_id);
CREATE INDEX idx_att_shot ON attachments(storyboard_shot_id);
CREATE INDEX idx_att_asset ON attachments(asset_id);
CREATE INDEX idx_att_deleted ON attachments(workspace_id, deleted_at);

-- ---------------------------------------------------------------------------
-- Activity log (Q1): key operation history — status changes, hard-deadline
-- edits keep old values (PRD 5.1). Explicit FK per referencable object (B.1:
-- no "object_type + object_id" anywhere), exactly one target per row.
-- ---------------------------------------------------------------------------

CREATE TABLE activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    actor_user_id INTEGER NOT NULL REFERENCES users(id),
    mother_project_id INTEGER REFERENCES mother_projects(id) ON DELETE CASCADE,
    sub_project_id INTEGER REFERENCES sub_projects(id) ON DELETE CASCADE,
    schedule_event_id INTEGER REFERENCES schedule_events(id) ON DELETE CASCADE,
    platform_version_id INTEGER REFERENCES platform_versions(id) ON DELETE CASCADE,
    inbox_item_id INTEGER REFERENCES inbox_items(id) ON DELETE CASCADE,
    asset_id INTEGER REFERENCES assets(id) ON DELETE CASCADE,
    execution_record_id INTEGER REFERENCES execution_records(id) ON DELETE CASCADE,
    storyboard_shot_id INTEGER REFERENCES storyboard_shots(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    field TEXT,
    old_value TEXT,
    new_value TEXT,
    detail TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK (
        (mother_project_id IS NOT NULL) + (sub_project_id IS NOT NULL)
        + (schedule_event_id IS NOT NULL) + (platform_version_id IS NOT NULL)
        + (inbox_item_id IS NOT NULL) + (asset_id IS NOT NULL)
        + (execution_record_id IS NOT NULL) + (storyboard_shot_id IS NOT NULL) = 1
    )
);

CREATE INDEX idx_log_mother ON activity_log(mother_project_id, created_at DESC);
CREATE INDEX idx_log_sub ON activity_log(sub_project_id, created_at DESC);
CREATE INDEX idx_log_event ON activity_log(schedule_event_id, created_at DESC);
CREATE INDEX idx_log_ws ON activity_log(workspace_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- Security (Radar 0005_security pattern, verbatim structure)
-- ---------------------------------------------------------------------------

CREATE TABLE auth_sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    csrf_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    revoked_at TEXT,
    client_ip_hash TEXT NOT NULL,
    user_agent_hash TEXT NOT NULL
);

CREATE INDEX idx_auth_sessions_expiry
    ON auth_sessions(expires_at);

CREATE TABLE login_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_ip_hash TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    success INTEGER NOT NULL CHECK (success IN (0, 1))
);

CREATE INDEX idx_login_attempts_ip_time
    ON login_attempts(client_ip_hash, attempted_at DESC);

CREATE TABLE security_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    client_ip_hash TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX idx_security_events_time
    ON security_events(created_at DESC);

-- ---------------------------------------------------------------------------
-- Operations: backups registry (Radar backups.py pattern) + migration audits
-- (Assessment 5.1: version, timing, integrity recorded per migration)
-- ---------------------------------------------------------------------------

CREATE TABLE database_backups (
    id TEXT PRIMARY KEY,
    backup_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    database_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    integrity_result TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE TABLE migration_audits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version TEXT NOT NULL,
    file_sha256 TEXT,
    backup_path TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL,
    integrity_result TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- Seed: single-account Alpha (PRD 12) — one user, one workspace, id 1 each.
-- ---------------------------------------------------------------------------

INSERT INTO users (id, username, display_name)
VALUES (1, 'yoru', 'Yoru');

INSERT INTO workspaces (id, name, owner_user_id)
VALUES (1, 'Yoru Studio', 1);
