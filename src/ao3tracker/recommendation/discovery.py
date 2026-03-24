"""AO3 discovery service for finding new works based on user preferences."""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from typing import Dict, List, Optional, Set
from urllib.parse import urlencode

from bs4 import BeautifulSoup
import requests

from ao3tracker.db import get_connection

logger = logging.getLogger(__name__)


def analyze_user_preferences(user_id: int) -> Dict[str, any]:
    """Analyze user interactions to extract preferences.
    
    Args:
        user_id: User ID
    
    Returns:
        Dict with:
            - top_fandoms: List of (fandom, count) tuples
            - top_characters: List of (character, count) tuples
            - top_relationships: List of (relationship, count) tuples
            - top_tags: List of (tag, count) tuples
            - preferred_rating: Most common rating
            - avg_word_count: Average word count of interacted works
    """
    conn = get_connection()
    cur = conn.cursor()
    
    # Get all works user has interacted with (with preference score > 0)
    rows = cur.execute("""
        SELECT w.fandoms, w.characters, w.relationships, w.additional_tags,
               w.rating, w.total_word_count,
               i.subscribed, i.bookmarked, i.left_kudos, i.view_count, i.rating AS user_rating
        FROM interactions i
        JOIN works w ON i.work_id = w.id
        WHERE i.user_id = ? AND (
            i.subscribed = 1 OR i.bookmarked = 1 OR i.left_kudos = 1 OR i.view_count > 0 OR i.rating IS NOT NULL
        )
    """, (user_id,)).fetchall()
    
    conn.close()
    
    if not rows:
        return {
            'top_fandoms': [],
            'top_characters': [],
            'top_relationships': [],
            'top_tags': [],
            'preferred_rating': None,
            'avg_word_count': None,
        }
    
    fandoms_counter = Counter()
    characters_counter = Counter()
    relationships_counter = Counter()
    tags_counter = Counter()
    ratings_counter = Counter()
    word_counts = []
    
    for row in rows:
        # Convert Row to dict for easier access
        row_dict = dict(row)
        
        # Weight by interaction strength (rating is strongest signal)
        weight = 1.0
        if row_dict.get('user_rating'):
            weight += row_dict['user_rating'] * 1.5  # Rating is strongest signal
        if row_dict['subscribed']:
            weight += 2.0
        if row_dict['bookmarked']:
            weight += 1.5
        if row_dict['left_kudos']:
            weight += 1.0
        weight += min(row_dict['view_count'] * 0.1, 2.0)
        
        # Parse and count fandoms
        if row_dict['fandoms']:
            fandoms = [f.strip() for f in row_dict['fandoms'].split(',')]
            for fandom in fandoms:
                if fandom:
                    fandoms_counter[fandom] += weight
        
        # Parse and count characters
        if row_dict['characters']:
            characters = [c.strip() for c in row_dict['characters'].split(',')]
            for char in characters:
                if char:
                    characters_counter[char] += weight
        
        # Parse and count relationships
        if row_dict['relationships']:
            relationships = [r.strip() for r in row_dict['relationships'].split(',')]
            for rel in relationships:
                if rel:
                    relationships_counter[rel] += weight
        
        # Parse and count tags
        if row_dict['additional_tags']:
            tags = [t.strip() for t in row_dict['additional_tags'].split(',')]
            for tag in tags:
                if tag:
                    tags_counter[tag] += weight
        
        # Count ratings (work rating, not user rating)
        if row_dict['rating']:
            ratings_counter[row_dict['rating']] += weight
        
        # Collect word counts
        if row_dict['total_word_count']:
            word_counts.append(row_dict['total_word_count'])
    
    # Get top items
    top_fandoms = fandoms_counter.most_common(5)
    top_characters = characters_counter.most_common(10)
    top_relationships = relationships_counter.most_common(5)
    top_tags = tags_counter.most_common(10)
    preferred_rating = ratings_counter.most_common(1)[0][0] if ratings_counter else None
    avg_word_count = sum(word_counts) / len(word_counts) if word_counts else None
    
    return {
        'top_fandoms': top_fandoms,
        'top_characters': top_characters,
        'top_relationships': top_relationships,
        'top_tags': top_tags,
        'preferred_rating': preferred_rating,
        'avg_word_count': avg_word_count,
    }


