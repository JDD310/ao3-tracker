"""Service layer for managing discovery and scraping jobs."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import BackgroundTasks

from ao3tracker.db import get_connection

logger = logging.getLogger(__name__)


# Store active job callbacks for progress updates
_active_jobs: Dict[int, Any] = {}
# Store cancellation flags for jobs
_cancelled_jobs: set[int] = set()


class ProgressCallback:
    """Callback for progress updates during discovery/scraping."""
    
    def __init__(self, update_func=None):
        self.update_func = update_func
        self.messages = []
        self.cancelled = False
    
    def update(self, message: str):
        """Update progress message."""
        if self.update_func:
            self.update_func(message)
        self.messages.append(message)
    
    def is_cancelled(self) -> bool:
        """Check if job was cancelled."""
        return self.cancelled
    
    def cancel(self):
        """Cancel the job."""
        self.cancelled = True


def create_discovery_job(job_type: str, parameters: Dict[str, Any]) -> int:
    """Create a new discovery job and return its ID."""
    conn = get_connection()
    cur = conn.cursor()
    
    cur.execute("""
        INSERT INTO download_jobs (job_type, status, parameters)
        VALUES (?, 'pending', ?)
    """, (job_type, json.dumps(parameters)))
    
    job_id = cur.lastrowid
    conn.commit()
    conn.close()
    
    return job_id


def update_job_status(
    job_id: int,
    status: str,
    result: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
    progress: Optional[str] = None,
) -> None:
    """Update job status and results."""
    conn = get_connection()
    cur = conn.cursor()
    
    updates = []
    params = []
    
    updates.append("status = ?")
    params.append(status)
    
    if progress is not None:
        updates.append("progress_message = ?")
        params.append(progress)
    
    if result is not None:
        updates.append("result = ?")
        params.append(json.dumps(result))
    
    if error is not None:
        updates.append("error_message = ?")
        params.append(error)
    
    if status == "running" and not any("started_at" in u for u in updates):
        # Set started_at when job starts running
        updates.append("started_at = ?")
        params.append(datetime.now().isoformat())
    
    if status in ("completed", "failed", "cancelled"):
        updates.append("completed_at = ?")
        params.append(datetime.now().isoformat())
    
    params.append(job_id)
    
    query = f"UPDATE download_jobs SET {', '.join(updates)} WHERE id = ?"
    cur.execute(query, params)
    conn.commit()
    conn.close()


def get_job(job_id: int) -> Optional[Dict[str, Any]]:
    """Get job by ID."""
    conn = get_connection()
    cur = conn.cursor()
    
    row = cur.execute("""
        SELECT id, job_type, status, parameters, result, error_message,
               progress_message, created_at, started_at, completed_at
        FROM download_jobs
        WHERE id = ?
    """, (job_id,)).fetchone()
    
    conn.close()
    
    if not row:
        return None
    
    job = dict(row)
    
    # Parse JSON fields
    if job.get("parameters"):
        try:
            job["parameters"] = json.loads(job["parameters"])
        except (json.JSONDecodeError, TypeError):
            job["parameters"] = {}
    
    if job.get("result"):
        try:
            job["result"] = json.loads(job["result"])
        except (json.JSONDecodeError, TypeError):
            job["result"] = {}
    
    return job


def list_discovery_jobs(limit: int = 50, status: Optional[str] = None) -> list[Dict[str, Any]]:
    """List discovery jobs."""
    conn = get_connection()
    cur = conn.cursor()
    
    query = """
        SELECT id, job_type, status, parameters, result, error_message,
               progress_message, created_at, started_at, completed_at
        FROM download_jobs
        WHERE job_type IN ('discover_works', 'auto_discover_works')
    """
    params = []
    
    if status:
        query += " AND status = ?"
        params.append(status)
    
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    
    rows = cur.execute(query, params).fetchall()
    conn.close()
    
    jobs = []
    for row in rows:
        job = dict(row)
        
        # Parse JSON fields
        if job.get("parameters"):
            try:
                job["parameters"] = json.loads(job["parameters"])
            except (json.JSONDecodeError, TypeError):
                job["parameters"] = {}
        
        if job.get("result"):
            try:
                job["result"] = json.loads(job["result"])
            except (json.JSONDecodeError, TypeError):
                job["result"] = {}
        
        jobs.append(job)
    
    return jobs


async def execute_discovery_job(job_id: int, background_tasks: BackgroundTasks) -> None:
    """Execute a discovery job asynchronously."""
    job = get_job(job_id)
    if not job:
        return
    
    # Check if job was cancelled before starting
    if job_id in _cancelled_jobs:
        update_job_status(job_id, "cancelled", progress="Job was cancelled before execution")
        _cancelled_jobs.discard(job_id)
        return
    
    update_job_status(job_id, "running", progress="Initializing job...")
    
    # Create progress callback
    progress_callback = ProgressCallback(
        lambda msg: update_job_status(job_id, "running", progress=msg)
    )
    _active_jobs[job_id] = progress_callback
    
    try:
        job_type = job["job_type"]
        params = job["parameters"]
        
        result = None
        
        if job_type == "discover_works":
            from ao3tracker.recommendation.discovery import discover_works_from_ao3
            from ao3tracker.scrape_works import scrape_and_store_works
            from ao3tracker.recommendation import get_recommendation_service
            
            # Discover works
            progress_callback.update("Analyzing user preferences...")
            discovery_result = await asyncio.to_thread(
                discover_works_from_ao3,
                user_id=params.get("user_id", 1),
                max_works=params.get("max_works", 50),
                login=params.get("login", False),
                username=params.get("username"),
                password=params.get("password"),
            )
            
            if "error" in discovery_result:
                update_job_status(
                    job_id,
                    "failed",
                    error=discovery_result["error"],
                    progress="Discovery failed"
                )
                return
            
            discovered_urls = discovery_result.get("discovered_urls", [])
            progress_callback.update(f"Found {len(discovered_urls)} new works to scrape")
            
            # Scrape discovered works if auto_scrape is enabled
            scraped_count = 0
            failed_count = 0
            if params.get("auto_scrape", True) and discovered_urls:
                progress_callback.update(f"Scraping {len(discovered_urls)} discovered works...")
                
                # Scrape in batches
                batch_size = 10
                for i in range(0, len(discovered_urls), batch_size):
                    batch = discovered_urls[i:i + batch_size]
                    batch_num = (i // batch_size) + 1
                    total_batches = (len(discovered_urls) + batch_size - 1) // batch_size
                    
                    progress_callback.update(f"Scraping batch {batch_num}/{total_batches} ({len(batch)} works)...")
                    
                    try:
                        scrape_result = await asyncio.to_thread(
                            scrape_and_store_works,
                            batch,
                            force_rescrape=False,
                            login=params.get("login", False),
                            username=params.get("username"),
                            password=params.get("password"),
                            progress_callback=lambda msg: progress_callback.update(f"Batch {batch_num}: {msg}"),
                        )
                        batch_scraped = scrape_result.get("inserted", 0)
                        batch_failed = len(scrape_result.get("errors", []))
                        scraped_count += batch_scraped
                        failed_count += batch_failed
                    except Exception as e:
                        logger.error(f"Error scraping batch: {e}", exc_info=True)
                        failed_count += len(batch)
                        progress_callback.update(f"Batch {batch_num}: Error - {str(e)}")
                
                # Rebuild recommendation model if new works were added
                if scraped_count > 0:
                    progress_callback.update("Rebuilding recommendation model...")
                    try:
                        service = get_recommendation_service()
                        await asyncio.to_thread(service.rebuild_model)
                        progress_callback.update("Recommendation model rebuilt")
                    except Exception as e:
                        logger.error(f"Error rebuilding model: {e}", exc_info=True)
                        progress_callback.update(f"Error rebuilding model: {str(e)}")
            
            result = {
                "success": True,
                "discovered_urls": discovered_urls,
                "count": len(discovered_urls),
                "scraped_count": scraped_count,
                "failed_count": failed_count,
                "preferences_used": discovery_result.get("preferences_used", {}),
                "search_url": discovery_result.get("search_url"),
            }
            
        elif job_type == "auto_discover_works":
            from ao3tracker.recommendation.auto_discovery import run_auto_discovery
            
            progress_callback.update("Starting automatic discovery...")
            
            discovery_result = await asyncio.to_thread(
                run_auto_discovery,
                user_id=params.get("user_id", 1),
                max_total_works=params.get("max_works", 50),
                login=params.get("login", False),
                username=params.get("username"),
                password=params.get("password"),
            )
            
            result = {
                "success": True,
                "status": discovery_result.get("status"),
                "searches_run": discovery_result.get("searches_run", 0),
                "works_discovered": discovery_result.get("works_discovered", 0),
                "works_scraped": discovery_result.get("works_scraped", 0),
                "works_failed": discovery_result.get("works_failed", 0),
                "search_results": discovery_result.get("search_results", []),
            }
        
        else:
            raise ValueError(f"Unknown job type: {job_type}")
        
        update_job_status(job_id, "completed", result=result, progress="Job completed successfully")
        
    except Exception as e:
        error_msg = str(e)
        logger.error(f"Error executing discovery job {job_id}: {error_msg}", exc_info=True)
        update_job_status(job_id, "failed", error=error_msg, progress=f"Job failed: {error_msg}")
    
    finally:
        # Clean up
        _active_jobs.pop(job_id, None)
        _cancelled_jobs.discard(job_id)


def cancel_job(job_id: int) -> bool:
    """Cancel a running job."""
    if job_id in _active_jobs:
        callback = _active_jobs.get(job_id)
        if callback:
            callback.cancel()
        _cancelled_jobs.add(job_id)
        update_job_status(job_id, "cancelled", progress="Job cancellation requested")
        return True
    
    # If job hasn't started yet, mark it as cancelled
    job = get_job(job_id)
    if job and job["status"] == "pending":
        update_job_status(job_id, "cancelled", progress="Job cancelled before execution")
        return True
    
    return False

