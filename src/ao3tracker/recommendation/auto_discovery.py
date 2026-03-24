"""Automatic background discovery service for finding and adding new works."""

from __future__ import annotations

import logging
import random
import time
from typing import List, Dict, Optional
from collections import Counter

import requests

from ao3tracker.db import (
    get_connection,
    create_search_progress_hash,
    get_search_progress,
    update_search_progress,
)
from ao3tracker.recommendation.discovery import (
    analyze_user_preferences,
    build_ao3_search_url,
    parse_ao3_search_results,
    discover_works_from_ao3,
)
from ao3tracker.scrape_works import scrape_and_store_works

logger = logging.getLogger(__name__)


def generate_diversified_searches(
    preferences: Dict,
    num_searches: int = 5,
    preference_weight: float = 0.7,
) -> List[Dict[str, any]]:
    """Generate diversified search queries distributed across fandoms.

    Searches are round-robined across top fandoms so that no single fandom
    dominates discovery.  Each fandom gets paired with relevant relationships,
    characters, or tags where available.

    Args:
        preferences: User preferences from analyze_user_preferences()
        num_searches: Number of different searches to generate
        preference_weight: Weight for preference-based searches (0.0-1.0)
            Higher = more preference-focused, lower = more diverse

    Returns:
        List of search parameter dicts
    """
    searches = []
    all_fandoms = [f[0] for f in preferences.get('top_fandoms', [])]
    all_relationships = [r[0] for r in preferences.get('top_relationships', [])]
    all_characters = [c[0] for c in preferences.get('top_characters', [])]
    all_tags = [t[0] for t in preferences.get('top_tags', [])]
    rating = preferences.get('preferred_rating')

    if not all_fandoms:
        # No fandoms at all: fall back to tag-only searches
        for tag in all_tags[:num_searches]:
            searches.append({'tags': [tag], 'weight': 'medium'})
        return searches[:num_searches]

    # Round-robin fandoms for the preference-focused searches
    num_pref = max(1, int(num_searches * preference_weight))

    # Build one search per fandom slot, cycling through fandoms
    for i in range(num_pref):
        fandom = all_fandoms[i % len(all_fandoms)]
        variant = i % 3  # rotate: relationships, characters, tags

        if variant == 0 and all_relationships:
            searches.append({
                'fandoms': [fandom],
                'relationships': [all_relationships[i % len(all_relationships)]],
                'rating': rating,
                'weight': 'high',
            })
        elif variant == 1 and all_characters:
            searches.append({
                'fandoms': [fandom],
                'characters': all_characters[:2],
                'rating': rating,
                'weight': 'high',
            })
        elif all_tags:
            searches.append({
                'fandoms': [fandom],
                'tags': all_tags[:3],
                'rating': rating,
                'weight': 'high',
            })
        else:
            searches.append({
                'fandoms': [fandom],
                'rating': rating,
                'weight': 'high',
            })

    # Diverse searches: fandoms we haven't covered yet, or tag-only
    covered_fandoms = {s['fandoms'][0] for s in searches if s.get('fandoms')}
    uncovered = [f for f in all_fandoms if f not in covered_fandoms]

    while len(searches) < num_searches and uncovered:
        fandom = uncovered.pop(0)
        searches.append({
            'fandoms': [fandom],
            'rating': rating,
            'weight': 'medium',
        })

    # Fill remaining slots with tag-only or random-fandom searches
    tag_idx = 0
    while len(searches) < num_searches:
        if all_tags and tag_idx < len(all_tags):
            searches.append({
                'tags': [all_tags[tag_idx]],
                'weight': 'medium',
            })
            tag_idx += 1
        elif all_fandoms:
            fandom = random.choice(all_fandoms)
            searches.append({
                'fandoms': [fandom],
                'rating': rating,
                'weight': 'medium',
            })
        else:
            break

    return searches[:num_searches]


