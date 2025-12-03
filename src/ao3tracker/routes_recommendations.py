"""Recommendations API routes."""

from __future__ import annotations

import asyncio
from typing import Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ao3tracker.recommendation import get_recommendation_service
from ao3tracker.recommendation.discovery import discover_works_from_ao3, analyze_user_preferences
from ao3tracker.db import get_connection, update_interaction
from ao3tracker.scrape_works import scrape_and_store_works

router = APIRouter(prefix="/api/v1", tags=["recommendations"])


class FeedbackRequest(BaseModel):
    """Feedback request model."""
    user_id: int = 1
    work_id: int
    liked: Optional[bool] = None
    subscribed: Optional[bool] = None
    bookmarked: Optional[bool] = None


@router.get("/recommendations")
async def get_recommendations(
    user_id: int = Query(1, description="User ID (default: 1 for single-user)"),
    limit: int = Query(50, ge=1, le=200, description="Maximum number of recommendations"),
    fandom: Optional[str] = None,
    rating: Optional[str] = None,
    is_complete: Optional[bool] = None,
    min_word_count: Optional[int] = None,
    max_word_count: Optional[int] = None,
):
    """Get recommendations for a user."""
    import logging
    logger = logging.getLogger(__name__)
    
    try:
        service = get_recommendation_service()
        print(f"[Recommendations] Getting recommendations for user {user_id}")
        
        filters = {}
        if fandom:
            filters['fandom'] = fandom
        if rating:
            filters['rating'] = rating
        if is_complete is not None:
            filters['is_complete'] = is_complete
        if min_word_count:
            filters['min_word_count'] = min_word_count
        if max_word_count:
            filters['max_word_count'] = max_word_count
        
        recommendations = service.get_recommendations(
            user_id=user_id,
            limit=limit,
            filters=filters if filters else None
        )
        
        print(f"[Recommendations] Generated {len(recommendations)} recommendations")
        
        # Format response
        results = []
        for work in recommendations:
            results.append({
                'id': work['id'],
                'title': work.get('title'),
                'author': work.get('author'),
                'url': work.get('url'),
                'fandoms': work.get('fandoms'),
                'rating': work.get('rating'),
                'word_count': work.get('total_word_count'),
                'is_complete': work.get('is_complete', False),
                'summary': work.get('summary_html'),
                'score': work.get('score', 0.0),
            })
        
        return {'recommendations': results, 'count': len(results)}
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        logger.error(f"Error generating recommendations: {e}\n{error_details}")
        print(f"[Recommendations] ERROR: {e}")
        raise HTTPException(status_code=500, detail=f"Error generating recommendations: {str(e)}")


