#!/usr/bin/env python3
"""Script to rescrape all works in the database to update metadata.

Usage:
    # Basic usage (no login required for public works)
    python -m ao3tracker.rescrape_all_works
    
    # Only rescrape works with missing metadata (recommended)
    python -m ao3tracker.rescrape_all_works --only-missing
    
    # With login (required for locked/restricted works)
    python -m ao3tracker.rescrape_all_works --login --username YOUR_USERNAME --password YOUR_PASSWORD
    
    # Only missing metadata with login
    python -m ao3tracker.rescrape_all_works --only-missing --login --username YOUR_USERNAME --password YOUR_PASSWORD
    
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


def has_missing_metadata(work_row: dict) -> bool:
    """
    Check if a work has missing metadata that should be rescraped.
    
    A work is considered to have missing metadata if:
    - It's missing critical fields like fandoms, rating, or word count
    - It has very few metadata fields filled (likely from email ingestion)
    - It's missing multiple important fields
    
    Args:
        work_row: Dictionary with work data from database
    
    Returns:
        True if work should be rescraped, False otherwise
    """
    # Critical fields that should be present
    critical_fields = {
        'fandoms': work_row.get('fandoms'),
        'rating': work_row.get('rating'),
        'total_word_count': work_row.get('total_word_count'),
    }
    
    # Count how many critical fields are missing
    missing_critical = sum(1 for v in critical_fields.values() if not v or (isinstance(v, str) and not v.strip()))
    
    # If missing 2+ critical fields, definitely rescrape
    if missing_critical >= 2:
        return True
    
    # If missing word count, rescrape (important metric)
    if not critical_fields['total_word_count']:
        return True
    
    # Check other important metadata fields
    other_fields = {
        'archive_warnings': work_row.get('archive_warnings'),
        'relationships': work_row.get('relationships'),
        'characters': work_row.get('characters'),
        'additional_tags': work_row.get('additional_tags'),
        'chapters_current': work_row.get('chapters_current'),
        'chapters_max': work_row.get('chapters_max'),
        'status': work_row.get('status'),
        'updated_at': work_row.get('updated_at'),
    }
    
    # Count how many other fields are filled
    filled_other = sum(1 for v in other_fields.values() if v and (not isinstance(v, str) or v.strip()))
    
    # If missing fandoms AND has very few other metadata fields, rescrape
    if not critical_fields['fandoms'] and filled_other < 3:
        return True
    
    # If metadata_source is 'email', it likely needs scraping
    metadata_source = work_row.get('metadata_source', '')
    if metadata_source == 'email' and missing_critical >= 1:
        return True
    
    # If missing rating and has very few tags, rescrape
    if not critical_fields['rating'] and filled_other < 4:
        return True
    
    return False


def get_all_work_urls(only_missing_metadata: bool = False) -> list[str]:
    """
    Get all work URLs from the database.
    
    Args:
        only_missing_metadata: If True, only return works with missing metadata
    
    Returns:
        List of work URLs
    """
    conn = get_connection()
    cur = conn.cursor()
    
    # Get all works with their URLs and metadata
    # Prefer url column, but fall back to constructing from ao3_id if url is missing
    cur.execute("""
        SELECT 
            ao3_id,
            url,
            title,
            author,
            fandoms,
            rating,
            archive_warnings,
            categories,
            relationships,
            characters,
            additional_tags,
            language,
            chapters_current,
            chapters_max,
            status,
            published_at,
            updated_at,
            summary_html,
            total_word_count,
            metadata_source
        FROM works
        ORDER BY id ASC
    """)
    
    rows = cur.fetchall()
    conn.close()
    
    urls = []
    skipped_count = 0
    
    for row in rows:
        ao3_id = row["ao3_id"]
        url = row["url"]
        title = row["title"] or "Unknown"
        author = row["author"] or "Unknown"
        
        # If filtering by missing metadata, check if this work needs rescraping
        if only_missing_metadata:
            work_dict = dict(row)
            if not has_missing_metadata(work_dict):
                skipped_count += 1
                continue
        
        # Use URL if available, otherwise construct from ao3_id
        if url:
            work_url = url
        elif ao3_id:
            work_url = f"https://archiveofourown.org/works/{ao3_id}"
        else:
            print(f"⚠ Skipping work '{title}' by {author}: missing ao3_id and url")
            continue
        
        urls.append(work_url)
    
    if only_missing_metadata and skipped_count > 0:
        print(f"  Skipped {skipped_count} work(s) with complete metadata")
    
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
    parser.add_argument(
        "--only-missing",
        action="store_true",
        help="Only rescrape works with missing metadata (tags, word count, etc.)"
    )
    
    args = parser.parse_args()
    
    # Initialize database
    init_db()
    
    # Get all work URLs
    print("Fetching all works from database...")
    urls = get_all_work_urls(only_missing_metadata=args.only_missing)
    
    if not urls:
        print("No works found in database.")
        return
    
    print(f"Found {len(urls)} work(s) in database.")
    
    if args.dry_run:
        mode = "with missing metadata" if args.only_missing else "all"
        print(f"\nDry run mode - would rescrape {mode} works:")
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
    mode_desc = "works with missing metadata" if args.only_missing else "all works"
    print(f"\nStarting rescrape of {len(urls)} {mode_desc}...")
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