def build_search_url_from_params(params: Dict) -> str:
    """Build AO3 search URL from search parameters.
    
    Args:
        params: Dict with 'fandoms', 'characters', 'relationships', 'tags', 'rating'
    
    Returns:
        AO3 search URL
    """
    from urllib.parse import urlencode
    
    base_url = "https://archiveofourown.org/works/search"
    search_params = {}
    
    # Use proper AO3 parameter names (only one fandom at a time)
    if params.get('fandoms'):
        # Only use the first fandom to avoid search issues
        fandom = params['fandoms'][0] if params['fandoms'] else None
        if fandom:
            search_params['work_search[fandom_names]'] = fandom
    
    if params.get('characters'):
        search_params['work_search[character_names]'] = ' | '.join(params['characters'])
    
    if params.get('relationships'):
        search_params['work_search[relationship_names]'] = ' | '.join(params['relationships'])
    
    if params.get('tags'):
        search_params['work_search[freeform_names]'] = ' | '.join(params['tags'])
    
    # Add rating filter
    if params.get('rating'):
        rating_map = {
            'General Audiences': '9',
            'Teen And Up Audiences': '10',
            'Mature': '11',
            'Explicit': '12',
            'Not Rated': '13',
        }
        rating = params['rating']
        if rating in rating_map:
            search_params['work_search[rating_ids]'] = rating_map[rating]
    
    # Prefer complete works
    search_params['work_search[complete]'] = 'T'
    
    # Sort by kudos (popular works)
    search_params['work_search[sort_column]'] = 'kudos_count'
    search_params['work_search[sort_direction]'] = 'desc'
    
    # Minimum word count (use >5000, HTML entity encoded as AO3 expects)
    # Prefer higher word count stories
    # AO3 format: work_search[word_count]=%26gt%3B5000 (which is &gt;5000, HTML entity for >)
    search_params['work_search[word_count]'] = '%26gt%3B5000'
    
    # Add commit parameter (AO3 requires this)
    search_params['commit'] = 'Search'
    
    # Build URL with proper encoding
    query_string = urlencode(search_params, doseq=False)
    return f"{base_url}?{query_string}"


