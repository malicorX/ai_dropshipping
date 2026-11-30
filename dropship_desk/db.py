"""SQLite persistence for settings and candidates."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from dropship_desk import config
from dropship_desk.models import MarginSettings

# Don't overwrite these with a fresh Find PASS/FAIL.
_PROTECTED_STATUSES = frozenset({"listed", "drafted", "ebay_unpublished"})
_PIPELINE_STATUSES = ("ready", "drafted", "ebay_unpublished", "listed")
_CANDIDATE_COLS = (
    "id, asin, title, amazon_total, ebay_price, max_amazon_buy, "
    "status, offer_json, margin_json, hard_reject_json, "
    "created_at, updated_at, listing_draft_json, ebay_listing_json"
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    config.ensure_data_dir()
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asin TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                amazon_total REAL NOT NULL,
                ebay_price REAL NOT NULL,
                max_amazon_buy REAL NOT NULL,
                status TEXT NOT NULL,
                offer_json TEXT NOT NULL,
                margin_json TEXT NOT NULL,
                hard_reject_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        _dedupe_asins(conn)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS candidates_asin_uq ON candidates(asin)"
        )
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(candidates)").fetchall()
        }
        if "listing_draft_json" not in cols:
            conn.execute(
                "ALTER TABLE candidates ADD COLUMN listing_draft_json TEXT NOT NULL DEFAULT ''"
            )
        if "ebay_listing_json" not in cols:
            conn.execute(
                "ALTER TABLE candidates ADD COLUMN ebay_listing_json TEXT NOT NULL DEFAULT ''"
            )


def _dedupe_asins(conn: sqlite3.Connection) -> None:
    """Keep newest row per ASIN before unique index."""
    dupes = conn.execute(
        """
        SELECT asin FROM candidates
        GROUP BY asin
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    for row in dupes:
        asin = row["asin"]
        keep = conn.execute(
            """
            SELECT id FROM candidates WHERE asin = ?
            ORDER BY updated_at DESC, id DESC LIMIT 1
            """,
            (asin,),
        ).fetchone()
        if not keep:
            continue
        conn.execute(
            "DELETE FROM candidates WHERE asin = ? AND id != ?",
            (asin, keep["id"]),
        )


def get_margin_settings() -> MarginSettings:
    init_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", ("margin",)
        ).fetchone()
    if not row:
        return MarginSettings()
    return MarginSettings.model_validate_json(row["value"])


def ensure_margin_policy() -> MarginSettings:
    """Migrate old factory defaults (20 %, 50 %, 100 %) to 60 %; leave custom Settings alone."""
    current = get_margin_settings()
    if any(abs(current.min_margin_pct - old) < 1e-9 for old in (0.20, 0.50, 1.00)):
        return set_margin_settings(
            current.model_copy(update={"min_margin_eur": 5.0, "min_margin_pct": 0.60})
        )
    return current


def set_margin_settings(settings: MarginSettings) -> MarginSettings:
    init_db()
    payload = settings.model_dump_json()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO settings(key, value) VALUES(?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            ("margin", payload),
        )
    return settings