def build_ao3_search_url(preferences: Dict, max_results: int = 50) -> str:
    """Build an AO3 search URL based on preferences.
    
    Args:
        preferences: Dict from analyze_user_preferences()
        max_results: Maximum number of results to return
    
    Returns:
        AO3 search URL
    """
    from urllib.parse import urlencode, quote_plus
    
    base_url = "https://archiveofourown.org/works/search"
    params = {}
    
    # Add fandoms using fandom_names parameter (only one fandom at a time)
    # Rotate through top fandoms across calls to avoid always searching the same one
    if preferences['top_fandoms']:
        import hashlib, time
        # Use hour-based rotation so each call within the same hour is consistent,
        # but different hours explore different fandoms
        hour_hash = int(hashlib.md5(str(int(time.time() / 3600)).encode()).hexdigest(), 16)
        fandom_idx = hour_hash % len(preferences['top_fandoms'])
        selected_fandom = preferences['top_fandoms'][fandom_idx][0]
        params['work_search[fandom_names]'] = selected_fandom
    
    # Add characters
    if preferences['top_characters']:
        characters = [c[0] for c in preferences['top_characters'][:2]]
        params['work_search[character_names]'] = ' | '.join(characters)
    
    # Add relationships
    if preferences['top_relationships']:
        relationships = [r[0] for r in preferences['top_relationships'][:1]]
        params['work_search[relationship_names]'] = ' | '.join(relationships)
    
    # Add tags
    if preferences['top_tags']:
        tags = [t[0] for t in preferences['top_tags'][:3]]
        params['work_search[freeform_names]'] = ' | '.join(tags)
    
    # Add rating filter
    if preferences['preferred_rating']:
        rating_map = {
            'General Audiences': '9',
            'Teen And Up Audiences': '10',
            'Mature': '11',
            'Explicit': '12',
            'Not Rated': '13',
        }
        rating = preferences['preferred_rating']
        if rating in rating_map:
            params['work_search[rating_ids]'] = rating_map[rating]
    
    # Add completion status (prefer complete works)
    params['work_search[complete]'] = 'T'
    
    # Sort by kudos (popular works)
    params['work_search[sort_column]'] = 'kudos_count'
    params['work_search[sort_direction]'] = 'desc'
    
    # Minimum word count (use >5000, HTML entity encoded as AO3 expects)
    # Prefer higher word count stories
    # AO3 format: work_search[word_count]=%26gt%3B5000 (which is &gt;5000, HTML entity for >)
    params['work_search[word_count]'] = '%26gt%3B5000'
    
    # Add commit parameter (AO3 requires this)
    params['commit'] = 'Search'
    
    # Build URL with proper encoding
    query_string = urlencode(params, doseq=False)
    url = f"{base_url}?{query_string}"
    
    return url


def parse_ao3_search_results(html: str) -> List[str]:
    """Parse work URLs from AO3 search results page.
    
    Args:
        html: HTML content of AO3 search results page
    
    Returns:
        List of work URLs
    """
    soup = BeautifulSoup(html, 'html.parser')
    work_urls = []
    seen_ids = set()
    
    # Method 1: Look for work list items (more reliable)
    # AO3 search results are in <ol class="work index group">
    # Each work is in <li class="work blurb group">
    work_list = soup.find('ol', class_='work')
    if work_list:
        work_items = work_list.find_all('li', class_='work', limit=50)
        for item in work_items:
            # Find the work link - usually in <h4 class="heading"> or direct <a>
            link = item.find('a', href=lambda x: x and '/works/' in x and '/chapters' not in x)
            if link:
                href = link.get('href', '')
                match = re.search(r'/works/(\d+)', href)
                if match:
                    work_id = match.group(1)
                    if work_id not in seen_ids:
                        seen_ids.add(work_id)
                        normalized = f"https://archiveofourown.org/works/{work_id}"
                        work_urls.append(normalized)
    
    # Method 2: Fallback - find all /works/ links (if method 1 didn't work)
    if not work_urls:
        for link in soup.find_all('a', href=True):
            href = link.get('href', '')
            # Skip chapter/bookmark links
            if '/works/' in href and '/chapters/' not in href and '/bookmarks/' not in href:
                match = re.search(r'/works/(\d+)', href)
                if match:
                    work_id = match.group(1)
                    if work_id not in seen_ids:
                        seen_ids.add(work_id)
                        normalized = f"https://archiveofourown.org/works/{work_id}"
                        work_urls.append(normalized)
    
    logger.debug(f"Parsed {len(work_urls)} work URLs from search results")
    return work_urls


