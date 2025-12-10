from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel, Field

from ao3tracker.db import (
    get_connection,
    mark_updates_as_read,
    update_interaction,
    get_user_interactions,
    get_all_tags,
)
from ao3tracker.models import (
    Update,
    UpdateWithWork,
    UpdatesResponse,
    Work,
    WorkDetail,
    WorksResponse,
)
from ao3tracker.scrape_works import scrape_and_store_works

router = APIRouter(prefix="/api/v1", tags=["api"])


@router.get("/updates", response_model=UpdatesResponse)
async def api_list_updates(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    author: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    unread_only: bool = False,
):
    """List updates with pagination and filtering."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Build WHERE clause
    conditions = []
    params = []
    
    if author:
        conditions.append("w.author LIKE ?")
        params.append(f"%{author}%")
    
    if date_from:
        conditions.append("u.email_date >= ?")
        params.append(date_from)
    
    if date_to:
        conditions.append("u.email_date <= ?")
        params.append(date_to)
    
    if unread_only:
        conditions.append("(u.is_read = 0 OR u.is_read IS NULL)")
    
    where_clause = " AND ".join(conditions) if conditions else "1=1"
    
    # Get total count
    count_query = f"""
        SELECT COUNT(*)
        FROM updates u
        JOIN works w ON u.work_id = w.id
        WHERE {where_clause}
    """
    total = cur.execute(count_query, params).fetchone()[0]
    
    # Get paginated results
    offset = (page - 1) * page_size
    query = f"""
        SELECT
            u.id,
            u.work_id,
            u.chapter_label,
            u.email_subject,
            u.email_date,
            u.chapter_word_count,
            u.work_word_count,
            u.created_at,
            u.is_read,
            w.title AS work_title,
            w.author AS work_author,
            w.url AS work_url
        FROM updates u
        JOIN works w ON u.work_id = w.id
        WHERE {where_clause}
        ORDER BY u.email_date DESC
        LIMIT ? OFFSET ?
    """
    params.extend([page_size, offset])
    rows = cur.execute(query, params).fetchall()
    
    updates = []
    for row in rows:
        update_dict = dict(row)
        update_dict["is_read"] = bool(update_dict.get("is_read", 0))
        updates.append(UpdateWithWork(**update_dict))
    
    conn.close()
    
    total_pages = (total + page_size - 1) // page_size
    
    return UpdatesResponse(
        items=updates,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("/works", response_model=WorksResponse)
async def api_list_works(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    author: Optional[str] = None,
    filter: Optional[str] = Query(None, description="Filter: 'updated' for works with updates, 'all' for all works"),
):
    """List works with pagination and filtering."""
    conn = get_connection()
    cur = conn.cursor()
    
    conditions = []
    params = []
    
    if author:
        conditions.append("w.author LIKE ?")
        params.append(f"%{author}%")
    
    # Add filter for updated works
    if filter == "updated":
        conditions.append("EXISTS (SELECT 1 FROM updates u WHERE u.work_id = w.id)")
    
    where_clause = " AND ".join(conditions) if conditions else "1=1"
    
    # Get total count
    count_query = f"SELECT COUNT(*) FROM works w WHERE {where_clause}"
    total = cur.execute(count_query, params).fetchone()[0]
    
    # Get paginated results with most recent chapter label
    offset = (page - 1) * page_size
    query = f"""
        SELECT 
            w.id, 
            w.ao3_id, 
            w.title, 
            w.author, 
            w.url, 
            w.last_update_at, 
            w.total_word_count,
            (SELECT u.chapter_label 
             FROM updates u 
             WHERE u.work_id = w.id 
             ORDER BY u.email_date DESC, u.id DESC 
             LIMIT 1) AS last_seen_chapter
        FROM works w
        WHERE {where_clause}
        ORDER BY w.title ASC
        LIMIT ? OFFSET ?
    """
    params.extend([page_size, offset])
    rows = cur.execute(query, params).fetchall()
    
    works = [Work(**dict(row)) for row in rows]
    conn.close()
    
    total_pages = (total + page_size - 1) // page_size
    
    return WorksResponse(
        items=works,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("/tags")
async def api_get_tags(q: Optional[str] = Query(None, description="Search query to filter tags")):
    """Get all unique tags from the database, optionally filtered by search query.
    
    Returns a list of tag strings that match the query (case-insensitive).
    """
    conn = get_connection()
    all_tags = get_all_tags(conn)
    conn.close()
    
    if q:
        # Filter tags that contain the query string (case-insensitive)
        q_lower = q.lower()
        filtered_tags = [tag for tag in all_tags if q_lower in tag.lower()]
        return {"tags": filtered_tags}
    else:
        return {"tags": all_tags}


@router.get("/works/{work_id}", response_model=WorkDetail)
async def api_work_detail(work_id: int):
    """Get work details with updates."""
    conn = get_connection()
    cur = conn.cursor()
    
    work_row = cur.execute("""
        SELECT 
            w.id, 
            w.ao3_id, 
            w.title, 
            w.author, 
            w.url, 
            w.last_update_at, 
            w.total_word_count,
            (SELECT u.chapter_label 
             FROM updates u 
             WHERE u.work_id = w.id 
             ORDER BY u.email_date DESC, u.id DESC 
             LIMIT 1) AS last_seen_chapter
        FROM works w
        WHERE w.id = ?
    """, (work_id,)).fetchone()
    
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    work = Work(**dict(work_row))
    
    updates_rows = cur.execute("""
        SELECT id, work_id, chapter_label, email_subject, email_date, created_at,
               chapter_word_count, work_word_count, is_read
        FROM updates
        WHERE work_id = ?
        ORDER BY email_date ASC
    """, (work_id,)).fetchall()
    
    updates = []
    for row in updates_rows:
        update_dict = dict(row)
        update_dict["is_read"] = bool(update_dict.get("is_read", 0))
        updates.append(Update(**update_dict))
    
    conn.close()
    
    work_detail = WorkDetail(**work.model_dump(), updates=updates)
    return work_detail


@router.post("/works/{work_id}/mark-read")
async def api_mark_work_read(work_id: int):
    """Mark all updates for a work as read."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    mark_updates_as_read(conn, work_id)
    conn.close()
    
    return {"status": "success", "message": f"All updates for work {work_id} marked as read"}


