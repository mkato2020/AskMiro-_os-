"""
database.py — AskMiro Lead Intelligence OS
SQLite data layer with schema versioning.
Designed so the CREATE TABLE statements map cleanly to PostgreSQL DDL.
All SQL is explicit — no magic ORM.
"""

import sqlite3
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Optional, List, Any, Dict

from config import DB_PATH
from models import (
    RawLead, LeadRecord, PipelineLead,
    OutreachPackage, Contract, ScraperJob,
)

logger = logging.getLogger(__name__)


# ── Schema DDL ───────────────────────────────────────────────────────────────

SCHEMA_VERSION = 5

DDL = """
-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ── Layer 1: Raw ingestion log ──────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS raw_leads (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    place_id        TEXT    NOT NULL UNIQUE,
    business_name   TEXT    NOT NULL,
    raw_sector      TEXT,
    address         TEXT,
    latitude        REAL,
    longitude       REAL,
    website         TEXT,
    phone           TEXT,
    rating          REAL,
    review_count    INTEGER,
    google_maps_url TEXT,
    source_query    TEXT,
    source_system   TEXT    NOT NULL DEFAULT 'google_places',
    date_collected  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ── Layer 1: Master lead intelligence table ─────────────────────────────────
CREATE TABLE IF NOT EXISTS lead_records (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    place_id                TEXT    NOT NULL UNIQUE,
    business_name           TEXT    NOT NULL,
    raw_sector              TEXT,
    normalized_sector       TEXT,
    borough                 TEXT,
    address                 TEXT,
    postcode                TEXT,
    latitude                REAL,
    longitude               REAL,
    website                 TEXT,
    phone                   TEXT,
    rating                  REAL,
    review_count            INTEGER,
    google_maps_url         TEXT,
    source_query            TEXT,
    source_system           TEXT,
    date_collected          TEXT,

    -- Enrichment flags
    has_phone               INTEGER NOT NULL DEFAULT 0,
    has_website             INTEGER NOT NULL DEFAULT 0,
    postcode_extracted      INTEGER NOT NULL DEFAULT 0,

    -- AI classification
    ai_business_type        TEXT,
    ai_sub_sector           TEXT,
    ai_decision_maker_type  TEXT,
    ai_is_cleaning_target   INTEGER,
    ai_classification_note  TEXT,

    -- Scoring
    priority_score          INTEGER NOT NULL DEFAULT 0,
    score_reason            TEXT,
    high_value_target       INTEGER NOT NULL DEFAULT 0,
    likely_multi_site       INTEGER NOT NULL DEFAULT 0,
    next_best_action        TEXT,

    -- Website intelligence
    website_summary         TEXT,
    website_business_type   TEXT,
    website_pain_points     TEXT,
    website_scraped_at      TEXT,

    -- Buying signals
    buying_signal_score     INTEGER NOT NULL DEFAULT 0,
    buying_signal_types     TEXT,
    move_signal             INTEGER NOT NULL DEFAULT 0,
    expansion_signal        INTEGER NOT NULL DEFAULT 0,
    refurb_signal           INTEGER NOT NULL DEFAULT 0,
    hiring_signal           INTEGER NOT NULL DEFAULT 0,
    compliance_signal       INTEGER NOT NULL DEFAULT 0,
    review_signal           INTEGER NOT NULL DEFAULT 0,
    multi_site_signal       INTEGER NOT NULL DEFAULT 0,
    trigger_summary         TEXT,
    recommended_offer       TEXT,
    recommended_channel     TEXT,
    timing_urgency          TEXT,
    likely_buyer_role       TEXT,

    -- Pipeline state
    pipeline_status         TEXT    NOT NULL DEFAULT 'raw',

    -- Metadata
    created_at              TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at              TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_leads_borough      ON lead_records(borough);
CREATE INDEX IF NOT EXISTS idx_leads_sector       ON lead_records(normalized_sector);
CREATE INDEX IF NOT EXISTS idx_leads_score        ON lead_records(priority_score DESC);
CREATE INDEX IF NOT EXISTS idx_leads_status       ON lead_records(pipeline_status);
CREATE INDEX IF NOT EXISTS idx_leads_hvt          ON lead_records(high_value_target);

-- ── Layer 4: Sales pipeline ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS pipeline_leads (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    place_id            TEXT    NOT NULL UNIQUE,
    business_name       TEXT    NOT NULL,
    sector              TEXT,
    borough             TEXT,
    owner               TEXT,
    status              TEXT    NOT NULL DEFAULT 'new',
    contact_date        TEXT,
    contact_channel     TEXT,
    outreach_message_id TEXT,
    reply_status        TEXT,
    quote_status        TEXT,
    last_activity       TEXT,
    next_follow_up      TEXT,
    notes               TEXT,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (place_id) REFERENCES lead_records(place_id)
);

CREATE INDEX IF NOT EXISTS idx_pipeline_status     ON pipeline_leads(status);
CREATE INDEX IF NOT EXISTS idx_pipeline_followup   ON pipeline_leads(next_follow_up);
CREATE INDEX IF NOT EXISTS idx_pipeline_owner      ON pipeline_leads(owner);

-- ── Outreach packages ───────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS outreach_packages (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    place_id          TEXT    NOT NULL,
    cold_email        TEXT,
    call_opener       TEXT,
    linkedin_intro    TEXT,
    follow_up_email   TEXT,
    site_visit_brief  TEXT,
    generated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    model_used        TEXT,
    FOREIGN KEY (place_id) REFERENCES lead_records(place_id)
);

-- ── Layer 5: Contracts ──────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS contracts (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    place_id                  TEXT    NOT NULL UNIQUE,
    client_name               TEXT    NOT NULL,
    site_address              TEXT,
    service_type              TEXT,
    cleaning_frequency        TEXT,
    contract_value_gbp        REAL,
    contract_start_date       TEXT,
    contract_end_date         TEXT,
    assigned_team             TEXT,
    service_notes             TEXT,
    operations_notes          TEXT,
    qa_schedule               TEXT,
    account_status            TEXT    NOT NULL DEFAULT 'active',
    ai_handoff_summary        TEXT,
    ai_first_clean_checklist  TEXT,
    ai_risk_flags             TEXT,
    created_at                TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at                TEXT    NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (place_id) REFERENCES lead_records(place_id)
);

-- ── Scraper job log ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS scraper_jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    query         TEXT    NOT NULL,
    borough       TEXT    NOT NULL,
    sector        TEXT    NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'pending',
    results_count INTEGER NOT NULL DEFAULT 0,
    error_msg     TEXT,
    started_at    TEXT,
    completed_at  TEXT,
    UNIQUE(query, borough)
);
"""


