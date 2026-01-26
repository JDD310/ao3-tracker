#!/usr/bin/env python3
"""Export all fanfic links from the database to a text file."""

import sqlite3
from pathlib import Path

DB_PATH = Path("ao3_tracker.db")
OUTPUT_FILE = Path("fanfic_links.txt")

def export_links():
    """Export all fanfic URLs from the database to a text file."""
    if not DB_PATH.exists():
        print(f"Error: Database file not found at {DB_PATH}")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    
    # Get all URLs from works table, filtering out NULL values
    cur.execute("SELECT DISTINCT url FROM works WHERE url IS NOT NULL AND url != '' ORDER BY url")
    rows = cur.fetchall()
    
    # Write to file
    with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
        for row in rows:
            f.write(f"{row[0]}\n")
    
    conn.close()
    
    print(f"Exported {len(rows)} fanfic links to {OUTPUT_FILE}")

if __name__ == "__main__":
    export_links()