def run_auto_discovery(
    user_id: int = 1,
    max_works_per_search: int = 20,
    max_total_works: int = 100,
    login: bool = False,
    username: Optional[str] = None,
    password: Optional[str] = None,
) -> Dict[str, any]:
    """Run automatic discovery and scraping of new works.
    
    This function:
    1. Analyzes user preferences
    2. Generates diversified search queries
    3. Searches AO3 for each query
    4. Scrapes discovered works and adds to database
    5. Rebuilds recommendation model
    
    Args:
        user_id: User ID
        max_works_per_search: Maximum works to discover per search query
        max_total_works: Maximum total works to scrape in this run
        login: Whether to login to AO3
        username: AO3 username (if login=True)
        password: AO3 password (if login=True)
    
    Returns:
        Dict with statistics about the discovery run
    """
    logger.info("Starting automatic discovery run...")
    print(f"[Auto-Discovery] Starting automatic discovery run...")
    
    # Analyze user preferences
    preferences = analyze_user_preferences(user_id)
    
    if not preferences['top_fandoms']:
        logger.info("No preferences found. User needs to interact with works first.")
        print(f"[Auto-Discovery] No preferences found. User needs to interact with works first.")
        return {
            'status': 'skipped',
            'message': 'No preferences found. Interact with works to enable auto-discovery.',
            'searches_run': 0,
            'works_discovered': 0,
            'works_scraped': 0,
        }
    
    # Generate diversified search queries
    searches = generate_diversified_searches(
        preferences,
        num_searches=5,
        preference_weight=0.7,  # 70% preference-based, 30% diverse
    )
    
    logger.info(f"Generated {len(searches)} search queries")
    print(f"[Auto-Discovery] Generated {len(searches)} diversified search queries")
    
    # Discover works from each search
    all_discovered_urls = []
    search_results = []
    
    import requests
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
    })
    
    # Login if requested
    if login and username and password:
        try:
            login_url = "https://archiveofourown.org/users/login"
            login_page = session.get(login_url)
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(login_page.text, 'html.parser')
            
            token_input = soup.find('input', {'name': 'authenticity_token'})
            if token_input:
                token = token_input.get('value', '')
                login_data = {
                    'user[login]': username,
                    'user[password]': password,
                    'authenticity_token': token,
                }
                session.post(login_url, data=login_data)
                logger.info("Logged in to AO3 for auto-discovery")
        except Exception as e:
            logger.warning(f"Failed to login to AO3: {e}")
    
    # Run each search
    for idx, search_params in enumerate(searches, 1):
        try:
            search_url = build_search_url_from_params(search_params)
            logger.info(f"Searching: {search_url}")
            
            # Build search description
            search_desc = []
            if search_params.get('fandoms'):
                search_desc.append(f"fandoms: {', '.join(search_params['fandoms'][:2])}")
            if search_params.get('characters'):
                search_desc.append(f"characters: {', '.join(search_params['characters'][:2])}")
            if search_params.get('relationships'):
                search_desc.append(f"ships: {', '.join(search_params['relationships'][:1])}")
            if search_params.get('tags'):
                search_desc.append(f"tags: {', '.join(search_params['tags'][:2])}")
            desc = ', '.join(search_desc) if search_desc else "general search"
            print(f"[Auto-Discovery] Search {idx}/{len(searches)}: {desc}")
            
            # Generate hash for this search query to track progress
            search_params_hash = create_search_progress_hash(search_params)
            
            # Check for existing progress
            progress = get_search_progress(search_params_hash)
            start_page = 1
            if progress:
                start_page = progress['last_page_searched'] + 1
                print(f"[Auto-Discovery]   Resuming from page {start_page} (last searched: page {progress['last_page_searched']})")
            else:
                print(f"[Auto-Discovery]   Starting new search from page 1")
            
            # Fetch search results from multiple pages (at least 3 pages)
            work_urls = []
            pages_to_check = 3  # Check at least 3 pages per run
            last_page_searched = start_page - 1  # Track the highest page we successfully searched
            
            print(f"[Auto-Discovery]   Checking {pages_to_check} pages starting from page {start_page}...")
            
            for page_offset in range(pages_to_check):
                page_num = start_page + page_offset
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
                        # Timeout set to 45 seconds (balance between reliability and speed)
                        response = session.get(page_url, timeout=45)
                        response.raise_for_status()
                        
                        # Parse work URLs from this page
                        page_urls = parse_ao3_search_results(response.text)
                        
                        if not page_urls:
                            # No more results, stop paginating
                            print(f"[Auto-Discovery]   No more results on page {page_num}, stopping")
                            success = True
                            break
                        
                        work_urls.extend(page_urls)
                        print(f"[Auto-Discovery]   Page {page_num}: Found {len(page_urls)} works (total: {len(work_urls)})")
                        success = True
                        last_page_searched = page_num  # Update last successfully searched page
                        
                        # Stop if we have enough works for this search
                        if len(work_urls) >= max_works_per_search * 2:
                            work_urls = work_urls[:max_works_per_search * 2]
                            break
                        
                        # Small delay between pages to avoid rate limiting (reduced)
                        if page_num < pages_to_check:
                            time.sleep(0.5)  # Reduced from 1 second
                        
                        break  # Success, exit retry loop
                            
                    except (requests.exceptions.ReadTimeout, requests.exceptions.Timeout) as e:
                        if attempt < max_retries - 1:
                            wait_time = retry_delay * (2 ** attempt)  # Exponential backoff: 1s, 2s
                            print(f"[Auto-Discovery]   Timeout on page {page_num}, retrying in {wait_time} seconds...")
                            time.sleep(wait_time)
                        else:
                            logger.warning(f"Error fetching page {page_num} for search {search_params}: {e}")
                            print(f"[Auto-Discovery]   Failed to fetch page {page_num} after {max_retries} attempts: {e}")
                            # Continue with next page if not first page
                            if page_num == 1:
                                raise
                            break
                    except Exception as e:
                        logger.warning(f"Error fetching page {page_num} for search {search_params}: {e}")
                        print(f"[Auto-Discovery]   Error fetching page {page_num}: {e}")
                        # Continue with next page or stop if it's the first page
                        if page_num == 1:
                            raise
                        break
                
                if not success and page_num == 1:
                    # If first page failed completely, raise error
                    raise Exception(f"Failed to fetch first page after {max_retries} attempts")
                
                if not success:
                    # Failed to get this page, but we have some results, continue
                    print(f"[Auto-Discovery]   Skipping page {page_num}, continuing with next page...")
                    continue
            
            # Update search progress after completing this search
            if last_page_searched >= start_page:
                update_search_progress(search_params_hash, last_page_searched, search_params)
                print(f"[Auto-Discovery]   Updated progress: last searched page {last_page_searched}")
            
            # Remove duplicates while preserving order
            seen = set()
            unique_urls = []
            for url in work_urls:
                if url not in seen:
                    seen.add(url)
                    unique_urls.append(url)
            work_urls = unique_urls
            
            logger.info(f"Found {len(work_urls)} works in search (from {pages_to_check} pages)")
            print(f"[Auto-Discovery]   Total unique works found: {len(work_urls)}")
            
            # Filter out works already in database
            conn = get_connection()
            cur = conn.cursor()
            
            import re
            work_ids = []
            for url in work_urls:
                match = re.search(r'/works/(\d+)', url)
                if match:
                    work_ids.append(match.group(1))
            
            if work_ids:
                placeholders = ','.join(['?'] * len(work_ids))
                existing_rows = cur.execute(
                    f"SELECT ao3_id FROM works WHERE ao3_id IN ({placeholders})",
                    work_ids
                ).fetchall()
                existing_ids = {row['ao3_id'] for row in existing_rows}
                
                new_urls = [
                    url for url in work_urls
                    if re.search(r'/works/(\d+)', url) and
                    re.search(r'/works/(\d+)', url).group(1) not in existing_ids
                ]
                work_urls = new_urls[:max_works_per_search]
                if len(existing_ids) > 0:
                    print(f"[Auto-Discovery]   {len(existing_ids)} already in database, {len(work_urls)} new")
            else:
                work_urls = work_urls[:max_works_per_search]
            
            conn.close()
            
            all_discovered_urls.extend(work_urls)
            search_results.append({
                'search_params': search_params,
                'url': search_url,
                'found': len(work_urls),
            })
            
            if work_urls:
                print(f"[Auto-Discovery]   Added {len(work_urls)} new works from this search")
            
            # Stop if we've found enough works
            if len(all_discovered_urls) >= max_total_works:
                all_discovered_urls = all_discovered_urls[:max_total_works]
                break
                
        except Exception as e:
            logger.error(f"Error in search {search_params}: {e}", exc_info=True)
            continue
    
    # Remove duplicates
    all_discovered_urls = list(dict.fromkeys(all_discovered_urls))[:max_total_works]
    
    logger.info(f"Total unique works discovered: {len(all_discovered_urls)}")
    print(f"[Auto-Discovery] Total unique works discovered: {len(all_discovered_urls)}")
    
    # Scrape discovered works
    scraped_count = 0
    failed_count = 0
    
    if all_discovered_urls:
        logger.info(f"Scraping {len(all_discovered_urls)} discovered works...")
        print(f"[Auto-Discovery] Scraping {len(all_discovered_urls)} discovered works...")
        
        # Scrape in batches to avoid overwhelming the system
        batch_size = 10
        for i in range(0, len(all_discovered_urls), batch_size):
            batch = all_discovered_urls[i:i + batch_size]
            batch_num = (i // batch_size) + 1
            total_batches = (len(all_discovered_urls) + batch_size - 1) // batch_size
            print(f"[Auto-Discovery] Scraping batch {batch_num}/{total_batches} ({len(batch)} works)...")
            
            try:
                scrape_result = scrape_and_store_works(
                    batch,
                    force_rescrape=False,
                    login=login,
                    username=username,
                    password=password,
                )
                batch_scraped = scrape_result.get('inserted', 0)
                batch_failed = len(scrape_result.get('errors', []))
                scraped_count += batch_scraped
                failed_count += batch_failed
                if batch_scraped > 0:
                    print(f"[Auto-Discovery]   Batch {batch_num}: {batch_scraped} works added, {batch_failed} failed")
            except Exception as e:
                logger.error(f"Error scraping batch: {e}", exc_info=True)
                failed_count += len(batch)
                print(f"[Auto-Discovery]   Batch {batch_num}: Error - {e}")
    
    # Rebuild recommendation model if new works were added
    if scraped_count > 0:
        try:
            from ao3tracker.recommendation import get_recommendation_service
            service = get_recommendation_service()
            print(f"[Auto-Discovery] Rebuilding recommendation model...")
            service.rebuild_model()
            logger.info("Recommendation model rebuilt after auto-discovery")
            print(f"[Auto-Discovery] Recommendation model rebuilt")
        except Exception as e:
            logger.error(f"Error rebuilding model: {e}", exc_info=True)
            print(f"[Auto-Discovery] Error rebuilding model: {e}")
    
    print(f"[Auto-Discovery] Done. Added {scraped_count} works, {failed_count} failed, {len(search_results)} searches run")
    
    return {
        'status': 'success',
        'searches_run': len(search_results),
        'works_discovered': len(all_discovered_urls),
        'works_scraped': scraped_count,
        'works_failed': failed_count,
        'search_results': search_results,
    }