# ── Connection management ────────────────────────────────────────────────────

def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")       # crash-safe writes
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")     # balanced performance/safety
    return conn


@contextmanager
def db_connection() -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()




SIGNAL_COLUMNS = {
    "buying_signal_score": "INTEGER NOT NULL DEFAULT 0",
    "buying_signal_types": "TEXT",
    "move_signal": "INTEGER NOT NULL DEFAULT 0",
    "expansion_signal": "INTEGER NOT NULL DEFAULT 0",
    "refurb_signal": "INTEGER NOT NULL DEFAULT 0",
    "hiring_signal": "INTEGER NOT NULL DEFAULT 0",
    "compliance_signal": "INTEGER NOT NULL DEFAULT 0",
    "review_signal": "INTEGER NOT NULL DEFAULT 0",
    "multi_site_signal": "INTEGER NOT NULL DEFAULT 0",
    "trigger_summary": "TEXT",
    "recommended_offer": "TEXT",
    "recommended_channel": "TEXT",
    "timing_urgency": "TEXT",
    "likely_buyer_role": "TEXT",
}

def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

def _ensure_signal_columns(conn: sqlite3.Connection) -> None:
    existing = _table_columns(conn, 'lead_records')
    for col, ddl in SIGNAL_COLUMNS.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE lead_records ADD COLUMN {col} {ddl}")

# ── Initialisation ───────────────────────────────────────────────────────────

def init_db() -> None:
    """Create all tables and stamp schema version."""
    with db_connection() as conn:
        conn.executescript(DDL)
        _ensure_signal_columns(conn)
        existing = conn.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if not existing or existing["version"] < SCHEMA_VERSION:
            conn.execute(
                "INSERT OR REPLACE INTO schema_version(version) VALUES(?)",
                (SCHEMA_VERSION,)
            )
    logger.info("Database initialised at %s (schema v%d)", DB_PATH, SCHEMA_VERSION)


