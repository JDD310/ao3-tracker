"""Recommendations API routes."""

from __future__ import annotations

import asyncio
from typing import Optional
from fastapi import APIRouter, HTTPException, Query, BackgroundTasks
from pydantic import BaseModel

from ao3tracker.recommendation import get_recommendation_service
from ao3tracker.recommendation.discovery import discover_works_from_ao3, analyze_user_preferences
from ao3tracker.db import get_connection, update_interaction
from ao3tracker.scrape_works import scrape_and_store_works
from ao3tracker.discovery_service import (
    create_discovery_job,
    execute_discovery_job,
    get_job,
    list_discovery_jobs,
)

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
    background_tasks: BackgroundTasks,
    user_id: int = Query(1, description="User ID"),
    max_works: int = Query(50, ge=1, le=200, description="Maximum works to discover and scrape"),
    login: bool = Query(False, description="Login to AO3 for locked works"),
    username: Optional[str] = None,
    password: Optional[str] = None,
):
    """Trigger automatic discovery and scraping of new works (runs in background).
    
    This will:
    1. Analyze user preferences
    2. Generate diversified search queries (weighted by preferences)
    3. Search AO3 for each query
    4. Scrape discovered works and add to database
    5. Rebuild recommendation model
    
    Returns immediately with a job ID. Use /api/v1/recommendations/jobs/{job_id} to check status.
    """
    try:
        # Create job
        job_id = create_discovery_job(
            "auto_discover_works",
            {
                "user_id": user_id,
                "max_works": max_works,
                "login": login,
                "username": username,
                "password": password,
            }
        )
        
        # Start job in background
        background_tasks.add_task(execute_discovery_job, job_id, background_tasks)
        
        return {
            'status': 'pending',
            'job_id': job_id,
            'message': 'Auto-discovery job started. Use /api/v1/recommendations/jobs/{job_id} to check status.',
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error starting auto-discovery: {str(e)}")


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
async def discover_works(request: DiscoverRequest, background_tasks: BackgroundTasks):
    """Discover new works from AO3 based on user preferences (runs in background).
    
    This will:
    1. Analyze user's interaction history
    2. Search AO3 for similar works
    3. Optionally scrape and add discovered works to database
    
    Returns immediately with a job ID. Use /api/v1/recommendations/jobs/{job_id} to check status.
    """
    try:
        # Create job
        job_id = create_discovery_job(
            "discover_works",
            {
                "user_id": request.user_id,
                "max_works": request.max_works,
                "login": request.login,
                "username": request.username,
                "password": request.password,
                "auto_scrape": request.auto_scrape,
            }
        )
        
        # Start job in background
        background_tasks.add_task(execute_discovery_job, job_id, background_tasks)
        
        return {
            'status': 'pending',
            'job_id': job_id,
            'message': 'Discovery job started. Use /api/v1/recommendations/jobs/{job_id} to check status.',
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error starting discovery: {str(e)}")


@router.get("/recommendations/jobs/{job_id}")
async def get_discovery_job_status(job_id: int):
    """Get the status of a discovery job."""
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    
    # Only return discovery jobs
    if job["job_type"] not in ("discover_works", "auto_discover_works"):
        raise HTTPException(status_code=404, detail="Job not found")
    
    return {
        "job_id": job["id"],
        "job_type": job["job_type"],
        "status": job["status"],
        "progress": job.get("progress_message"),
        "result": job.get("result"),
        "error": job.get("error_message"),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "completed_at": job.get("completed_at"),
    }


@router.get("/recommendations/jobs")
async def list_discovery_jobs_endpoint(
    limit: int = Query(50, ge=1, le=100, description="Maximum number of jobs to return"),
    status: Optional[str] = Query(None, description="Filter by status (pending, running, completed, failed, cancelled)"),
):
    """List discovery jobs."""
    jobs = list_discovery_jobs(limit=limit, status=status)
    return {
        "jobs": [
            {
                "job_id": job["id"],
                "job_type": job["job_type"],
                "status": job["status"],
                "progress": job.get("progress_message"),
                "result": job.get("result"),
                "error": job.get("error_message"),
                "created_at": job.get("created_at"),
                "started_at": job.get("started_at"),
                "completed_at": job.get("completed_at"),
            }
            for job in jobs
        ],
        "count": len(jobs),
    }