def discover_works_from_ao3(
    user_id: int,
    max_works: int = 50,
    login: bool = False,
    username: Optional[str] = None,
    password: Optional[str] = None,
) -> Dict[str, any]:
    """Discover new works from AO3 based on user preferences.
    
    Args:
        user_id: User ID
        max_works: Maximum number of works to discover
        login: Whether to login to AO3 (for locked works)
        username: AO3 username (if login=True)
        password: AO3 password (if login=True)
    
    Returns:
        Dict with:
            - discovered_urls: List of work URLs found
            - preferences_used: Dict of preferences used for search
            - search_url: The AO3 search URL used
    """
    # Analyze user preferences
    preferences = analyze_user_preferences(user_id)
    
    if not preferences['top_fandoms']:
        return {
            'discovered_urls': [],
            'preferences_used': preferences,
            'search_url': None,
            'error': 'No preferences found. Interact with some works first!',
        }
    
    # Build search URL
    search_url = build_ao3_search_url(preferences, max_works)
    logger.info(f"Discovering works from AO3: {search_url}")
    logger.info(f"Preferences used: top_fandoms={preferences.get('top_fandoms', [])[:3]}, "
                f"preferred_rating={preferences.get('preferred_rating')}")
    
    # Terminal output
    top_fandoms = [f[0] for f in preferences.get('top_fandoms', [])[:3]]
    print(f"[Discovery] Searching AO3 for works matching: {', '.join(top_fandoms) if top_fandoms else 'general preferences'}")
    print(f"[Discovery] Search URL: {search_url}")
    if preferences.get('preferred_rating'):
        print(f"[Discovery] Preferred rating: {preferences.get('preferred_rating')}")
    
    # Fetch search results
    try:
        session = requests.Session()
        session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        })
        
        # Login if requested
        if login and username and password:
            login_url = "https://archiveofourown.org/users/login"
            login_page = session.get(login_url)
            soup = BeautifulSoup(login_page.text, 'html.parser')
            
            # Find authenticity token
            token_input = soup.find('input', {'name': 'authenticity_token'})
            if token_input:
                token = token_input.get('value', '')
                
                # Submit login form
                login_data = {
                    'user[login]': username,
                    'user[password]': password,
                    'authenticity_token': token,
                }
                session.post(login_url, data=login_data)
        
        # Fetch search results from multiple pages (at least 3 pages)
        work_urls = []
        pages_to_check = max(3, (max_works // 20) + 1)  # At least 3 pages, or enough to get max_works
        
        print(f"[Discovery] Checking {pages_to_check} pages of search results...")
        
        for page_num in range(1, pages_to_check + 1):
            # Add page parameter to URL
            page_url = search_url
            if '?' in page_url:
                page_url += f"&page={page_num}"
            else:
                page_url += f"?page={page_num}"
            
            # Retry logic with exponential backoff
            max_retries = 2  # Reduced from 3
            retry_delay = 1  # Reduced from 2 seconds
            success = False
            
            for attempt in range(max_retries):
                try:
                    if attempt > 0:
                        print(f"[Discovery] Fetching page {page_num}/{pages_to_check} (retry {attempt + 1}/{max_retries})...")
                    else:
                        print(f"[Discovery] Fetching page {page_num}/{pages_to_check}...")
                    # Timeout set to 45 seconds (balance between reliability and speed)
                    response = session.get(page_url, timeout=45)
                    response.raise_for_status()
                    
                    # Parse work URLs from this page
                    page_urls = parse_ao3_search_results(response.text)
                    print(f"[Discovery] Page {page_num}: Found {len(page_urls)} works")
                    
                    if not page_urls:
                        # No more results, stop paginating
                        print(f"[Discovery] No more results on page {page_num}, stopping pagination")
                        success = True
                        break
                    
                    work_urls.extend(page_urls)
                    success = True
                    
                    # Stop if we have enough works
                    if len(work_urls) >= max_works * 2:  # Get extra to account for filtering
                        work_urls = work_urls[:max_works * 2]
                        break
                    
                    # Small delay between pages to avoid rate limiting (reduced)
                    if page_num < pages_to_check:
                        time.sleep(0.5)  # Reduced from 1 second
                    
                    break  # Success, exit retry loop
                        
                except (requests.exceptions.ReadTimeout, requests.exceptions.Timeout) as e:
                    if attempt < max_retries - 1:
                        wait_time = retry_delay * (2 ** attempt)  # Exponential backoff: 1s, 2s
                        print(f"[Discovery] Timeout on page {page_num}, retrying in {wait_time} seconds...")
                        time.sleep(wait_time)
                    else:
                        logger.warning(f"Error fetching page {page_num} after {max_retries} attempts: {e}")
                        print(f"[Discovery] Failed to fetch page {page_num} after {max_retries} attempts: {e}")
                        # Continue with next page if not first page
                        if page_num == 1:
                            raise
                        break
                except Exception as e:
                    logger.warning(f"Error fetching page {page_num}: {e}")
                    print(f"[Discovery] Error fetching page {page_num}: {e}")
                    # Continue with next page or stop if it's the first page
                    if page_num == 1:
                        raise
                    break
            
            if not success and page_num == 1:
                # If first page failed completely, raise error
                raise Exception(f"Failed to fetch first page after {max_retries} attempts")
            
            if not success:
                # Failed to get this page, but we have some results, continue
                print(f"[Discovery] Skipping page {page_num}, continuing with next page...")
                continue
        
        # Remove duplicates while preserving order
        seen = set()
        unique_urls = []
        for url in work_urls:
            if url not in seen:
                seen.add(url)
                unique_urls.append(url)
        work_urls = unique_urls
        logger.info(f"Parsed {len(work_urls)} work URLs from search results")
        print(f"[Discovery] Found {len(work_urls)} works in search results")
        
        if not work_urls:
            logger.warning(f"No works found in search results. URL: {search_url}")
            logger.debug(f"Response length: {len(response.text)} characters")
            print(f"[Discovery] WARNING: No works found in search results")
            print(f"[Discovery] Search URL was: {search_url}")
            # Check if there's an error message in the HTML
            if 'no results' in response.text.lower() or 'no works found' in response.text.lower():
                logger.info("AO3 returned 'no results' message")
                print(f"[Discovery] AO3 returned 'no results' message")
        
        # Filter out works already in database
        conn = get_connection()
        cur = conn.cursor()
        
        # Extract work IDs from URLs
        work_ids = []
        for url in work_urls:
            match = re.search(r'/works/(\d+)', url)
            if match:
                work_ids.append(match.group(1))
        
        if work_ids:
            # Check which ones are already in database
            placeholders = ','.join(['?'] * len(work_ids))
            existing_rows = cur.execute(
                f"SELECT ao3_id FROM works WHERE ao3_id IN ({placeholders})",
                work_ids
            ).fetchall()
            existing_ids = {row['ao3_id'] for row in existing_rows}
            logger.info(f"Found {len(work_ids)} works in search, {len(existing_ids)} already in database")
            print(f"[Discovery] Found {len(work_ids)} works in search")
            print(f"[Discovery] {len(existing_ids)} works already in database")
            
            # Filter out existing works
            new_urls = []
            for url in work_urls:
                match = re.search(r'/works/(\d+)', url)
                if match and match.group(1) not in existing_ids:
                    new_urls.append(url)
            
            work_urls = new_urls[:max_works]
            logger.info(f"After filtering: {len(work_urls)} new works to add")
            if work_urls:
                print(f"[Discovery] ✓ {len(work_urls)} new works to add")
            else:
                print(f"[Discovery] ✗ No new works to add (all found works already in database)")
        else:
            logger.warning("No work IDs extracted from parsed URLs")
        
        conn.close()
        
        result = {
            'discovered_urls': work_urls,
            'preferences_used': preferences,
            'search_url': search_url,
            'count': len(work_urls),
        }
        
        print(f"[Discovery] Discovery complete: {len(work_urls)} new works found")
        if work_urls:
            print(f"[Discovery] Work URLs: {', '.join(work_urls[:5])}{'...' if len(work_urls) > 5 else ''}")
        return result
    
    except Exception as e:
        logger.error(f"Error discovering works from AO3: {e}", exc_info=True)
        return {
            'discovered_urls': [],
            'preferences_used': preferences,
            'search_url': search_url,
            'error': str(e),
        }