# ── Raw Lead CRUD ────────────────────────────────────────────────────────────

def upsert_raw_lead(raw: RawLead) -> bool:
    """Insert raw lead; skip silently if place_id already exists. Returns True if inserted."""
    sql = """
        INSERT OR IGNORE INTO raw_leads
        (place_id, business_name, raw_sector, address, latitude, longitude,
         website, phone, rating, review_count, google_maps_url,
         source_query, source_system, date_collected)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """
    with db_connection() as conn:
        cursor = conn.execute(sql, (
            raw.place_id, raw.business_name, raw.raw_sector,
            raw.address, raw.latitude, raw.longitude,
            raw.website, raw.phone, raw.rating, raw.review_count,
            raw.google_maps_url, raw.source_query, raw.source_system,
            raw.date_collected.isoformat(),
        ))
        return cursor.rowcount > 0


def get_uncleaned_raw_leads() -> List[sqlite3.Row]:
    """Raw leads not yet promoted to lead_records."""
    sql = """
        SELECT r.* FROM raw_leads r
        LEFT JOIN lead_records lr ON r.place_id = lr.place_id
        WHERE lr.place_id IS NULL
    """
    with db_connection() as conn:
        return conn.execute(sql).fetchall()


# ── Lead Record CRUD ─────────────────────────────────────────────────────────

def upsert_lead_record(lead: LeadRecord) -> None:
    sql = """
        INSERT INTO lead_records
        (place_id, business_name, raw_sector, normalized_sector, borough,
         address, postcode, latitude, longitude, website, phone, rating,
         review_count, google_maps_url, source_query, source_system,
         date_collected, has_phone, has_website, postcode_extracted,
         ai_business_type, ai_sub_sector, ai_decision_maker_type,
         ai_is_cleaning_target, ai_classification_note,
         priority_score, score_reason, high_value_target, likely_multi_site,
         next_best_action, website_summary, website_business_type,
         website_pain_points, website_scraped_at,
         buying_signal_score, buying_signal_types, move_signal, expansion_signal,
         refurb_signal, hiring_signal, compliance_signal, review_signal,
         multi_site_signal, trigger_summary, recommended_offer,
         recommended_channel, timing_urgency, likely_buyer_role,
         pipeline_status, created_at, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(place_id) DO UPDATE SET
            normalized_sector       = excluded.normalized_sector,
            borough                 = excluded.borough,
            postcode                = excluded.postcode,
            has_phone               = excluded.has_phone,
            has_website             = excluded.has_website,
            postcode_extracted      = excluded.postcode_extracted,
            ai_business_type        = excluded.ai_business_type,
            ai_sub_sector           = excluded.ai_sub_sector,
            ai_decision_maker_type  = excluded.ai_decision_maker_type,
            ai_is_cleaning_target   = excluded.ai_is_cleaning_target,
            ai_classification_note  = excluded.ai_classification_note,
            priority_score          = excluded.priority_score,
            score_reason            = excluded.score_reason,
            high_value_target       = excluded.high_value_target,
            likely_multi_site       = excluded.likely_multi_site,
            next_best_action        = excluded.next_best_action,
            website_summary         = excluded.website_summary,
            website_business_type   = excluded.website_business_type,
            website_pain_points     = excluded.website_pain_points,
            website_scraped_at      = excluded.website_scraped_at,
            buying_signal_score     = excluded.buying_signal_score,
            buying_signal_types     = excluded.buying_signal_types,
            move_signal             = excluded.move_signal,
            expansion_signal        = excluded.expansion_signal,
            refurb_signal           = excluded.refurb_signal,
            hiring_signal           = excluded.hiring_signal,
            compliance_signal       = excluded.compliance_signal,
            review_signal           = excluded.review_signal,
            multi_site_signal       = excluded.multi_site_signal,
            trigger_summary         = excluded.trigger_summary,
            recommended_offer       = excluded.recommended_offer,
            recommended_channel     = excluded.recommended_channel,
            timing_urgency          = excluded.timing_urgency,
            likely_buyer_role       = excluded.likely_buyer_role,
            pipeline_status         = excluded.pipeline_status,
            updated_at              = datetime('now')
    """
    from datetime import datetime as _dt
    now = _dt.utcnow().isoformat()

    with db_connection() as conn:
        conn.execute(sql, (
            lead.place_id, lead.business_name, lead.raw_sector,
            lead.normalized_sector, lead.borough, lead.address,
            lead.postcode, lead.latitude, lead.longitude,
            lead.website, lead.phone, lead.rating, lead.review_count,
            lead.google_maps_url, lead.source_query, lead.source_system,
            lead.date_collected.isoformat() if isinstance(lead.date_collected, _dt) else lead.date_collected,
            int(lead.has_phone), int(lead.has_website), int(lead.postcode_extracted),
            lead.ai_business_type, lead.ai_sub_sector, lead.ai_decision_maker_type,
            int(lead.ai_is_cleaning_target) if lead.ai_is_cleaning_target is not None else None,
            lead.ai_classification_note,
            lead.priority_score, lead.score_reason,
            int(lead.high_value_target), int(lead.likely_multi_site),
            lead.next_best_action,
            lead.website_summary, lead.website_business_type, lead.website_pain_points,
            lead.website_scraped_at.isoformat() if isinstance(lead.website_scraped_at, _dt) else lead.website_scraped_at,
            lead.buying_signal_score, lead.buying_signal_types, int(lead.move_signal), int(lead.expansion_signal),
            int(lead.refurb_signal), int(lead.hiring_signal), int(lead.compliance_signal), int(lead.review_signal),
            int(lead.multi_site_signal), lead.trigger_summary, lead.recommended_offer,
            lead.recommended_channel, lead.timing_urgency, lead.likely_buyer_role,
            lead.pipeline_status,
            now, now,
        ))