class ScrapeRequest(BaseModel):
    """Request model for scraping works from URLs."""
    urls: list[str]
    force_rescrape: bool = False
    login: bool = False
    username: Optional[str] = None
    password: Optional[str] = None  # Required if login=True, encrypted in memory


@router.post("/works/scrape-from-urls")
async def api_scrape_works_from_urls(request: ScrapeRequest, background_tasks: BackgroundTasks):
    """
    Scrape metadata from AO3 work URLs and store in database (runs in background).
    
    Request body:
        - urls: List of AO3 work URLs
        - force_rescrape: If True, rescrape even if work exists (default: False)
    
    Returns:
        Job ID for tracking the scraping operation. Use /downloader/jobs/{job_id} to check status.
    """
    if not request.urls:
        raise HTTPException(status_code=400, detail="At least one URL is required")
    
    try:
        from ao3tracker.downloader_service import create_job, execute_job
        
        # Create a scrape job for progress tracking
        params = {
            "urls": request.urls,
            "force_rescrape": request.force_rescrape,
            "login": request.login,
        }
        
        # Only include credentials if login is enabled
        if request.login:
            if request.username:
                params["username"] = request.username
            if request.password:
                # Encrypt password before storing in job parameters
                from ao3tracker.password_utils import encrypt_password
                params["password"] = encrypt_password(request.password)
        
        job_id = create_job("scrape_works", params)
        background_tasks.add_task(execute_job, job_id, background_tasks)
        
        return {
            "status": "pending",
            "job_id": job_id,
            "message": f"Scraping job started for {len(request.urls)} URL(s). Use /downloader/job/{job_id} to check status.",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error starting scraping job: {str(e)}")


# ============================================================================
# Interaction tracking endpoints for recommendations
# ============================================================================

class InteractionRequest(BaseModel):
    """Request model for interaction tracking."""
    user_id: int = 1
    work_id: int


class SubscribeRequest(BaseModel):
    """Request model for subscription tracking."""
    user_id: int = 1
    work_id: int
    subscribed: bool = True


class BookmarkRequest(BaseModel):
    """Request model for bookmark tracking."""
    user_id: int = 1
    work_id: int
    bookmarked: bool = True


class RatingRequest(BaseModel):
    """Request model for rating tracking."""
    user_id: int = 1
    work_id: int
    rating: int = Field(ge=1, le=5, description="Rating from 1 to 5 stars")


class NotesRequest(BaseModel):
    """Request model for notes tracking."""
    user_id: int = 1
    work_id: int
    notes: Optional[str] = None


@router.post("/interactions/view")
async def track_view(request: InteractionRequest):
    """Record that a user viewed a work."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (request.work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    update_interaction(
        conn=conn,
        user_id=request.user_id,
        work_id=request.work_id,
        increment_view=True,
    )
    conn.close()
    
    return {"status": "success", "message": f"View tracked for work {request.work_id}"}


@router.post("/interactions/subscribe")
async def track_subscribe(request: SubscribeRequest):
    """Record subscription status."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (request.work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    update_interaction(
        conn=conn,
        user_id=request.user_id,
        work_id=request.work_id,
        subscribed=request.subscribed,
    )
    conn.close()
    
    action = "subscribed to" if request.subscribed else "unsubscribed from"
    return {"status": "success", "message": f"User {action} work {request.work_id}"}


