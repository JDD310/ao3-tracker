from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any, List

DB_PATH = Path("ao3_tracker.db")
BACKUPS_DIR = Path("backups")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS works (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ao3_id TEXT UNIQUE,
            title TEXT,
            author TEXT,
            url TEXT,
            last_seen_chapter TEXT,
            last_update_at TEXT,
            total_word_count INTEGER
        )
    """)
    
    # Add total_word_count column if it doesn't exist (for existing databases)
    cur.execute("""
        SELECT COUNT(*) FROM pragma_table_info('works') WHERE name='total_word_count'
    """)
    if cur.fetchone()[0] == 0:
        cur.execute("ALTER TABLE works ADD COLUMN total_word_count INTEGER")
    
    # Add new metadata columns for scraping integration
    new_columns = [
        ('fandoms', 'TEXT'),
        ('rating', 'TEXT'),
        ('archive_warnings', 'TEXT'),
        ('categories', 'TEXT'),
        ('relationships', 'TEXT'),
        ('characters', 'TEXT'),
        ('additional_tags', 'TEXT'),
        ('language', 'TEXT'),
        ('chapters_current', 'INTEGER'),
        ('chapters_max', 'INTEGER'),
        ('status', 'TEXT'),
        ('published_at', 'TEXT'),
        ('updated_at', 'TEXT'),
        ('summary_html', 'TEXT'),
        ('metadata_source', 'TEXT'),
    ]
    
    for column_name, column_type in new_columns:
        cur.execute("""
            SELECT COUNT(*) FROM pragma_table_info('works') WHERE name=?
        """, (column_name,))
        if cur.fetchone()[0] == 0:
            cur.execute(f"ALTER TABLE works ADD COLUMN {column_name} {column_type}")
    
    # Set default metadata_source for existing rows
    cur.execute("""
        UPDATE works SET metadata_source = 'email' WHERE metadata_source IS NULL
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_id INTEGER,
            chapter_label TEXT,
            email_subject TEXT,
            email_date TEXT,
            chapter_word_count INTEGER,
            work_word_count INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (work_id) REFERENCES works (id)
        )
    """)
    
    # Add word count columns if they don't exist (for existing databases)
    cur.execute("""
        SELECT COUNT(*) FROM pragma_table_info('updates') WHERE name='chapter_word_count'
    """)
    if cur.fetchone()[0] == 0:
        cur.execute("ALTER TABLE updates ADD COLUMN chapter_word_count INTEGER")
    
    cur.execute("""
        SELECT COUNT(*) FROM pragma_table_info('updates') WHERE name='work_word_count'
    """)
    if cur.fetchone()[0] == 0:
        cur.execute("ALTER TABLE updates ADD COLUMN work_word_count INTEGER")
    
    # Add is_read column if it doesn't exist (for existing databases)
    cur.execute("""
        SELECT COUNT(*) FROM pragma_table_info('updates') WHERE name='is_read'
    """)
    if cur.fetchone()[0] == 0:
        cur.execute("ALTER TABLE updates ADD COLUMN is_read INTEGER DEFAULT 0")

    cur.execute("""
        CREATE TABLE IF NOT EXISTS processed_messages (
            message_id TEXT PRIMARY KEY
        )
    """)

    # Download jobs table for ao3downloader integration
    cur.execute("""
        CREATE TABLE IF NOT EXISTS download_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            parameters TEXT,
            result TEXT,
            error_message TEXT,
            progress_message TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            started_at TEXT,
            completed_at TEXT
        )
    """)

    # Download settings table for ao3downloader configuration
    cur.execute("""
        CREATE TABLE IF NOT EXISTS download_settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            setting_key TEXT UNIQUE NOT NULL,
            setting_value TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # App settings table for web app appearance and functionality
    cur.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            setting_key TEXT UNIQUE NOT NULL,
            setting_value TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Ingestion log table to track when IMAP ingestion runs
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ingestion_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            status TEXT NOT NULL,
            messages_processed INTEGER DEFAULT 0,
            messages_skipped INTEGER DEFAULT 0,
            error_message TEXT
        )
    """)

    # Interactions table for recommendation system
    cur.execute("""
        CREATE TABLE IF NOT EXISTS interactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER DEFAULT 1,
            work_id INTEGER NOT NULL,
            subscribed INTEGER DEFAULT 0,
            bookmarked INTEGER DEFAULT 0,
            left_kudos INTEGER DEFAULT 0,
            view_count INTEGER DEFAULT 0,
            rating INTEGER DEFAULT NULL,
            dropped INTEGER DEFAULT 0,
            last_viewed_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (work_id) REFERENCES works (id),
            UNIQUE(user_id, work_id)
        )
    """)
    
    # Add rating column if it doesn't exist (for existing databases)
    cur.execute("""
        SELECT COUNT(*) FROM pragma_table_info('interactions') WHERE name='rating'
    """)
    if cur.fetchone()[0] == 0:
        cur.execute("ALTER TABLE interactions ADD COLUMN rating INTEGER DEFAULT NULL")
    
    # Add dropped column if it doesn't exist (for existing databases)
    cur.execute("""
        SELECT COUNT(*) FROM pragma_table_info('interactions') WHERE name='dropped'
    """)
    if cur.fetchone()[0] == 0:
        cur.execute("ALTER TABLE interactions ADD COLUMN dropped INTEGER DEFAULT 0")
    
    # Add notes column if it doesn't exist (for existing databases)
    cur.execute("""
        SELECT COUNT(*) FROM pragma_table_info('interactions') WHERE name='notes'
    """)
    if cur.fetchone()[0] == 0:
        cur.execute("ALTER TABLE interactions ADD COLUMN notes TEXT")

    # Discovery search progress table to track which pages have been searched
    cur.execute("""
        CREATE TABLE IF NOT EXISTS discovery_search_progress (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            search_params_hash TEXT UNIQUE NOT NULL,
            last_page_searched INTEGER DEFAULT 0,
            last_searched_at TEXT DEFAULT CURRENT_TIMESTAMP,
            search_params_json TEXT
        )
    """)

    # Work statistics table to track hits and kudos over time
    cur.execute("""
        CREATE TABLE IF NOT EXISTS work_statistics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_id INTEGER NOT NULL,
            hits INTEGER,
            kudos INTEGER,
            recorded_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (work_id) REFERENCES works (id)
        )
    """)
    
    # Create index on work_id and recorded_at for efficient queries
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_work_statistics_work_recorded 
        ON work_statistics(work_id, recorded_at)
    """)

    conn.commit()
    conn.close()
    
    # Initialize default download settings (import here to avoid circular dependency)
    try:
        from ao3tracker.downloader_config import initialize_default_settings
        initialize_default_settings()
    except ImportError:
        # If module not available yet, skip initialization
        pass
    
    # Initialize default app settings (import here to avoid circular dependency)
    try:
        from ao3tracker.app_config import initialize_default_app_settings
        initialize_default_app_settings()
    except ImportError:
        # If module not available yet, skip initialization
        pass