def get_lead_by_place_id(place_id: str) -> Optional[sqlite3.Row]:
    with db_connection() as conn:
        return conn.execute(
            "SELECT * FROM lead_records WHERE place_id = ?", (place_id,)
        ).fetchone()


def get_leads_for_scoring(limit: int = 5000) -> List[sqlite3.Row]:
    """Leads that need a (re)score — not yet in pipeline."""
    sql = """
        SELECT * FROM lead_records
        WHERE pipeline_status = 'raw'
        ORDER BY created_at DESC
        LIMIT ?
    """
    with db_connection() as conn:
        return conn.execute(sql, (limit,)).fetchall()


def get_top_leads(limit: int = 100, min_score: int = 60) -> List[sqlite3.Row]:
    sql = """
        SELECT * FROM lead_records
        WHERE priority_score >= ?
          AND pipeline_status NOT IN ('in_pipeline','won','lost')
          AND ai_is_cleaning_target = 1
        ORDER BY priority_score DESC, buying_signal_score DESC, rating DESC
        LIMIT ?
    """
    with db_connection() as conn:
        return conn.execute(sql, (min_score, limit)).fetchall()


def update_lead_score(place_id: str, score: int, reason: str,
                      high_value: bool, multi_site: bool, next_action: str) -> None:
    sql = """
        UPDATE lead_records SET
            priority_score   = ?,
            score_reason     = ?,
            high_value_target = ?,
            likely_multi_site = ?,
            next_best_action  = ?,
            updated_at        = datetime('now')
        WHERE place_id = ?
    """
    with db_connection() as conn:
        conn.execute(sql, (score, reason, int(high_value), int(multi_site), next_action, place_id))


def update_ai_classification(place_id: str, business_type: str, sub_sector: str,
                              dm_type: str, is_target: bool, note: str) -> None:
    sql = """
        UPDATE lead_records SET
            ai_business_type        = ?,
            ai_sub_sector           = ?,
            ai_decision_maker_type  = ?,
            ai_is_cleaning_target   = ?,
            ai_classification_note  = ?,
            updated_at              = datetime('now')
        WHERE place_id = ?
    """
    with db_connection() as conn:
        conn.execute(sql, (business_type, sub_sector, dm_type, int(is_target), note, place_id))


