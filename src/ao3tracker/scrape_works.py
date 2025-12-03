"""Scraping pipeline for fetching and storing work metadata from AO3 URLs."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Callable
from typing import Dict, Any, Optional, List
from bs4 import BeautifulSoup
import requests

from ao3tracker.ao3_downloader_adapter import (
    fetch_work_metadata_via_ao3_downloader,
    normalize_work_url,
    extract_work_id,
)
from ao3tracker.db import get_connection, upsert_work_with_metadata, update_interaction

logger = logging.getLogger(__name__)


def scrape_and_store_works(
    urls: Iterable[str],
    force_rescrape: bool = False,
    login: bool = False,
    username: Optional[str] = None,
    password: Optional[str] = None,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    Scrape metadata from AO3 URLs and store in database.
    
    Args:
        urls: Iterable of AO3 work URLs
        force_rescrape: If True, rescrape even if work exists in DB
        login: If True, login to AO3 (required for locked works)
        progress_callback: Optional callback function for progress updates (takes message string)
    
    Returns:
        Dict with:
            - processed: int (number of URLs processed)
            - inserted: int (number of new works inserted)
            - updated: int (number of existing works updated)
            - errors: list[dict] (list of error dicts with 'url' and 'error' keys)
    """
    conn = get_connection()
    cur = conn.cursor()
    
    # Convert urls to list to get count
    url_list = [url.strip() for url in urls if url and url.strip()]
    total_urls = len(url_list)
    
    if progress_callback:
        progress_callback(f"Starting scrape of {total_urls} URL(s)...")
    
    # Create a single Repository instance for all works (much faster!)
    repo = None
    if login:
        from ao3downloader.fileio import FileOps
        from ao3downloader.repo import Repository
        from ao3tracker.downloader_config import get_setting
        
        fileops = FileOps()
        fileops.initialize()
        repo = Repository(fileops)
        repo.__enter__()  # Manually enter context manager
        
        # Get username from settings if not provided
        if not username:
            username = get_setting("username", "")
        
        if not username or not password:
            if repo:
                try:
                    repo.__exit__(None, None, None)
                except:
                    pass
            raise ValueError("Login requested but username and password are required. Please provide them in the request.")
        
        try:
            if progress_callback:
                progress_callback("Logging in to AO3...")
            repo.login(username, password)
            if progress_callback:
                progress_callback("✓ Logged in successfully")
        except Exception as e:
            if repo:
                try:
                    repo.__exit__(None, None, None)
                except:
                    pass
            raise ValueError(f"Login failed: {str(e)}")
        finally:
            # Clear password from memory
            if password:
                password = None
    
    stats = {
        "processed": 0,
        "inserted": 0,
        "updated": 0,
        "errors": [],
    }
    
    try:
        for idx, url in enumerate(url_list, 1):
            if not url or not url.strip():
                continue
            
            stats["processed"] += 1
            
            try:
                # Normalize URL
                normalized_url = normalize_work_url(url)
                work_id = extract_work_id(normalized_url)
                
                if not work_id:
                    raise ValueError(f"Could not extract work ID from URL: {url}")
                
                if progress_callback:
                    progress_callback(f"[{idx}/{total_urls}] Processing work {work_id}...")
                
                # Check if work exists
                cur.execute("SELECT id FROM works WHERE ao3_id = ?", (work_id,))
                existing = cur.fetchone()
                
                # Skip if exists and not forcing rescrape
                if existing and not force_rescrape:
                    logger.info(f"Skipping work {work_id} (already exists, use force_rescrape=True to update)")
                    if progress_callback:
                        progress_callback(f"[{idx}/{total_urls}] Skipped work {work_id} (already exists)")
                    continue
                
                # Fetch metadata
                logger.info(f"Fetching metadata for work {work_id} from {normalized_url} (login: {login})")
                if progress_callback:
                    progress_callback(f"[{idx}/{total_urls}] Fetching metadata for work {work_id}...")
                
                # Pass the repo instance to reuse the same session (much faster!)
                metadata = fetch_work_metadata_via_ao3_downloader(normalized_url, login=login, username=username, password=password, repo=repo)
                
                # Store in database
                was_existing = existing is not None
                upsert_work_with_metadata(conn, metadata)
                
                if was_existing:
                    stats["updated"] += 1
                    title = metadata.get('title', 'Unknown')
                    logger.info(f"Updated work {work_id}: {title}")
                    if progress_callback:
                        progress_callback(f"[{idx}/{total_urls}] ✓ Updated: {title}")
                else:
                    stats["inserted"] += 1
                    title = metadata.get('title', 'Unknown')
                    logger.info(f"Inserted work {work_id}: {title}")
                    if progress_callback:
                        progress_callback(f"[{idx}/{total_urls}] ✓ Inserted: {title}")
            
            except Exception as e:
                error_msg = str(e)
                # ProceedException is expected for locked/age-restricted works - log as warning
                is_expected_error = "ProceedException" in str(type(e).__name__) or "proceed link" in error_msg.lower()
                
                if is_expected_error:
                    logger.warning(f"Skipping {url}: {error_msg} (work may require login or age verification)")
                else:
                    logger.error(f"Error processing {url}: {error_msg}", exc_info=True)
                
                stats["errors"].append({
                    "url": url,
                    "error": error_msg,
                })
                if progress_callback:
                    progress_callback(f"[{idx}/{total_urls}] ✗ Error: {error_msg}")
    
    finally:
        # Clean up repository if we created one
        if repo:
            try:
                repo.__exit__(None, None, None)
            except:
                pass
    
    if progress_callback:
        progress_callback(f"Completed: {stats['inserted']} inserted, {stats['updated']} updated, {len(stats['errors'])} errors")
    
    conn.close()
    return stats