def has_processed_message(conn: sqlite3.Connection, message_id: str) -> bool:
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM processed_messages WHERE message_id = ?", (message_id,))
    return cur.fetchone() is not None


def mark_processed_message(conn: sqlite3.Connection, message_id: str):
    cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO processed_messages (message_id) VALUES (?)", (message_id,))
    conn.commit()


def upsert_work_and_add_update(
    conn: sqlite3.Connection,
    work: Dict[str, Any],
    chapter_label: str,
    email_subject: str,
    email_date: str,
    chapter_word_count: Optional[int] = None,
    work_word_count: Optional[int] = None,
):
    """
    work: {
        "ao3_id": str,
        "title": str,
        "author": str,
        "url": str,
    }
    """
    cur = conn.cursor()

    cur.execute("SELECT id FROM works WHERE ao3_id = ?", (work["ao3_id"],))
    row = cur.fetchone()

    from datetime import datetime
    now_str = datetime.utcnow().isoformat()

    # Use work_word_count as the total if available, otherwise keep existing
    total_word_count = work_word_count

    if row is None:
        cur.execute("""
            INSERT INTO works (
                ao3_id, title, author, url, last_seen_chapter,
                last_update_at, total_word_count
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            work["ao3_id"],
            work["title"],
            work["author"],
            work["url"],
            chapter_label,
            now_str,
            total_word_count,
        ))
        work_id = cur.lastrowid
    else:
        work_id = row["id"]
        # Only update total_word_count if we have a new value
        if total_word_count is not None:
            cur.execute("""
                UPDATE works
                SET title = ?, author = ?, url = ?, last_seen_chapter = ?, last_update_at = ?, total_word_count = ?
                WHERE id = ?
            """, (
                work["title"],
                work["author"],
                work["url"],
                chapter_label,
                now_str,
                total_word_count,
                work_id,
            ))
        else:
            cur.execute("""
                UPDATE works
                SET title = ?, author = ?, url = ?, last_seen_chapter = ?, last_update_at = ?
                WHERE id = ?
            """, (
                work["title"],
                work["author"],
                work["url"],
                chapter_label,
                now_str,
                work_id,
            ))

    cur.execute("""
        INSERT INTO updates (work_id, chapter_label, email_subject, email_date, chapter_word_count, work_word_count)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        work_id,
        chapter_label,
        email_subject,
        email_date,
        chapter_word_count,
        work_word_count,
    ))

    conn.commit()