def update_website_intelligence(place_id: str, summary: str,
                                biz_type: str, pain_points: str) -> None:
    from datetime import datetime as _dt
    sql = """
        UPDATE lead_records SET
            website_summary       = ?,
            website_business_type = ?,
            website_pain_points   = ?,
            website_scraped_at    = datetime('now'),
            updated_at            = datetime('now')
        WHERE place_id = ?
    """
    with db_connection() as conn:
        conn.execute(sql, (summary, biz_type, pain_points, place_id))




def get_leads_for_signal_detection(limit: int = 5000, force: bool = False) -> List[sqlite3.Row]:
    sql = """
        SELECT * FROM lead_records
        WHERE ai_business_type IS NOT NULL
          AND ({clause})
        ORDER BY created_at DESC
        LIMIT ?
    """.format(clause='1=1' if force else "trigger_summary IS NULL OR trigger_summary = ''")
    with db_connection() as conn:
        return conn.execute(sql, (limit,)).fetchall()

def update_buying_signals(place_id: str, payload: Dict[str, Any]) -> None:
    sql = """
        UPDATE lead_records SET
            buying_signal_score=?, buying_signal_types=?, move_signal=?, expansion_signal=?, refurb_signal=?,
            hiring_signal=?, compliance_signal=?, review_signal=?, multi_site_signal=?, trigger_summary=?,
            recommended_offer=?, recommended_channel=?, timing_urgency=?, likely_buyer_role=?, updated_at=datetime('now')
        WHERE place_id = ?
    """
    with db_connection() as conn:
        conn.execute(sql, (
            payload.get('buying_signal_score', 0), payload.get('buying_signal_types', ''), int(payload.get('move_signal', False)),
            int(payload.get('expansion_signal', False)), int(payload.get('refurb_signal', False)), int(payload.get('hiring_signal', False)),
            int(payload.get('compliance_signal', False)), int(payload.get('review_signal', False)), int(payload.get('multi_site_signal', False)),
            payload.get('trigger_summary'), payload.get('recommended_offer'), payload.get('recommended_channel'),
            payload.get('timing_urgency'), payload.get('likely_buyer_role'), place_id,
        ))

def get_pipeline_leads_by_place_id(place_id: str) -> Optional[sqlite3.Row]:
    with db_connection() as conn:
        return conn.execute("SELECT * FROM pipeline_leads WHERE place_id = ?", (place_id,)).fetchone()

# ── Pipeline CRUD ────────────────────────────────────────────────────────────

def add_to_pipeline(lead: PipelineLead) -> None:
    sql = """
        INSERT OR IGNORE INTO pipeline_leads
        (place_id, business_name, sector, borough, owner, status,
         contact_date, contact_channel, outreach_message_id, reply_status,
         quote_status, last_activity, next_follow_up, notes, created_at, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'),datetime('now'))
    """
    with db_connection() as conn:
        conn.execute(sql, (
            lead.place_id, lead.business_name, lead.sector, lead.borough,
            lead.owner, lead.status,
            lead.contact_date.isoformat() if lead.contact_date else None,
            lead.contact_channel, lead.outreach_message_id, lead.reply_status,
            lead.quote_status,
            lead.last_activity.isoformat() if lead.last_activity else None,
            lead.next_follow_up.isoformat() if lead.next_follow_up else None,
            lead.notes,
        ))
    # Mark the master record
    with db_connection() as conn:
        conn.execute(
            "UPDATE lead_records SET pipeline_status='in_pipeline', updated_at=datetime('now') WHERE place_id=?",
            (lead.place_id,)
        )


def update_pipeline_status(place_id: str, status: str, notes: str = None) -> None:
    from datetime import datetime as _dt
    sql = """
        UPDATE pipeline_leads SET
            status        = ?,
            last_activity = datetime('now'),
            notes         = COALESCE(?, notes),
            updated_at    = datetime('now')
        WHERE place_id = ?
    """
    with db_connection() as conn:
        conn.execute(sql, (status, notes, place_id))
    if status == "won":
        with db_connection() as conn:
            conn.execute(
                "UPDATE lead_records SET pipeline_status='won', updated_at=datetime('now') WHERE place_id=?",
                (place_id,)
            )


def get_pipeline_leads(status: str = None) -> List[sqlite3.Row]:
    if status:
        sql = "SELECT * FROM pipeline_leads WHERE status = ? ORDER BY next_follow_up ASC"
        with db_connection() as conn:
            return conn.execute(sql, (status,)).fetchall()
    with db_connection() as conn:
        return conn.execute(
            "SELECT * FROM pipeline_leads ORDER BY next_follow_up ASC"
        ).fetchall()


