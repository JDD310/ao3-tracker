#!/usr/bin/env python3
"""Script to rescrape all works in the database to update metadata.

Usage:
    # Basic usage (no login required for public works)
    python -m ao3tracker.rescrape_all_works
    
    # With login (required for locked/restricted works)
    python -m ao3tracker.rescrape_all_works --login --username YOUR_USERNAME --password YOUR_PASSWORD
    
    # Dry run to see what would be rescraped
    python -m ao3tracker.rescrape_all_works --dry-run
    
    # Password will be prompted if --login is used without --password
    python -m ao3tracker.rescrape_all_works --login --username YOUR_USERNAME
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional

from ao3tracker.db import get_connection, init_db
from ao3tracker.scrape_works import scrape_and_store_works


def get_all_work_urls() -> list[str]:
    """Get all work URLs from the database."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Get all works with their URLs
    # Prefer url column, but fall back to constructing from ao3_id if url is missing
    cur.execute("""
        SELECT 
            ao3_id,
            url,
            title,
            author
        FROM works
        ORDER BY id ASC
    """)
    
    rows = cur.fetchall()
    conn.close()
    
    urls = []
    for row in rows:
        ao3_id = row["ao3_id"]
        url = row["url"]
        title = row["title"] or "Unknown"
        author = row["author"] or "Unknown"
        
        # Use URL if available, otherwise construct from ao3_id
        if url:
            work_url = url
        elif ao3_id:
            work_url = f"https://archiveofourown.org/works/{ao3_id}"
        else:
            print(f"⚠ Skipping work '{title}' by {author}: missing ao3_id and url")
            continue
        
        urls.append(work_url)
    
    return urls


def main():
    """Main entry point for rescraping all works."""
    parser = argparse.ArgumentParser(
        description="Rescrape all works in the database to update metadata (tags, ratings, etc.)"
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="Login to AO3 (required for locked/restricted works)"
    )
    parser.add_argument(
        "--username",
        type=str,
        default=None,
        help="AO3 username (if not provided, will try to get from settings)"
    )
    parser.add_argument(
        "--password",
        type=str,
        default=None,
        help="AO3 password (required if --login is used)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be rescraped without actually doing it"
    )
    
    args = parser.parse_args()
    
    # Initialize database
    init_db()
    
    # Get all work URLs
    print("Fetching all works from database...")
    urls = get_all_work_urls()
    
    if not urls:
        print("No works found in database.")
        return
    
    print(f"Found {len(urls)} work(s) in database.")
    
    if args.dry_run:
        print("\nDry run mode - would rescrape the following works:")
        for i, url in enumerate(urls[:10], 1):  # Show first 10
            print(f"  {i}. {url}")
        if len(urls) > 10:
            print(f"  ... and {len(urls) - 10} more")
        print("\nRun without --dry-run to actually rescrape.")
        return
    
    # Check login requirements
    login = args.login
    username = args.username
    password = args.password
    
    if login and not password:
        print("\n⚠ Error: --login requires --password")
        print("Please provide your AO3 password:")
        import getpass
        password = getpass.getpass("Password: ")
        if not password:
            print("Password is required for login.")
            sys.exit(1)
    
    # Progress callback
    def progress_callback(message: str):
        print(f"  {message}")
    
    # Rescrape all works
    print(f"\nStarting rescrape of {len(urls)} work(s)...")
    print("This may take a while. Progress will be shown below.\n")
    
    try:
        stats = scrape_and_store_works(
            urls,
            force_rescrape=True,  # Force rescrape even if work exists
            login=login,
            username=username,
            password=password,
            progress_callback=progress_callback,
        )
        
        # Print summary
        print("\n" + "="*60)
        print("RESCRAPE SUMMARY")
        print("="*60)
        print(f"Total processed: {stats['processed']}")
        print(f"  - Inserted (new): {stats['inserted']}")
        print(f"  - Updated (existing): {stats['updated']}")
        print(f"  - Errors: {len(stats['errors'])}")
        
        if stats['errors']:
            print("\nErrors encountered:")
            for error in stats['errors'][:10]:  # Show first 10 errors
                print(f"  - {error['url']}: {error['error']}")
            if len(stats['errors']) > 10:
                print(f"  ... and {len(stats['errors']) - 10} more errors")
        
        print("\n✓ Rescrape completed!")
        
    except KeyboardInterrupt:
        print("\n\n⚠ Rescrape interrupted by user.")
        sys.exit(1)
    except Exception as e:
        print(f"\n✗ Error during rescrape: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()