def clear_processed_messages(conn: sqlite3.Connection):
    """Clear all processed message records."""
    cur = conn.cursor()
    cur.execute("DELETE FROM processed_messages")
    conn.commit()


def reset_database():
    """
    Reset the entire database by dropping all tables and recreating them.
    WARNING: This will delete all data!
    """
    conn = get_connection()
    cur = conn.cursor()
    
    cur.execute("DROP TABLE IF EXISTS updates")
    cur.execute("DROP TABLE IF EXISTS works")
    cur.execute("DROP TABLE IF EXISTS processed_messages")
    
    conn.commit()
    conn.close()
    
    # Recreate tables
    init_db()
    print("Database reset complete. All tables recreated.")


def reset_processed_messages_only():
    """Reset only the processed_messages table, keeping works and updates."""
    conn = get_connection()
    clear_processed_messages(conn)
    conn.close()
    print("Processed messages table cleared. Works and updates remain intact.")


def mark_updates_as_read(conn: sqlite3.Connection, work_id: int):
    """Mark all updates for a work as read."""
    cur = conn.cursor()
    cur.execute("UPDATE updates SET is_read = 1 WHERE work_id = ?", (work_id,))
    conn.commit()


def mark_update_as_read(conn: sqlite3.Connection, update_id: int):
    """Mark a specific update as read."""
    cur = conn.cursor()
    cur.execute("UPDATE updates SET is_read = 1 WHERE id = ?", (update_id,))
    conn.commit()