@router.post("/recommendations/feedback")
async def submit_feedback(request: FeedbackRequest):
    """Submit feedback on a recommendation."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (request.work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    try:
        update_interaction(
            conn=conn,
            user_id=request.user_id,
            work_id=request.work_id,
            subscribed=request.subscribed,
            bookmarked=request.bookmarked,
        )
        
        # If liked, also increment view_count
        if request.liked:
            update_interaction(
                conn=conn,
                user_id=request.user_id,
                work_id=request.work_id,
                increment_view=True,
            )
        
        conn.close()
        return {'status': 'success', 'message': 'Feedback recorded'}
    except Exception as e:
        conn.close()
        raise HTTPException(status_code=500, detail=f"Error recording feedback: {str(e)}")


@router.post("/recommendations/rebuild")
async def rebuild_recommendations_model():
    """Rebuild the recommendation model (admin endpoint)."""
    service = get_recommendation_service()
    try:
        service.rebuild_model()
        return {'status': 'success', 'message': 'Recommendation model rebuilt'}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error rebuilding model: {str(e)}")


@router.post("/recommendations/auto-discover")
async def trigger_auto_discovery(
    user_id: int = Query(1, description="User ID"),
    max_works: int = Query(50, ge=1, le=200, description="Maximum works to discover and scrape"),
    login: bool = Query(False, description="Login to AO3 for locked works"),
    username: Optional[str] = None,
    password: Optional[str] = None,
):
    """Trigger automatic discovery and scraping of new works.
    
    This will:
    1. Analyze user preferences
    2. Generate diversified search queries (weighted by preferences)
    3. Search AO3 for each query
    4. Scrape discovered works and add to database
    5. Rebuild recommendation model
    """
    try:
        from ao3tracker.recommendation.auto_discovery import run_auto_discovery
        
        result = await asyncio.to_thread(
            run_auto_discovery,
            user_id=user_id,
            max_total_works=max_works,
            login=login,
            username=username,
            password=password,
        )
        
        return {
            'status': 'success',
            'message': f"Auto-discovery completed: {result.get('works_scraped', 0)} works added",
            'searches_run': result.get('searches_run', 0),
            'works_discovered': result.get('works_discovered', 0),
            'works_scraped': result.get('works_scraped', 0),
            'works_failed': result.get('works_failed', 0),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error in auto-discovery: {str(e)}")


@router.get("/recommendations/preferences")
async def get_user_preferences(user_id: int = Query(1, description="User ID")):
    """Get analyzed user preferences from interactions."""
    try:
        preferences = analyze_user_preferences(user_id)
        return {
            'preferences': preferences,
            'has_preferences': bool(preferences['top_fandoms']),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error analyzing preferences: {str(e)}")


class DiscoverRequest(BaseModel):
    """Request model for discovery."""
    user_id: int = 1
    max_works: int = 50
    login: bool = False
    username: Optional[str] = None
    password: Optional[str] = None
    auto_scrape: bool = True  # Whether to automatically scrape discovered works


@router.post("/recommendations/discover")
async def discover_works(request: DiscoverRequest):
    """Discover new works from AO3 based on user preferences.
    
    This will:
    1. Analyze user's interaction history
    2. Search AO3 for similar works
    3. Optionally scrape and add discovered works to database
    """
    try:
        # Discover works from AO3
        result = discover_works_from_ao3(
            user_id=request.user_id,
            max_works=request.max_works,
            login=request.login,
            username=request.username,
            password=request.password,
        )
        
        if 'error' in result:
            return {
                'status': 'error',
                'message': result['error'],
                'discovered_urls': [],
                'count': 0,
            }
        
        discovered_urls = result.get('discovered_urls', [])
        
        # Optionally scrape discovered works
        scraped_count = 0
        failed_urls = []
        if request.auto_scrape and discovered_urls:
            print(f"[Discovery] Starting to scrape {len(discovered_urls)} discovered works...")
            try:
                # Scrape works one at a time to handle individual failures gracefully
                for url in discovered_urls:
                    scrape_result = scrape_and_store_works(
                        [url],  # Scrape one at a time
                        force_rescrape=False,
                        login=request.login,
                        username=request.username,
                        password=request.password,
                    )
                    
                    # Check if work was successfully inserted
                    if scrape_result.get('inserted', 0) > 0:
                        scraped_count += 1
                        # Extract work ID for logging
                        import re
                        match = re.search(r'/works/(\d+)', url)
                        work_id = match.group(1) if match else 'unknown'
                        print(f"[Discovery] ✓ Added work {work_id}")
                    elif scrape_result.get('errors'):
                        # Extract work ID for logging
                        import re
                        match = re.search(r'/works/(\d+)', url)
                        work_id = match.group(1) if match else 'unknown'
                        error_info = scrape_result['errors'][0] if scrape_result['errors'] else {}
                        error_msg = error_info.get('error', 'Unknown error')
                        print(f"[Discovery] ✗ Failed to scrape work {work_id}: {error_msg[:100]}")
                    # Check if there were errors (works that couldn't be scraped)
                    elif scrape_result.get('errors'):
                        # These are expected for locked/age-restricted works
                        error_info = scrape_result['errors'][0] if scrape_result['errors'] else {}
                        failed_urls.append({
                            'url': url,
                            'error': error_info.get('error', 'Unknown error')
                        })
                
                # Rebuild recommendation model if new works were added
                if scraped_count > 0:
                    print(f"[Discovery] Rebuilding recommendation model...")
                    service = get_recommendation_service()
                    service.rebuild_model()
                    print(f"[Discovery] Recommendation model rebuilt")
            except Exception as e:
                # Log error but don't fail the whole request
                import logging
                logging.getLogger(__name__).error(f"Error scraping discovered works: {e}")
        
        # Extract just URLs from failed_urls for the response
        failed_url_list = [f['url'] if isinstance(f, dict) else f for f in failed_urls[:5]]
        
        # Log discovery results for debugging
        import logging
        logger = logging.getLogger(__name__)
        logger.info(f"Discovery completed: {len(discovered_urls)} URLs found, "
                   f"{scraped_count} scraped, {len(failed_urls)} failed")
        
        print(f"[Discovery] ========================================")
        print(f"[Discovery] Discovery Summary:")
        print(f"[Discovery]   Total discovered: {len(result.get('discovered_urls', []))}")
        print(f"[Discovery]   New works: {len(discovered_urls)}")
        print(f"[Discovery]   Successfully scraped: {scraped_count}")
        print(f"[Discovery]   Failed to scrape: {len(failed_urls)}")
        if result.get('search_url'):
            print(f"[Discovery]   Search URL: {result.get('search_url')}")
        print(f"[Discovery] ========================================")
        
        if not discovered_urls and result.get('discovered_urls'):
            logger.warning(f"All {len(result.get('discovered_urls', []))} discovered works were already in database")
        
        return {
            'status': 'success',
            'discovered_urls': discovered_urls,
            'count': len(discovered_urls),
            'scraped_count': scraped_count,
            'failed_count': len(failed_urls),
            'failed_urls': failed_url_list,  # Return first 5 failed URLs for debugging
            'preferences_used': result.get('preferences_used', {}),
            'search_url': result.get('search_url'),
            'total_found': len(result.get('discovered_urls', [])),  # Total before filtering
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error discovering works: {str(e)}")