def get_candidate_by_asin(asin: str, *, read_only: bool = False) -> dict[str, Any] | None:
    if read_only:
        # An export must not initialize, deduplicate or migrate the source DB.
        if not config.DB_PATH.is_file():
            return None
        uri = config.DB_PATH.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM candidates WHERE asin = ? ORDER BY id DESC LIMIT 1",
                               (asin.strip().upper(),)).fetchone()
            return _row_to_dict(row) if row else None
    init_db()
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT {_CANDIDATE_COLS}
            FROM candidates WHERE asin = ?
            """,
            (asin.strip().upper(),),
        ).fetchone()
    if not row:
        return None
    return _row_to_dict(row)


def upsert_candidate(
    *,
    asin: str,
    title: str,
    amazon_total: float,
    ebay_price: float,
    max_amazon_buy: float,
    status: str,
    offer: dict[str, Any],
    margin: dict[str, Any],
    hard_reject: list[str],
    protect_workflow: bool = True,
) -> int:
    """Insert or refresh by ASIN. Protects listed/drafted workflow status unless overridden."""
    init_db()
    now = _utc_now()
    asin = asin.strip().upper()
    with connect() as conn:
        existing = conn.execute(
            "SELECT id, status, created_at FROM candidates WHERE asin = ?",
            (asin,),
        ).fetchone()
        if existing:
            locked = existing["status"] in ("listed", "ebay_unpublished")
            if locked or (protect_workflow and existing["status"] in _PROTECTED_STATUSES):
                final_status = existing["status"]
            else:
                final_status = status
            conn.execute(
                """
                UPDATE candidates SET
                    title = ?, amazon_total = ?, ebay_price = ?, max_amazon_buy = ?,
                    status = ?, offer_json = ?, margin_json = ?, hard_reject_json = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    title,
                    amazon_total,
                    ebay_price,
                    max_amazon_buy,
                    final_status,
                    json.dumps(offer),
                    json.dumps(margin),
                    json.dumps(hard_reject),
                    now,
                    existing["id"],
                ),
            )
            return int(existing["id"])

        cur = conn.execute(
            """
            INSERT INTO candidates(
                asin, title, amazon_total, ebay_price, max_amazon_buy, status,
                offer_json, margin_json, hard_reject_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                asin,
                title,
                amazon_total,
                ebay_price,
                max_amazon_buy,
                status,
                json.dumps(offer),
                json.dumps(margin),
                json.dumps(hard_reject),
                now,
                now,
            ),
        )
        return int(cur.lastrowid)


# Back-compat name used by older call sites
insert_candidate = upsert_candidate


def list_candidates(
    limit: int = 200,
    *,
    status: str | None = None,
) -> list[dict[str, Any]]:
    init_db()
    with connect() as conn:
        if status in ("active", "pipeline"):
            placeholders = ",".join("?" for _ in _PIPELINE_STATUSES)
            rows = conn.execute(
                f"""
                SELECT {_CANDIDATE_COLS}
                FROM candidates
                WHERE status IN ({placeholders})
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (*_PIPELINE_STATUSES, limit),
            ).fetchall()
        elif status:
            rows = conn.execute(
                f"""
                SELECT {_CANDIDATE_COLS}
                FROM candidates
                WHERE status = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT {_CANDIDATE_COLS}
                FROM candidates
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    return [_row_to_dict(row) for row in rows]


def prune_rejected(*, older_than_days: int = 7) -> int:
    """Delete rejected candidates not updated recently. Returns deleted count."""
    init_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat()
    with connect() as conn:
        cur = conn.execute(
            """
            DELETE FROM candidates
            WHERE status = 'rejected' AND updated_at < ?
            """,
            (cutoff,),
        )
        return int(cur.rowcount)


def save_listing_draft(asin: str, draft: dict[str, Any]) -> None:
    init_db()
    now = _utc_now()
    asin = asin.strip().upper()
    with connect() as conn:
        conn.execute(
            """
            UPDATE candidates
            SET listing_draft_json = ?, status = CASE
                WHEN status IN ('listed', 'drafted', 'ebay_unpublished') THEN status
                ELSE 'drafted'
            END, updated_at = ?
            WHERE asin = ?
            """,
            (json.dumps(draft, ensure_ascii=False), now, asin),
        )


def patch_candidate_offer(asin: str, offer_patch: dict[str, Any]) -> bool:
    """Merge keys into existing candidate offer_json. Returns False if ASIN missing."""
    init_db()
    asin = asin.strip().upper()
    with connect() as conn:
        row = conn.execute(
            "SELECT offer_json FROM candidates WHERE asin = ?", (asin,)
        ).fetchone()
        if not row:
            return False
        offer = json.loads(row["offer_json"] or "{}")
        offer.update(offer_patch)
        conn.execute(
            "UPDATE candidates SET offer_json = ?, updated_at = ? WHERE asin = ?",
            (json.dumps(offer, ensure_ascii=False), _utc_now(), asin),
        )
    return True


def get_ebay_target() -> str | None:
    init_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", ("ebay_target",)
        ).fetchone()
    if not row:
        return None
    raw = str(row["value"] or "").strip()
    return config.normalize_ebay_env(raw) if raw else None


def set_ebay_target(env: str) -> str:
    """Persist Settings switch and apply it for this process (no restart)."""
    from dropship_desk.ebay import oauth as ebay_oauth

    normalized = config.normalize_ebay_env(env)
    init_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO settings(key, value) VALUES(?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            ("ebay_target", normalized),
        )
    config.set_ebay_env_override(normalized)
    ebay_oauth.clear_application_token_cache()
    return normalized


def apply_stored_ebay_target() -> str:
    stored = get_ebay_target()
    return config.set_ebay_env_override(stored)


def save_ebay_listing(asin: str, listing: dict[str, Any]) -> None:
    init_db()
    now = _utc_now()
    asin = asin.strip().upper()
    status = str(listing.get("status") or "")
    workflow = "listed" if status == "published" else "ebay_unpublished"
    env = str(listing.get("env") or config.ebay_env())
    env = config.normalize_ebay_env(env)
    with connect() as conn:
        row = conn.execute(
            "SELECT ebay_listing_json FROM candidates WHERE asin = ?",
            (asin,),
        ).fetchone()
        blob = _parse_ebay_listings(row["ebay_listing_json"] if row else "")
        blob[env] = listing
        conn.execute(
            """
            UPDATE candidates
            SET ebay_listing_json = ?, status = ?, updated_at = ?
            WHERE asin = ?
            """,
            (json.dumps(blob, ensure_ascii=False), workflow, now, asin),
        )


def get_listing_draft(asin: str) -> dict[str, Any] | None:
    init_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT listing_draft_json FROM candidates WHERE asin = ?",
            (asin.strip().upper(),),
        ).fetchone()
    if not row:
        return None
    raw = row["listing_draft_json"] or ""
    if not raw:
        return None
    return json.loads(raw)


def _parse_ebay_listings(raw: str) -> dict[str, Any | None]:
    empty: dict[str, Any | None] = {"sandbox": None, "production": None}
    if not raw:
        return empty
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return empty
    if not isinstance(data, dict):
        return empty
    if "sandbox" in data or "production" in data:
        sandbox = data.get("sandbox")
        production = data.get("production")
        return {
            "sandbox": sandbox if isinstance(sandbox, dict) else None,
            "production": production if isinstance(production, dict) else None,
        }
    env = config.normalize_ebay_env(str(data.get("env") or "sandbox"))
    empty[env] = data
    return empty


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    draft_raw = row["listing_draft_json"] if "listing_draft_json" in keys else ""
    draft = None
    if draft_raw:
        try:
            draft = json.loads(draft_raw)
        except json.JSONDecodeError:
            draft = None
    ebay_raw = row["ebay_listing_json"] if "ebay_listing_json" in keys else ""
    ebay_listing = _parse_ebay_listings(ebay_raw).get(config.ebay_env())
    return {
        "id": row["id"],
        "asin": row["asin"],
        "title": row["title"],
        "amazon_total": row["amazon_total"],
        "ebay_price": row["ebay_price"],
        "max_amazon_buy": row["max_amazon_buy"],
        "status": row["status"],
        "offer": json.loads(row["offer_json"]),
        "margin": json.loads(row["margin_json"]),
        "hard_reject_reasons": json.loads(row["hard_reject_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "listing_draft": draft,
        "ebay_listing": ebay_listing,
    }