def scrape_subscriptions_from_ao3(
    username: str,
    password: str,
    progress_callback: Optional[Callable[[str], None]] = None,
    auto_subscribe: bool = True,
) -> Dict[str, Any]:
    """
    Scrape all subscribed works from AO3 subscriptions page and store in database.
    
    Args:
        username: AO3 username
        password: AO3 password
        progress_callback: Optional callback function for progress updates
        auto_subscribe: If True, mark all scraped works as subscribed in interactions table
    
    Returns:
        Dict with:
            - urls_found: List of work URLs found
            - works_scraped: Number of works successfully scraped
            - errors: List of error dicts
    """
    if progress_callback:
        progress_callback("Fetching subscriptions page from AO3...")
    
    # Create session and login
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
    })
    
    try:
        # Login to AO3
        login_url = "https://archiveofourown.org/users/login"
        login_page = session.get(login_url)
        soup = BeautifulSoup(login_page.text, 'html.parser')
        
        # Find authenticity token
        token_input = soup.find('input', {'name': 'authenticity_token'})
        if not token_input:
            raise ValueError("Could not find login form on AO3")
        
        token = token_input.get('value', '')
        
        # Submit login form
        login_data = {
            'user[login]': username,
            'user[password]': password,
            'authenticity_token': token,
        }
        login_response = session.post(login_url, data=login_data, allow_redirects=False)
        
        if login_response.status_code != 302:
            raise ValueError("Login failed - check username and password")
        
        if progress_callback:
            progress_callback("✓ Logged in successfully")
        
        # Fetch subscriptions page with pagination
        base_subscriptions_url = f"https://archiveofourown.org/users/{username}/subscriptions"
        work_urls = []
        seen_ids = set()
        page_num = 1
        max_pages = 1000  # Safety limit
        
        while page_num <= max_pages:
            # Build URL with page parameter
            if page_num == 1:
                subscriptions_url = base_subscriptions_url
            else:
                subscriptions_url = f"{base_subscriptions_url}?page={page_num}"
            
            if progress_callback:
                progress_callback(f"Fetching subscriptions page {page_num}...")
            
            response = session.get(subscriptions_url, timeout=30)
            response.raise_for_status()
            
            # Parse work URLs from current page
            soup = BeautifulSoup(response.text, 'html.parser')
            page_work_urls = []
            
            # Look for work links in the subscriptions list
            # Subscriptions page has works in <ol class="work index group"> or similar
            work_list = soup.find('ol', class_='work')
            if work_list:
                work_items = work_list.find_all('li', class_='work', recursive=False)
                for item in work_items:
                    # Find work link
                    link = item.find('a', href=lambda x: x and '/works/' in x and '/chapters' not in x)
                    if link:
                        href = link.get('href', '')
                        match = re.search(r'/works/(\d+)', href)
                        if match:
                            work_id = match.group(1)
                            if work_id not in seen_ids:
                                seen_ids.add(work_id)
                                normalized = f"https://archiveofourown.org/works/{work_id}"
                                page_work_urls.append(normalized)
                                work_urls.append(normalized)
            
            # Fallback: find all /works/ links if method 1 didn't work
            if not page_work_urls:
                for link in soup.find_all('a', href=True):
                    href = link.get('href', '')
                    if '/works/' in href and '/chapters/' not in href and '/bookmarks/' not in href:
                        match = re.search(r'/works/(\d+)', href)
                        if match:
                            work_id = match.group(1)
                            if work_id not in seen_ids:
                                seen_ids.add(work_id)
                                normalized = f"https://archiveofourown.org/works/{work_id}"
                                page_work_urls.append(normalized)
                                work_urls.append(normalized)
            
            if progress_callback:
                progress_callback(f"Page {page_num}: Found {len(page_work_urls)} works (total: {len(work_urls)})")
            
            # Check for next page
            # AO3 pagination is in <ol class="pagination actions">
            pagination = soup.find('ol', class_='pagination')
            has_next = False
            
            if pagination:
                # Look for "Next" link with rel="next"
                next_link = pagination.find('a', rel='next')
                if next_link:
                    has_next = True
                else:
                    # Check if there's a next page number link
                    current_page_span = pagination.find('span', class_='current')
                    if current_page_span:
                        # Find all page number links
                        page_links = pagination.find_all('a', href=True)
                        for page_link in page_links:
                            href = page_link.get('href', '')
                            # Check if this is a page number higher than current
                            page_match = re.search(r'[?&]page=(\d+)', href)
                            if page_match:
                                link_page = int(page_match.group(1))
                                if link_page > page_num:
                                    has_next = True
                                    break
            
            # If no works found on this page and we're past page 1, we're done
            if not page_work_urls and page_num > 1:
                break
            
            # If no next page found, we're done
            if not has_next:
                break
            
            page_num += 1
        
        if progress_callback:
            progress_callback(f"✓ Found {len(work_urls)} subscribed works across {page_num} page(s)")
        
        if not work_urls:
            return {
                "urls_found": [],
                "works_scraped": 0,
                "errors": [{"error": "No subscribed works found on subscriptions page"}],
            }
        
        # Scrape all found works
        if progress_callback:
            progress_callback(f"Scraping {len(work_urls)} works...")
        
        scrape_stats = scrape_and_store_works(
            work_urls,
            force_rescrape=False,
            login=True,
            username=username,
            password=password,
            progress_callback=progress_callback,
        )
        
        # Mark all scraped works as subscribed if requested
        if auto_subscribe:
            conn = get_connection()
            cur = conn.cursor()
            user_id = 1  # Default user ID
            
            for url in work_urls:
                work_id_match = extract_work_id(url)
                if work_id_match:
                    # Find work in database
                    work_row = cur.execute("SELECT id FROM works WHERE ao3_id = ?", (work_id_match,)).fetchone()
                    if work_row:
                        work_db_id = work_row["id"]
                        # Mark as subscribed
                        update_interaction(
                            conn=conn,
                            user_id=user_id,
                            work_id=work_db_id,
                            subscribed=True,
                        )
            
            conn.close()
            
            if progress_callback:
                progress_callback(f"✓ Marked {len(work_urls)} works as subscribed")
        
        return {
            "urls_found": work_urls,
            "works_scraped": scrape_stats["inserted"] + scrape_stats["updated"],
            "errors": scrape_stats["errors"],
        }
    
    except Exception as e:
        error_msg = str(e)
        logger.error(f"Error scraping subscriptions: {error_msg}", exc_info=True)
        return {
            "urls_found": [],
            "works_scraped": 0,
            "errors": [{"error": error_msg}],
        }

