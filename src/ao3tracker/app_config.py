"""Configuration management for web app settings (appearance and functionality)."""

from __future__ import annotations

import json
from typing import Any, Dict

from ao3tracker.db import get_connection


# Default app settings
DEFAULT_APP_SETTINGS = {
    # Appearance settings
    "theme": "light",  # light, dark, auto
    "primary_color": "#007bff",
    "page_size": 50,
    "font_size": "medium",  # small, medium, large
    "compact_mode": False,
    
    # Functionality settings
    "default_filter": "all",  # all, updated
    "default_sort": "title",  # title, word_count, next_release
    "auto_mark_read": False,
    "show_word_count_graphs": True,
    "show_statistics": True,
    "enable_notifications": False,
}


def get_app_setting(key: str, default: Any = None) -> Any:
    """Get an app setting value from database, or return default."""
    conn = get_connection()
    cur = conn.cursor()
    
    cur.execute("SELECT setting_value FROM app_settings WHERE setting_key = ?", (key,))
    row = cur.fetchone()
    conn.close()
    
    if row is None:
        # Return default from DEFAULT_APP_SETTINGS if available
        return DEFAULT_APP_SETTINGS.get(key, default)
    
    value = row["setting_value"]
    if value is None:
        return default
    
    # Try to parse as JSON (for lists, dicts, etc.)
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        # Return as string or boolean
        if value.lower() in ("true", "false"):
            return value.lower() == "true"
        return value


def set_app_setting(key: str, value: Any) -> None:
    """Set an app setting value in database."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Convert value to JSON string if it's not a string
    if isinstance(value, (list, dict, bool)):
        value_str = json.dumps(value)
    else:
        value_str = str(value) if value is not None else None
    
    cur.execute("""
        INSERT INTO app_settings (setting_key, setting_value, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(setting_key) DO UPDATE SET
            setting_value = excluded.setting_value,
            updated_at = CURRENT_TIMESTAMP
    """, (key, value_str))
    
    conn.commit()
    conn.close()


def get_all_app_settings() -> Dict[str, Any]:
    """Get all app settings as a dictionary."""
    conn = get_connection()
    cur = conn.cursor()
    
    cur.execute("SELECT setting_key, setting_value FROM app_settings")
    rows = cur.fetchall()
    conn.close()
    
    settings = DEFAULT_APP_SETTINGS.copy()
    for row in rows:
        key = row["setting_key"]
        value = row["setting_value"]
        
        if value is not None:
            try:
                settings[key] = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                if value.lower() in ("true", "false"):
                    settings[key] = value.lower() == "true"
                else:
                    settings[key] = value
    
    return settings


def initialize_default_app_settings():
    """Initialize default app settings if they don't exist."""
    conn = get_connection()
    cur = conn.cursor()
    
    for key, value in DEFAULT_APP_SETTINGS.items():
        cur.execute("SELECT 1 FROM app_settings WHERE setting_key = ?", (key,))
        if cur.fetchone() is None:
            # Use set_app_setting which handles connection management
            set_app_setting(key, value)
    
    conn.close()