@router.post("/interactions/bookmark")
async def track_bookmark(request: BookmarkRequest):
    """Record bookmark status."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (request.work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    update_interaction(
        conn=conn,
        user_id=request.user_id,
        work_id=request.work_id,
        bookmarked=request.bookmarked,
    )
    conn.close()
    
    action = "bookmarked" if request.bookmarked else "unbookmarked"
    return {"status": "success", "message": f"User {action} work {request.work_id}"}


@router.post("/interactions/kudos")
async def track_kudos(request: InteractionRequest):
    """Record that user left kudos."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (request.work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    update_interaction(
        conn=conn,
        user_id=request.user_id,
        work_id=request.work_id,
        left_kudos=True,
    )
    conn.close()
    
    return {"status": "success", "message": f"Kudos tracked for work {request.work_id}"}


@router.post("/interactions/rating")
async def track_rating(request: RatingRequest):
    """Record user rating for a work (1-5 stars)."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (request.work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    # Validate rating
    if request.rating < 1 or request.rating > 5:
        conn.close()
        raise HTTPException(status_code=400, detail="Rating must be between 1 and 5")
    
    update_interaction(
        conn=conn,
        user_id=request.user_id,
        work_id=request.work_id,
        rating=request.rating,
        dropped=False,  # Clear dropped status when rating is set
    )
    conn.close()
    
    return {"status": "success", "message": f"Rating of {request.rating} stars recorded for work {request.work_id}"}


@router.get("/interactions")
async def get_interactions(user_id: int = Query(1, description="User ID")):
    """Get all interactions for a user."""
    conn = get_connection()
    interactions = get_user_interactions(conn, user_id)
    conn.close()
    
    return {"interactions": interactions, "count": len(interactions)}


@router.post("/interactions/dropped")
async def track_dropped(request: InteractionRequest):
    """Record that user dropped (didn't finish) a work."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (request.work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    update_interaction(
        conn=conn,
        user_id=request.user_id,
        work_id=request.work_id,
        dropped=True,
    )
    conn.close()
    
    return {"status": "success", "message": f"Work {request.work_id} marked as dropped"}


@router.get("/interactions/{work_id}")
async def get_work_interaction(work_id: int, user_id: int = Query(1, description="User ID")):
    """Get interaction data for a specific work."""
    conn = get_connection()
    cur = conn.cursor()
    
    row = cur.execute("""
        SELECT id, user_id, work_id, subscribed, bookmarked, left_kudos,
               view_count, rating, dropped, notes, last_viewed_at, created_at, updated_at
        FROM interactions
        WHERE user_id = ? AND work_id = ?
    """, (user_id, work_id)).fetchone()
    
    conn.close()
    
    if row:
        return {"interaction": dict(row)}
    else:
        return {"interaction": None}


@router.post("/interactions/notes")
async def track_notes(request: NotesRequest):
    """Save user notes for a work."""
    conn = get_connection()
    cur = conn.cursor()
    
    # Verify work exists
    work_row = cur.execute("SELECT id FROM works WHERE id = ?", (request.work_id,)).fetchone()
    if work_row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Work not found")
    
    update_interaction(
        conn=conn,
        user_id=request.user_id,
        work_id=request.work_id,
        notes=request.notes,
    )
    conn.close()
    
    return {"status": "success", "message": f"Notes saved for work {request.work_id}"}