def get_overdue_followups() -> List[sqlite3.Row]:
    sql = """
        SELECT * FROM pipeline_leads
        WHERE next_follow_up < date('now')
          AND status NOT IN ('won','lost','dormant')
        ORDER BY next_follow_up ASC
    """
    with db_connection() as conn:
        return conn.execute(sql).fetchall()


# ── Outreach CRUD ────────────────────────────────────────────────────────────

def save_outreach(pkg: OutreachPackage) -> None:
    sql = """
        INSERT INTO outreach_packages
        (place_id, cold_email, call_opener, linkedin_intro,
         follow_up_email, site_visit_brief, generated_at, model_used)
        VALUES (?,?,?,?,?,?,datetime('now'),?)
    """
    with db_connection() as conn:
        conn.execute(sql, (
            pkg.place_id, pkg.cold_email, pkg.call_opener,
            pkg.linkedin_intro, pkg.follow_up_email,
            pkg.site_visit_brief, pkg.model_used,
        ))


def get_outreach(place_id: str) -> Optional[sqlite3.Row]:
    with db_connection() as conn:
        return conn.execute(
            "SELECT * FROM outreach_packages WHERE place_id = ? ORDER BY id DESC LIMIT 1",
            (place_id,)
        ).fetchone()


# ── Contracts CRUD ───────────────────────────────────────────────────────────

def create_contract(contract: Contract) -> None:
    sql = """
        INSERT OR REPLACE INTO contracts
        (place_id, client_name, site_address, service_type, cleaning_frequency,
         contract_value_gbp, contract_start_date, contract_end_date,
         assigned_team, service_notes, operations_notes, qa_schedule,
         account_status, ai_handoff_summary, ai_first_clean_checklist,
         ai_risk_flags, created_at, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'),datetime('now'))
    """
    with db_connection() as conn:
        conn.execute(sql, (
            contract.place_id, contract.client_name, contract.site_address,
            contract.service_type, contract.cleaning_frequency,
            contract.contract_value_gbp,
            contract.contract_start_date.isoformat() if contract.contract_start_date else None,
            contract.contract_end_date.isoformat() if contract.contract_end_date else None,
            contract.assigned_team, contract.service_notes,
            contract.operations_notes, contract.qa_schedule,
            contract.account_status, contract.ai_handoff_summary,
            contract.ai_first_clean_checklist, contract.ai_risk_flags,
        ))


def get_active_contracts() -> List[sqlite3.Row]:
    with db_connection() as conn:
        return conn.execute(
            "SELECT * FROM contracts WHERE account_status = 'active' ORDER BY contract_start_date DESC"
        ).fetchall()


# ── Scraper Job State ────────────────────────────────────────────────────────

def register_scraper_jobs(jobs: List[tuple]) -> None:
    """Batch-register (query, borough, sector) tuples as pending jobs."""
    sql = "INSERT OR IGNORE INTO scraper_jobs (query, borough, sector) VALUES (?,?,?)"
    with db_connection() as conn:
        conn.executemany(sql, jobs)


def get_pending_scraper_jobs() -> List[sqlite3.Row]:
    with db_connection() as conn:
        return conn.execute(
            "SELECT * FROM scraper_jobs WHERE status IN ('pending','failed') ORDER BY id ASC"
        ).fetchall()


def mark_job_running(job_id: int) -> None:
    with db_connection() as conn:
        conn.execute(
            "UPDATE scraper_jobs SET status='running', started_at=datetime('now') WHERE id=?",
            (job_id,)
        )


def mark_job_complete(job_id: int, results_count: int) -> None:
    with db_connection() as conn:
        conn.execute(
            "UPDATE scraper_jobs SET status='complete', results_count=?, completed_at=datetime('now') WHERE id=?",
            (results_count, job_id)
        )


def mark_job_failed(job_id: int, error: str) -> None:
    with db_connection() as conn:
        conn.execute(
            "UPDATE scraper_jobs SET status='failed', error_msg=? WHERE id=?",
            (error, job_id)
        )
