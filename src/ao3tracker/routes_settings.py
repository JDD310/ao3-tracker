"""Routes for Settings/Utilities page."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ao3tracker.app_config import get_all_app_settings, set_app_setting
from ao3tracker.db import (
    backup_database,
    list_backups,
    reset_database,
    reset_processed_messages_only,
    restore_database,
)

# Get project root (same level as src/)
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Set up template directory
TEMPLATES_DIR = BASE_DIR / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["settings"])


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    """Show Settings/Utilities page."""
    app_settings = get_all_app_settings()
    
    return templates.TemplateResponse(
        "settings.html",
        {
            "request": request,
            "app_settings": app_settings,
        },
    )


@router.post("/settings/app", response_class=JSONResponse)
async def update_app_settings(
    request: Request,
    settings: dict,
):
    """Update app settings."""
    # Validate and update settings
    for key, value in settings.items():
        # Only allow known settings
        from ao3tracker.app_config import DEFAULT_APP_SETTINGS
        if key in DEFAULT_APP_SETTINGS:
            set_app_setting(key, value)
    
    return {"status": "success", "message": "Settings updated"}


# ============================================================================
# Utility Execution Endpoints
# ============================================================================

@router.post("/settings/utilities/ingest-imap", response_class=JSONResponse)
async def run_imap_ingestion_utility(
    request: Request,
    background_tasks: BackgroundTasks,
    max_messages: int = Form(100),
):
    """Run IMAP ingestion manually."""
    try:
        from ao3tracker.ingest_imap import ingest_new_ao3_emails_imap
        
        # Run in background task
        async def run_ingestion():
            await asyncio.to_thread(ingest_new_ao3_emails_imap, max_messages=max_messages)
        
        background_tasks.add_task(run_ingestion)
        
        return {
            "status": "success",
            "message": f"IMAP ingestion started (processing up to {max_messages} messages)"
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error starting IMAP ingestion: {str(e)}")


@router.post("/settings/utilities/rescrape-works", response_class=JSONResponse)
async def run_rescrape_works_utility(
    request: Request,
    background_tasks: BackgroundTasks,
    only_missing_metadata: Optional[str] = Form(None),
    login: Optional[str] = Form(None),
    username: Optional[str] = Form(None),
    password: Optional[str] = Form(None),
):
    """Run rescrape all works utility via job system."""
    try:
        from ao3tracker.downloader_service import create_job, execute_job
        
        # Handle checkbox - if present and truthy, it's checked
        only_missing = only_missing_metadata is not None and only_missing_metadata.lower() in ("true", "on", "1", "yes")
        
        # Determine if login is requested
        use_login = login == "true" or login is True
        
        params = {
            "login": use_login,
            "only_missing_metadata": only_missing,
        }
        
        # Only include credentials if login is enabled
        if use_login:
            if username:
                params["username"] = username
            if password:
                # Encrypt password before storing in job parameters
                from ao3tracker.password_utils import encrypt_password
                params["password"] = encrypt_password(password)
        
        # Create job and execute it
        job_id = create_job("rescrape_all_works", params)
        background_tasks.add_task(execute_job, job_id, background_tasks)
        
        return {
            "status": "success",
            "job_id": job_id,
            "message": f"Rescrape job created (ID: {job_id}). Check the Downloader page to view progress."
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error starting rescrape: {str(e)}")


@router.post("/settings/utilities/reset-processed-messages", response_class=JSONResponse)
async def reset_processed_messages_utility(request: Request):
    """Reset processed messages table (clears email processing history)."""
    try:
        reset_processed_messages_only()
        
        return {
            "status": "success",
            "message": "Processed messages table cleared. Works and updates remain intact."
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error resetting processed messages: {str(e)}")


@router.post("/settings/utilities/reset-database", response_class=JSONResponse)
async def reset_database_utility(
    request: Request,
    confirm: bool = Form(False),
):
    """Reset entire database (WARNING: deletes all data)."""
    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="Reset requires explicit confirmation. Set confirm=true in the request."
        )
    
    try:
        reset_database()
        
        return {
            "status": "success",
            "message": "Database reset complete. All data has been deleted."
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error resetting database: {str(e)}")


@router.post("/settings/utilities/backup-database", response_class=JSONResponse)
async def backup_database_utility(request: Request):
    """Create a backup of the database."""
    try:
        backup_path = backup_database()
        backup_filename = Path(backup_path).name
        
        return {
            "status": "success",
            "message": f"Backup created successfully: {backup_filename}",
            "backup_filename": backup_filename,
            "backup_path": backup_path,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating backup: {str(e)}")


@router.get("/settings/utilities/list-backups", response_class=JSONResponse)
async def list_backups_utility(request: Request):
    """List all available database backups."""
    try:
        backups = list_backups()
        
        return {
            "status": "success",
            "backups": backups,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error listing backups: {str(e)}")


@router.post("/settings/utilities/restore-database", response_class=JSONResponse)
async def restore_database_utility(
    request: Request,
    backup_filename: str = Form(...),
):
    """Restore the database from a backup file."""
    try:
        restore_database(backup_filename)
        
        return {
            "status": "success",
            "message": f"Database restored successfully from: {backup_filename}",
        }
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error restoring database: {str(e)}")

