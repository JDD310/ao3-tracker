"""Routes for Settings/Utilities page."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ao3tracker.app_config import get_all_app_settings, set_app_setting
from ao3tracker.db import reset_database, reset_processed_messages_only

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
    login: Optional[str] = Form(None),
    username: Optional[str] = Form(None),
    password: Optional[str] = Form(None),
):
    """Run rescrape all works utility."""
    try:
        from ao3tracker.rescrape_all_works import get_all_work_urls
        from ao3tracker.scrape_works import scrape_and_store_works
        
        # Get all work URLs
        urls = get_all_work_urls()
        
        if not urls:
            return {
                "status": "info",
                "message": "No works found in database to rescrape"
            }
        
        # Determine if login is requested
        use_login = login == "true" or login is True
        
        # Run in background task
        async def run_rescrape():
            def progress_callback(message: str):
                # Could log to a job table or return via websocket
                pass
            
            await asyncio.to_thread(
                scrape_and_store_works,
                urls,
                force_rescrape=True,
                login=use_login,
                username=username if use_login else None,
                password=password if use_login else None,
                progress_callback=progress_callback,
            )
        
        background_tasks.add_task(run_rescrape)
        
        return {
            "status": "success",
            "message": f"Rescrape started for {len(urls)} work(s)"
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