def upsert_work_with_metadata(
    conn: sqlite3.Connection,
    work_metadata: Dict[str, Any],
) -> int:
    """
    Insert or update a work with full metadata from scraping.
    
    Args:
        conn: Database connection
        work_metadata: Dict with keys matching database columns:
            - ao3_id (required)
            - title, author, url
            - fandoms, rating, archive_warnings, categories, relationships, characters, additional_tags
            - language, chapters_current, chapters_max, status
            - published_at, updated_at, summary_html
            - total_word_count
            - metadata_source ('email', 'scrape', 'mixed')
    
    Returns:
        work_id: The ID of the inserted or updated work
    """
    cur = conn.cursor()
    
    ao3_id = work_metadata.get("ao3_id")
    if not ao3_id:
        raise ValueError("ao3_id is required")
    
    # Check if work exists
    cur.execute("SELECT id, metadata_source FROM works WHERE ao3_id = ?", (ao3_id,))
    existing = cur.fetchone()
    
    from datetime import datetime
    now_str = datetime.utcnow().isoformat()
    
    # Determine metadata_source
    if existing:
        existing_source = existing["metadata_source"] or "email"
        if existing_source == "email":
            metadata_source = "mixed"
        else:
            metadata_source = existing_source
    else:
        metadata_source = work_metadata.get("metadata_source", "scrape")
    
    # Prepare values with COALESCE to preserve existing data when new data is None
    if existing:
        work_id = existing["id"]
        # Update existing work, using COALESCE to preserve existing values
        cur.execute("""
            UPDATE works SET
                title = COALESCE(?, title),
                author = COALESCE(?, author),
                url = COALESCE(?, url),
                total_word_count = COALESCE(?, total_word_count),
                fandoms = COALESCE(?, fandoms),
                rating = COALESCE(?, rating),
                archive_warnings = COALESCE(?, archive_warnings),
                categories = COALESCE(?, categories),
                relationships = COALESCE(?, relationships),
                characters = COALESCE(?, characters),
                additional_tags = COALESCE(?, additional_tags),
                language = COALESCE(?, language),
                chapters_current = COALESCE(?, chapters_current),
                chapters_max = COALESCE(?, chapters_max),
                status = COALESCE(?, status),
                published_at = COALESCE(?, published_at),
                updated_at = COALESCE(?, updated_at),
                summary_html = COALESCE(?, summary_html),
                metadata_source = ?,
                last_update_at = ?
            WHERE id = ?
        """, (
            work_metadata.get("title"),
            work_metadata.get("author"),
            work_metadata.get("url"),
            work_metadata.get("total_word_count"),
            work_metadata.get("fandoms"),
            work_metadata.get("rating"),
            work_metadata.get("archive_warnings"),
            work_metadata.get("categories"),
            work_metadata.get("relationships"),
            work_metadata.get("characters"),
            work_metadata.get("additional_tags"),
            work_metadata.get("language"),
            work_metadata.get("chapters_current"),
            work_metadata.get("chapters_max"),
            work_metadata.get("status"),
            work_metadata.get("published_at"),
            work_metadata.get("updated_at"),
            work_metadata.get("summary_html"),
            metadata_source,
            now_str,
            work_id,
        ))
    else:
        # Insert new work
        cur.execute("""
            INSERT INTO works (
                ao3_id, title, author, url, total_word_count,
                fandoms, rating, archive_warnings, categories, relationships,
                characters, additional_tags, language, chapters_current, chapters_max,
                status, published_at, updated_at, summary_html, metadata_source,
                last_update_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ao3_id,
            work_metadata.get("title"),
            work_metadata.get("author"),
            work_metadata.get("url"),
            work_metadata.get("total_word_count"),
            work_metadata.get("fandoms"),
            work_metadata.get("rating"),
            work_metadata.get("archive_warnings"),
            work_metadata.get("categories"),
            work_metadata.get("relationships"),
            work_metadata.get("characters"),
            work_metadata.get("additional_tags"),
            work_metadata.get("language"),
            work_metadata.get("chapters_current"),
            work_metadata.get("chapters_max"),
            work_metadata.get("status"),
            work_metadata.get("published_at"),
            work_metadata.get("updated_at"),
            work_metadata.get("summary_html"),
            metadata_source,
            now_str,
        ))
        work_id = cur.lastrowid
    
    conn.commit()
    
    # Store statistics if hits or kudos are provided
    hits = work_metadata.get("hits")
    kudos = work_metadata.get("kudos")
    if hits is not None or kudos is not None:
        insert_work_statistics(conn, work_id, hits, kudos)
    
    return work_id


def insert_work_statistics(
    conn: sqlite3.Connection,
    work_id: int,
    hits: Optional[int],
    kudos: Optional[int],
) -> None:
    """
    Insert a record of work statistics (hits/kudos) at the current time.
    
    Args:
        conn: Database connection
        work_id: Work ID
        hits: Number of hits (can be None)
        kudos: Number of kudos (can be None)
    """
    cur = conn.cursor()
    from datetime import datetime
    now_str = datetime.utcnow().isoformat()
    
    cur.execute("""
        INSERT INTO work_statistics (work_id, hits, kudos, recorded_at)
        VALUES (?, ?, ?, ?)
    """, (work_id, hits, kudos, now_str))
    
    conn.commit()


def log_ingestion_start(conn: sqlite3.Connection) -> int:
    """Log the start of an IMAP ingestion run. Returns the log entry ID."""
    from datetime import datetime
    cur = conn.cursor()
    started_at = datetime.utcnow().isoformat()
    cur.execute("""
        INSERT INTO ingestion_log (started_at, status)
        VALUES (?, 'running')
    """, (started_at,))
    log_id = cur.lastrowid
    conn.commit()
    return log_id


def log_ingestion_complete(
    conn: sqlite3.Connection,
    log_id: int,
    messages_processed: int = 0,
    messages_skipped: int = 0,
    error_message: Optional[str] = None,
):
    """Log the completion of an IMAP ingestion run."""
    from datetime import datetime
    cur = conn.cursor()
    completed_at = datetime.utcnow().isoformat()
    status = "error" if error_message else "completed"
    cur.execute("""
        UPDATE ingestion_log
        SET completed_at = ?, status = ?, messages_processed = ?, messages_skipped = ?, error_message = ?
        WHERE id = ?
    """, (completed_at, status, messages_processed, messages_skipped, error_message, log_id))
    conn.commit()


def get_last_ingestion_time(conn: sqlite3.Connection) -> Optional[str]:
    """Get the timestamp of the last completed ingestion run."""
    cur = conn.cursor()
    row = cur.execute("""
        SELECT completed_at
        FROM ingestion_log
        WHERE status = 'completed'
        ORDER BY completed_at DESC
        LIMIT 1
    """).fetchone()
    return row[0] if row else None


# ============================================================================
# Interaction tracking functions for recommendations
# ============================================================================

def get_or_create_interaction(conn: sqlite3.Connection, user_id: int, work_id: int) -> dict:
    """Get existing interaction or create a new one.
    
    Returns:
        Interaction dict with all fields
    """
    cur = conn.cursor()
    
    # Check if interaction exists
    row = cur.execute("""
        SELECT id, user_id, work_id, subscribed, bookmarked, left_kudos,
               view_count, rating, dropped, notes, last_viewed_at, created_at, updated_at
        FROM interactions
        WHERE user_id = ? AND work_id = ?
    """, (user_id, work_id)).fetchone()
    
    if row:
        return dict(row)
    
    # Create new interaction
    from datetime import datetime
    now_str = datetime.utcnow().isoformat()
    
    cur.execute("""
        INSERT INTO interactions (user_id, work_id, created_at, updated_at)
        VALUES (?, ?, ?, ?)
    """, (user_id, work_id, now_str, now_str))
    
    conn.commit()
    
    # Return the newly created interaction
    row = cur.execute("""
        SELECT id, user_id, work_id, subscribed, bookmarked, left_kudos,
               view_count, rating, dropped, notes, last_viewed_at, created_at, updated_at
        FROM interactions
        WHERE user_id = ? AND work_id = ?
    """, (user_id, work_id)).fetchone()
    
    return dict(row)


def update_interaction(
    conn: sqlite3.Connection,
    user_id: int,
    work_id: int,
    subscribed: Optional[bool] = None,
    bookmarked: Optional[bool] = None,
    left_kudos: Optional[bool] = None,
    increment_view: bool = False,
    rating: Optional[int] = None,
    dropped: Optional[bool] = None,
    notes: Optional[str] = None,
) -> None:
    """Update interaction record.
    
    Args:
        conn: Database connection
        user_id: User ID
        work_id: Work ID
        subscribed: Set subscription status (None to leave unchanged)
        bookmarked: Set bookmark status (None to leave unchanged)
        left_kudos: Set kudos status (None to leave unchanged)
        increment_view: If True, increment view_count and update last_viewed_at
    """
    from datetime import datetime
    cur = conn.cursor()
    
    # Ensure interaction exists
    get_or_create_interaction(conn, user_id, work_id)
    
    # Build update query dynamically
    updates = []
    params = []
    
    if subscribed is not None:
        updates.append("subscribed = ?")
        params.append(1 if subscribed else 0)
    
    if bookmarked is not None:
        updates.append("bookmarked = ?")
        params.append(1 if bookmarked else 0)
    
    if left_kudos is not None:
        updates.append("left_kudos = ?")
        params.append(1 if left_kudos else 0)
    
    if increment_view:
        updates.append("view_count = view_count + 1")
        updates.append("last_viewed_at = ?")
        params.append(datetime.utcnow().isoformat())
    
    if rating is not None:
        # Validate rating is between 1 and 5
        if rating < 1 or rating > 5:
            raise ValueError("Rating must be between 1 and 5")
        updates.append("rating = ?")
        params.append(rating)
        # If rating is set, clear dropped status (can't be both)
        if dropped is None:
            updates.append("dropped = 0")
    
    if dropped is not None:
        updates.append("dropped = ?")
        params.append(1 if dropped else 0)
        # If dropped is set to True, clear rating (can't be both)
        if dropped and rating is None:
            updates.append("rating = NULL")
    
    if notes is not None:
        updates.append("notes = ?")
        params.append(notes)
    
    if updates:
        updates.append("updated_at = ?")
        params.append(datetime.utcnow().isoformat())
        params.extend([user_id, work_id])
        
        query = f"""
            UPDATE interactions
            SET {', '.join(updates)}
            WHERE user_id = ? AND work_id = ?
        """
        cur.execute(query, params)
        conn.commit()


def get_user_interactions(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """Get all interactions for a user.
    
    Returns:
        List of interaction dicts
    """
    cur = conn.cursor()
    rows = cur.execute("""
        SELECT id, user_id, work_id, subscribed, bookmarked, left_kudos,
               view_count, rating, dropped, notes, last_viewed_at, created_at, updated_at
        FROM interactions
        WHERE user_id = ?
        ORDER BY updated_at DESC
    """, (user_id,)).fetchall()
    
    return [dict(row) for row in rows]


def compute_preference_score(interaction: dict) -> float:
    """Compute a preference score from interaction data.
    
    Scoring formula:
    - rating: +rating * 1.5 (1-5 stars = 1.5 to 7.5 points)
      Note: Even 1 star means they read it, which is better than nothing
    - subscribed: +2.0
    - bookmarked: +1.5
    - left_kudos: +1.0
    - view_count: +0.1 per view (capped at 5.0)
    - dropped: -5.0 (strong negative signal - didn't finish)
    
    Returns:
        Preference score (can be negative if dropped)
    """
    # If dropped, return strong negative score
    if interaction.get('dropped', 0):
        return -5.0
    
    score = 0.0
    
    # Rating is the strongest signal (1-5 stars)
    # Even 1 star means they read it, which is valuable
    rating = interaction.get('rating')
    if rating is not None:
        score += rating * 1.5  # 1 star = 1.5, 5 stars = 7.5
    
    if interaction.get('subscribed', 0):
        score += 2.0
    
    if interaction.get('bookmarked', 0):
        score += 1.5
    
    if interaction.get('left_kudos', 0):
        score += 1.0
    
    view_count = interaction.get('view_count', 0) or 0
    view_score = min(view_count * 0.1, 5.0)  # Cap at 5.0
    score += view_score
    
    return score


def get_fandoms_with_counts(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """Get all fandoms with their work counts, ordered by count descending.
    
    Since fandoms are stored as comma-separated strings, this function
    parses them and counts occurrences.
    
    Returns:
        List of (fandom, count) tuples, sorted by count descending
    """
    from collections import Counter
    
    cur = conn.cursor()
    
    # Get all fandoms from works
    rows = cur.execute("""
        SELECT fandoms FROM works WHERE fandoms IS NOT NULL AND fandoms != ''
    """).fetchall()
    
    fandoms_counter = Counter()
    
    for row in rows:
        fandoms_str = row[0]
        if fandoms_str:
            # Split by comma and strip whitespace
            fandoms = [f.strip() for f in fandoms_str.split(',') if f.strip()]
            for fandom in fandoms:
                fandoms_counter[fandom] += 1
    
    # Return as list of tuples sorted by count descending
    return fandoms_counter.most_common()


def get_all_tags(conn: sqlite3.Connection) -> list[str]:
    """Get all unique tags from the database.
    
    Combines tags from additional_tags, characters, relationships, and categories columns.
    
    Returns:
        List of unique tag strings, sorted alphabetically
    """
    from collections import Counter
    
    cur = conn.cursor()
    
    # Get all tag columns from works
    rows = cur.execute("""
        SELECT additional_tags, characters, relationships, categories
        FROM works
        WHERE (additional_tags IS NOT NULL AND additional_tags != '')
           OR (characters IS NOT NULL AND characters != '')
           OR (relationships IS NOT NULL AND relationships != '')
           OR (categories IS NOT NULL AND categories != '')
    """).fetchall()
    
    tags_set = set()
    
    for row in rows:
        # Process each tag column
        for tag_str in row:
            if tag_str:
                # Split by comma and strip whitespace
                tags = [t.strip() for t in tag_str.split(',') if t.strip()]
                tags_set.update(tags)
    
    # Return as sorted list
    return sorted(tags_set)


def delete_work(conn: sqlite3.Connection, work_id: int) -> bool:
    """Delete a work and all associated data (updates, interactions).
    
    Args:
        conn: Database connection
        work_id: ID of the work to delete
    
    Returns:
        True if work was deleted, False if work not found
    """
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (work_id,)).fetchone()
    if work_row is None:
        return False
    
    # Delete all updates for this work
    cur.execute("DELETE FROM updates WHERE work_id = ?", (work_id,))
    
    # Delete all interactions for this work
    cur.execute("DELETE FROM interactions WHERE work_id = ?", (work_id,))
    
    # Delete the work itself
    cur.execute("DELETE FROM works WHERE id = ?", (work_id,))
    
    conn.commit()
    return True


# ============================================================================
# Discovery search progress tracking functions
# ============================================================================

def create_search_progress_hash(search_params: Dict[str, Any]) -> str:
    """Generate a consistent hash from search parameters.
    
    Normalizes the search parameters (sorts lists, handles None values)
    and creates a deterministic hash that uniquely identifies the search query.
    
    Args:
        search_params: Dict with search parameters (fandoms, characters, etc.)
    
    Returns:
        Hex digest of the hash (string)
    """
    # Normalize search params for consistent hashing
    normalized = {}
    
    # Sort lists and handle None values
    for key, value in sorted(search_params.items()):
        if value is None:
            normalized[key] = None
        elif isinstance(value, list):
            # Sort list and filter out None/empty values
            normalized[key] = sorted([str(v).strip() for v in value if v])
        else:
            normalized[key] = str(value).strip() if value else None
    
    # Convert to JSON string for hashing
    json_str = json.dumps(normalized, sort_keys=True)
    
    # Create hash
    hash_obj = hashlib.md5(json_str.encode('utf-8'))
    return hash_obj.hexdigest()


def get_search_progress(search_params_hash: str) -> Optional[Dict[str, Any]]:
    """Get the last page searched for a search query.
    
    Args:
        search_params_hash: Hash of the search parameters
    
    Returns:
        Dict with 'last_page_searched' and 'last_searched_at', or None if not found
    """
    conn = get_connection()
    cur = conn.cursor()
    
    row = cur.execute("""
        SELECT last_page_searched, last_searched_at, search_params_json
        FROM discovery_search_progress
        WHERE search_params_hash = ?
    """, (search_params_hash,)).fetchone()
    
    conn.close()
    
    if row:
        return {
            'last_page_searched': row['last_page_searched'],
            'last_searched_at': row['last_searched_at'],
            'search_params_json': row['search_params_json'],
        }
    return None


def update_search_progress(
    search_params_hash: str,
    last_page: int,
    search_params: Dict[str, Any],
) -> None:
    """Update the search progress after searching pages.
    
    Args:
        search_params_hash: Hash of the search parameters
        last_page: Last page number that was searched
        search_params: Original search parameters dict (for reference)
    """
    from datetime import datetime
    
    conn = get_connection()
    cur = conn.cursor()
    
    search_params_json = json.dumps(search_params)
    last_searched_at = datetime.utcnow().isoformat()
    
    # Use INSERT OR REPLACE to handle both new and existing entries
    cur.execute("""
        INSERT OR REPLACE INTO discovery_search_progress
        (search_params_hash, last_page_searched, last_searched_at, search_params_json)
        VALUES (?, ?, ?, ?)
    """, (search_params_hash, last_page, last_searched_at, search_params_json))
    
    conn.commit()
    conn.close()


# ============================================================================
# Database Backup and Restore Functions
# ============================================================================

def backup_database() -> str:
    """Create a timestamped backup of the database.
    
    Returns:
        Path to the created backup file (as string)
    """
    # Ensure backups directory exists
    BACKUPS_DIR.mkdir(exist_ok=True)
    
    # Generate timestamped filename
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_filename = f"ao3_tracker_backup_{timestamp}.db"
    backup_path = BACKUPS_DIR / backup_filename
    
    # Copy the database file
    if not DB_PATH.exists():
        raise FileNotFoundError(f"Database file not found: {DB_PATH}")
    
    shutil.copy2(DB_PATH, backup_path)
    
    return str(backup_path)


def restore_database(backup_filename: str) -> None:
    """Restore the database from a backup file.
    
    Args:
        backup_filename: Name of the backup file (just filename, not full path)
    
    Raises:
        FileNotFoundError: If backup file doesn't exist
        ValueError: If backup file is invalid
    """
    backup_path = BACKUPS_DIR / backup_filename
    
    if not backup_path.exists():
        raise FileNotFoundError(f"Backup file not found: {backup_path}")
    
    # Validate backup file is a valid SQLite database
    try:
        test_conn = sqlite3.connect(str(backup_path))
        test_conn.execute("SELECT 1")
        test_conn.close()
    except sqlite3.Error as e:
        raise ValueError(f"Invalid backup file: {e}")
    
    # Close any existing connections to the database
    # Note: SQLite allows multiple readers but we want to be safe
    # In practice, this should work fine as long as connections are properly closed
    
    # Create a backup of current database before restoring (safety measure)
    try:
        safety_backup = backup_database()
        # Rename safety backup to indicate it's a pre-restore backup
        safety_path = Path(safety_backup)
        pre_restore_path = BACKUPS_DIR / f"pre_restore_{safety_path.name}"
        safety_path.rename(pre_restore_path)
    except Exception:
        # If we can't create a safety backup, still proceed with restore
        # but log a warning
        pass
    
    # Copy backup file to database location
    shutil.copy2(backup_path, DB_PATH)


def list_backups() -> List[Dict[str, Any]]:
    """List all available backup files.
    
    Returns:
        List of dicts with keys: filename, path, created_at, size_bytes
        Sorted by created_at descending (newest first)
    """
    if not BACKUPS_DIR.exists():
        return []
    
    backups = []
    
    for backup_file in BACKUPS_DIR.glob("ao3_tracker_backup_*.db"):
        try:
            # Extract timestamp from filename
            # Format: ao3_tracker_backup_YYYYMMDD_HHMMSS.db
            filename = backup_file.name
            timestamp_str = filename.replace("ao3_tracker_backup_", "").replace(".db", "")
            
            # Parse timestamp
            try:
                created_at = datetime.strptime(timestamp_str, "%Y%m%d_%H%M%S")
            except ValueError:
                # If timestamp parsing fails, use file modification time
                created_at = datetime.fromtimestamp(backup_file.stat().st_mtime)
            
            backups.append({
                "filename": filename,
                "path": str(backup_file),
                "created_at": created_at.isoformat(),
                "size_bytes": backup_file.stat().st_size,
            })
        except Exception:
            # Skip files that can't be processed
            continue
    
    # Sort by created_at descending (newest first)
    backups.sort(key=lambda x: x["created_at"], reverse=True)
    
    return backups
