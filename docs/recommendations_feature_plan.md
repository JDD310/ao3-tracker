# Recommendations Feature - High-Level Implementation Plan

## Overview
This document outlines the implementation plan for adding a content-based recommendation system to the AO3 Tracker application. The feature will suggest works to users based on their interaction history using TF-IDF vectorization and cosine similarity.

## Table of Contents
1. [Project Structure Review](#project-structure-review)
2. [Database Extensions](#database-extensions)
3. [Interaction Tracking Pipeline](#interaction-tracking-pipeline)
4. [Content-Based Recommendation Engine](#content-based-recommendation-engine)
5. [Recommendation Service Layer](#recommendation-service-layer)
6. [Backend API](#backend-api)
7. [Web UI Integration](#web-ui-integration)
8. [User Feedback Hooks](#user-feedback-hooks)
9. [Model Training/Rebuild Workflow](#model-trainingrebuild-workflow)
10. [Testing](#testing)
11. [Configuration](#configuration)
12. [Documentation](#documentation)

---

## 1. Project Structure Review

### Current Architecture
- **FastAPI App**: `src/ao3tracker/main.py` - Main application entry point
- **HTML Routes**: `src/ao3tracker/routes_html.py` - Web UI routes
- **API Routes**: `src/ao3tracker/routes_api.py` - REST API endpoints
- **Database**: `src/ao3tracker/db.py` - SQLite database operations
- **Models**: `src/ao3tracker/models.py` - Pydantic models for API
- **Templates**: `templates/` - Jinja2 HTML templates
- **Base Template**: `templates/base.html` - Navigation structure

### Current Navigation Tabs
Located in `templates/base.html`:
- Updates (`/`)
- Works (`/works`)
- Downloader (`/downloader`)
- Search (`/search`)
- Status (`/status`)

### Current Database Schema
- **works** table: Contains AO3 work metadata including:
  - Basic: `id`, `ao3_id`, `title`, `author`, `url`, `total_word_count`
  - Metadata: `fandoms`, `rating`, `archive_warnings`, `categories`, `relationships`, `characters`, `additional_tags`
  - Status: `chapters_current`, `chapters_max`, `status`, `published_at`, `updated_at`
  - Content: `summary_html`
- **updates** table: Tracks chapter updates with `work_id` foreign key
- **No user table or interaction tracking currently exists**

---

## 2. Database Extensions

### 2.1 User Table (if multi-user support needed)
**Decision Point**: Determine if the application needs multi-user support or if it's single-user.

**Option A: Single User (Simpler)**
- No user table needed
- Use a default `user_id = 1` or `NULL` for all interactions
- Simplifies initial implementation

**Option B: Multi-User (Future-proof)**
```sql
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    email TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
```

**Recommendation**: Start with Option A (single user), but design interaction table to support `user_id` FK for future expansion.

### 2.2 Interaction Table
Create a new table to track user-work interactions:

```sql
CREATE TABLE IF NOT EXISTS interactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER DEFAULT 1,  -- For single-user, use 1; add FK if multi-user
    work_id INTEGER NOT NULL,
    subscribed INTEGER DEFAULT 0,  -- Boolean: 0/1
    bookmarked INTEGER DEFAULT 0,   -- Boolean: 0/1
    left_kudos INTEGER DEFAULT 0,   -- Boolean: 0/1
    view_count INTEGER DEFAULT 0,
    last_viewed_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (work_id) REFERENCES works (id),
    UNIQUE(user_id, work_id)  -- One interaction record per user-work pair
);
```

**Migration Strategy**: Add this table creation to `init_db()` in `src/ao3tracker/db.py` with column existence checks (similar to existing pattern).

### 2.3 Work Model Extensions
The `works` table already has most needed fields:
- ✅ `fandoms` (TEXT)
- ✅ `characters` (TEXT)
- ✅ `relationships` (TEXT)
- ✅ `additional_tags` (TEXT) - This serves as `freeform_tags`
- ✅ `rating` (TEXT)
- ✅ `categories` (TEXT) - This serves as `category`
- ✅ `status` (TEXT) - Can derive `is_complete` from `chapters_current == chapters_max`
- ✅ `total_word_count` (INTEGER) - This serves as `word_count`
- ✅ `summary_html` (TEXT) - This serves as `summary`

**No additional columns needed** - existing schema is sufficient.

### 2.4 Helper Functions
Add to `src/ao3tracker/db.py`:

```python
def get_or_create_interaction(conn: sqlite3.Connection, user_id: int, work_id: int) -> dict:
    """Get existing interaction or create a new one."""
    
def update_interaction(
    conn: sqlite3.Connection,
    user_id: int,
    work_id: int,
    subscribed: Optional[bool] = None,
    bookmarked: Optional[bool] = None,
    left_kudos: Optional[bool] = None,
    increment_view: bool = False,
) -> None:
    """Update interaction record."""
    
def get_user_interactions(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """Get all interactions for a user."""
    
def compute_preference_score(interaction: dict) -> float:
    """Compute a preference score from interaction data.
    
    Suggested formula:
    - subscribed: +2.0
    - bookmarked: +1.5
    - left_kudos: +1.0
    - view_count: +0.1 per view (capped at 5.0)
    - Total: 0.0 to ~10.0+
    """
```

---

## 3. Interaction Tracking Pipeline

### 3.1 Identify Current Tracking Points
**Current State**: The application tracks:
- Work updates via email ingestion (`updates` table)
- Work metadata via scraping

**Missing**: No explicit user action tracking (views, subscriptions, bookmarks, kudos).

### 3.2 Add Tracking Endpoints
Create new endpoints in `src/ao3tracker/routes_api.py`:

```python
@router.post("/interactions/view")
async def track_view(user_id: int, work_id: int):
    """Record that a user viewed a work."""
    
@router.post("/interactions/subscribe")
async def track_subscribe(user_id: int, work_id: int, subscribed: bool = True):
    """Record subscription status."""
    
@router.post("/interactions/bookmark")
async def track_bookmark(user_id: int, work_id: int, bookmarked: bool = True):
    """Record bookmark status."""
    
@router.post("/interactions/kudos")
async def track_kudos(user_id: int, work_id: int):
    """Record that user left kudos."""
```

### 3.3 Add Tracking Hooks in HTML Routes
Modify `src/ao3tracker/routes_html.py`:

- **Work Detail Page** (`/works/{work_id}`):
  - On page load, automatically increment `view_count` and update `last_viewed_at`
  - Add buttons for "Subscribe", "Bookmark", "Leave Kudos" (if not already present)

- **Works List Page** (`/works`):
  - Add quick action buttons that trigger interaction updates

### 3.4 Frontend JavaScript
Add to templates (or create `static/recommendations.js`):

```javascript
// Track view when work detail page loads
async function trackView(workId) {
    await fetch('/api/v1/interactions/view', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({user_id: 1, work_id: workId})
    });
}

// Track subscription
async function trackSubscribe(workId, subscribed) {
    await fetch('/api/v1/interactions/subscribe', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({user_id: 1, work_id: workId, subscribed})
    });
}
```

---

## 4. Content-Based Recommendation Engine

### 4.1 Module Structure
Create `src/ao3tracker/recommendation/` directory:
```
src/ao3tracker/recommendation/
├── __init__.py
├── content_based.py      # TF-IDF model and recommendation logic
├── service.py            # RecommendationService class
└── build_model.py        # Script to rebuild model (optional)
```

### 4.2 TF-IDF Model Implementation
File: `src/ao3tracker/recommendation/content_based.py`

```python
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
import numpy as np
from typing import List, Dict, Optional
import pickle
from pathlib import Path

class ContentBasedRecommender:
    """Content-based recommendation engine using TF-IDF."""
    
    def __init__(self):
        self.vectorizer: Optional[TfidfVectorizer] = None
        self.tfidf_matrix: Optional[np.ndarray] = None
        self.work_id_to_index: Dict[int, int] = {}  # work_id -> matrix index
        self.index_to_work_id: Dict[int, int] = {}  # matrix index -> work_id
        
    def build_document_text(self, work: dict) -> str:
        """Build a text document from work metadata.
        
        Combines: fandoms + characters + relationships + additional_tags + summary
        """
        parts = []
        if work.get('fandoms'):
            parts.append(work['fandoms'])
        if work.get('characters'):
            parts.append(work['characters'])
        if work.get('relationships'):
            parts.append(work['relationships'])
        if work.get('additional_tags'):
            parts.append(work['additional_tags'])
        if work.get('summary_html'):
            # Strip HTML tags for text processing
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(work['summary_html'], 'html.parser')
            parts.append(soup.get_text())
        return ' '.join(parts)
    
    def build_model(self, works: List[dict]) -> None:
        """Build TF-IDF model from list of works."""
        documents = [self.build_document_text(work) for work in works]
        
        self.vectorizer = TfidfVectorizer(
            max_features=5000,  # Limit vocabulary size
            stop_words='english',
            ngram_range=(1, 2),  # Unigrams and bigrams
            min_df=2,  # Term must appear in at least 2 works
            max_df=0.95  # Ignore terms in >95% of works
        )
        
        self.tfidf_matrix = self.vectorizer.fit_transform(documents)
        
        # Build mappings
        for idx, work in enumerate(works):
            work_id = work['id']
            self.work_id_to_index[work_id] = idx
            self.index_to_work_id[idx] = work_id
    
    def compute_user_profile_vector(
        self,
        user_interactions: List[dict],
        preference_scores: List[float]
    ) -> np.ndarray:
        """Compute user profile vector from interactions.
        
        Args:
            user_interactions: List of interaction dicts with 'work_id'
            preference_scores: List of preference scores (same order)
        
        Returns:
            User profile vector (1D numpy array)
        """
        if not user_interactions:
            return np.zeros(self.tfidf_matrix.shape[1])
        
        # Get TF-IDF vectors for interacted works
        work_vectors = []
        weights = []
        
        for interaction, score in zip(user_interactions, preference_scores):
            work_id = interaction['work_id']
            if work_id in self.work_id_to_index:
                idx = self.work_id_to_index[work_id]
                work_vector = self.tfidf_matrix[idx].toarray()[0]
                work_vectors.append(work_vector)
                weights.append(score)
        
        if not work_vectors:
            return np.zeros(self.tfidf_matrix.shape[1])
        
        # Weighted average
        work_vectors = np.array(work_vectors)
        weights = np.array(weights)
        weights = weights / weights.sum()  # Normalize weights
        
        user_vector = np.average(work_vectors, axis=0, weights=weights)
        return user_vector
    
    def recommend_for_user(
        self,
        user_id: int,
        user_interactions: List[dict],
        preference_scores: List[float],
        limit: int = 50,
        exclude_work_ids: Optional[List[int]] = None
    ) -> List[Dict[str, float]]:
        """Generate recommendations for a user.
        
        Returns:
            List of dicts: [{'work_id': int, 'score': float}, ...]
        """
        # Compute user profile
        user_vector = self.compute_user_profile_vector(user_interactions, preference_scores)
        user_vector = user_vector.reshape(1, -1)
        
        # Compute cosine similarity with all works
        similarities = cosine_similarity(user_vector, self.tfidf_matrix)[0]
        
        # Build results
        results = []
        exclude_set = set(exclude_work_ids or [])
        
        for idx, score in enumerate(similarities):
            work_id = self.index_to_work_id[idx]
            
            # Exclude works user has already interacted with
            if work_id in exclude_set:
                continue
            
            # Exclude works with very low similarity
            if score < 0.01:
                continue
            
            results.append({'work_id': work_id, 'score': float(score)})
        
        # Sort by score descending
        results.sort(key=lambda x: x['score'], reverse=True)
        
        return results[:limit]
    
    def save_model(self, filepath: Path) -> None:
        """Save model to disk."""
        with open(filepath, 'wb') as f:
            pickle.dump({
                'vectorizer': self.vectorizer,
                'tfidf_matrix': self.tfidf_matrix,
                'work_id_to_index': self.work_id_to_index,
                'index_to_work_id': self.index_to_work_id,
            }, f)
    
    def load_model(self, filepath: Path) -> None:
        """Load model from disk."""
        with open(filepath, 'rb') as f:
            data = pickle.load(f)
            self.vectorizer = data['vectorizer']
            self.tfidf_matrix = data['tfidf_matrix']
            self.work_id_to_index = data['work_id_to_index']
            self.index_to_work_id = data['index_to_work_id']
```

### 4.3 Dependencies
Add to `requirements.txt`:
```
scikit-learn>=1.3.0
numpy>=1.24.0
beautifulsoup4>=4.12.0  # For HTML parsing in summaries
```

---

## 5. Recommendation Service Layer

### 5.1 Service Class
File: `src/ao3tracker/recommendation/service.py`

```python
from typing import List, Dict, Optional
from pathlib import Path
import logging
from datetime import datetime, timedelta
import threading

from ao3tracker.db import get_connection
from ao3tracker.recommendation.content_based import ContentBasedRecommender
from ao3tracker.recommendation.content_based import compute_preference_score

logger = logging.getLogger(__name__)

class RecommendationService:
    """Service layer for recommendation operations."""
    
    def __init__(self, model_cache_dir: Optional[Path] = None):
        self.model_cache_dir = model_cache_dir or Path("data/recommendations")
        self.model_cache_dir.mkdir(parents=True, exist_ok=True)
        self.model_file = self.model_cache_dir / "tfidf_model.pkl"
        
        self.recommender = ContentBasedRecommender()
        self.model_lock = threading.Lock()
        self.model_built_at: Optional[datetime] = None
        self.model_ttl = timedelta(hours=24)  # Rebuild model every 24 hours
        
    def _ensure_model_loaded(self) -> None:
        """Ensure the TF-IDF model is loaded or built."""
        with self.model_lock:
            # Check if model exists and is fresh
            if (self.model_file.exists() and 
                self.model_built_at and 
                datetime.now() - self.model_built_at < self.model_ttl):
                try:
                    self.recommender.load_model(self.model_file)
                    return
                except Exception as e:
                    logger.warning(f"Failed to load cached model: {e}")
            
            # Build new model
            logger.info("Building TF-IDF recommendation model...")
            self._build_model()
    
    def _build_model(self) -> None:
        """Build TF-IDF model from current database state."""
        conn = get_connection()
        cur = conn.cursor()
        
        # Fetch all works with metadata
        rows = cur.execute("""
            SELECT id, fandoms, characters, relationships, additional_tags, summary_html
            FROM works
            WHERE (fandoms IS NOT NULL OR characters IS NOT NULL OR 
                   relationships IS NOT NULL OR additional_tags IS NOT NULL OR
                   summary_html IS NOT NULL)
        """).fetchall()
        
        works = [dict(row) for row in rows]
        conn.close()
        
        if not works:
            logger.warning("No works with metadata found. Cannot build recommendation model.")
            return
        
        self.recommender.build_model(works)
        self.model_built_at = datetime.now()
        
        # Save model
        try:
            self.recommender.save_model(self.model_file)
            logger.info(f"Model built and saved. {len(works)} works processed.")
        except Exception as e:
            logger.error(f"Failed to save model: {e}")
    
    def get_recommendations(
        self,
        user_id: int,
        limit: int = 50,
        filters: Optional[Dict[str, any]] = None
    ) -> List[Dict]:
        """Get recommendations for a user.
        
        Args:
            user_id: User ID
            limit: Maximum number of recommendations
            filters: Optional filters:
                - fandom: str (filter by fandom)
                - rating: str (filter by rating)
                - is_complete: bool (filter by completion status)
                - min_word_count: int
                - max_word_count: int
        
        Returns:
            List of work dicts with recommendation scores
        """
        self._ensure_model_loaded()
        
        conn = get_connection()
        cur = conn.cursor()
        
        # Get user interactions
        interactions = cur.execute("""
            SELECT work_id, subscribed, bookmarked, left_kudos, view_count
            FROM interactions
            WHERE user_id = ?
        """, (user_id,)).fetchall()
        
        interactions = [dict(row) for row in interactions]
        conn.close()
        
        # Compute preference scores
        preference_scores = [compute_preference_score(inter) for inter in interactions]
        
        # Get recommendations
        exclude_work_ids = [inter['work_id'] for inter in interactions 
                           if compute_preference_score(inter) > 2.0]  # Exclude highly interacted works
        
        recommendations = self.recommender.recommend_for_user(
            user_id=user_id,
            user_interactions=interactions,
            preference_scores=preference_scores,
            limit=limit * 2,  # Get more to allow for filtering
            exclude_work_ids=exclude_work_ids
        )
        
        # Fetch full work details
        conn = get_connection()
        cur = conn.cursor()
        
        work_ids = [rec['work_id'] for rec in recommendations]
        if not work_ids:
            conn.close()
            return []
        
        placeholders = ','.join(['?'] * len(work_ids))
        rows = cur.execute(f"""
            SELECT id, title, author, url, fandoms, rating, total_word_count,
                   chapters_current, chapters_max, status, summary_html
            FROM works
            WHERE id IN ({placeholders})
        """, work_ids).fetchall()
        
        works_dict = {row['id']: dict(row) for row in rows}
        conn.close()
        
        # Combine with scores and apply filters
        results = []
        for rec in recommendations:
            work_id = rec['work_id']
            if work_id not in works_dict:
                continue
            
            work = works_dict[work_id]
            work['score'] = rec['score']
            work['is_complete'] = (work.get('chapters_current') == work.get('chapters_max'))
            
            # Apply filters
            if filters:
                if 'fandom' in filters and filters['fandom']:
                    if not work.get('fandoms') or filters['fandom'].lower() not in work['fandoms'].lower():
                        continue
                
                if 'rating' in filters and filters['rating']:
                    if work.get('rating') != filters['rating']:
                        continue
                
                if 'is_complete' in filters and filters['is_complete'] is not None:
                    if work['is_complete'] != filters['is_complete']:
                        continue
                
                if 'min_word_count' in filters and filters['min_word_count']:
                    if not work.get('total_word_count') or work['total_word_count'] < filters['min_word_count']:
                        continue
                
                if 'max_word_count' in filters and filters['max_word_count']:
                    if not work.get('total_word_count') or work['total_word_count'] > filters['max_word_count']:
                        continue
            
            results.append(work)
        
        # Re-sort by score after filtering
        results.sort(key=lambda x: x['score'], reverse=True)
        
        return results[:limit]
    
    def rebuild_model(self) -> None:
        """Force rebuild of the recommendation model."""
        with self.model_lock:
            self._build_model()
```

### 5.2 Singleton Instance
Create a singleton in `src/ao3tracker/recommendation/__init__.py`:

```python
from pathlib import Path
from ao3tracker.recommendation.service import RecommendationService

# Global service instance
_recommendation_service: RecommendationService = None

def get_recommendation_service() -> RecommendationService:
    global _recommendation_service
    if _recommendation_service is None:
        cache_dir = Path("data/recommendations")
        _recommendation_service = RecommendationService(model_cache_dir=cache_dir)
    return _recommendation_service
```

---

## 6. Backend API

### 6.1 Recommendations Router
File: `src/ao3tracker/routes_recommendations.py` (new file)

```python
from typing import Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ao3tracker.recommendation import get_recommendation_service
from ao3tracker.db import get_connection

router = APIRouter(prefix="/api/v1", tags=["recommendations"])

class RecommendationFilters(BaseModel):
    """Filters for recommendations."""
    fandom: Optional[str] = None
    rating: Optional[str] = None
    is_complete: Optional[bool] = None
    min_word_count: Optional[int] = None
    max_word_count: Optional[int] = None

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
    service = get_recommendation_service()
    
    filters = {
        'fandom': fandom,
        'rating': rating,
        'is_complete': is_complete,
        'min_word_count': min_word_count,
        'max_word_count': max_word_count,
    }
    filters = {k: v for k, v in filters.items() if v is not None}
    
    try:
        recommendations = service.get_recommendations(
            user_id=user_id,
            limit=limit,
            filters=filters if filters else None
        )
        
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
        raise HTTPException(status_code=500, detail=f"Error generating recommendations: {str(e)}")

class FeedbackRequest(BaseModel):
    """Feedback request model."""
    user_id: int
    work_id: int
    liked: Optional[bool] = None
    subscribed: Optional[bool] = None
    bookmarked: Optional[bool] = None

@router.post("/recommendations/feedback")
async def submit_feedback(request: FeedbackRequest):
    """Submit feedback on a recommendation."""
    from ao3tracker.db import update_interaction
    
    conn = get_connection()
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
```

### 6.2 Register Router
Add to `src/ao3tracker/main.py`:

```python
from ao3tracker import routes_recommendations

# ... existing code ...

app.include_router(routes_recommendations.router)
```

---

## 7. Web UI Integration

### 7.1 Add Recommendations Tab
Modify `templates/base.html`:

```html
<nav>
    <a href="/">Updates</a>
    <a href="/works">Works</a>
    <a href="/recommendations">Recommendations</a>  <!-- NEW -->
    <a href="/downloader">Downloader</a>
    <a href="/search">Search</a>
    <a href="/status">Status</a>
</nav>
```

### 7.2 Create Recommendations Template
File: `templates/recommendations.html`

```html
{% extends "base.html" %}

{% block title %}Recommendations - AO3 Tracker{% endblock %}

{% block content %}
<div class="recommendations-page">
    <h1>Recommendations</h1>
    
    <div class="filters">
        <label>
            Fandom:
            <input type="text" id="fandom-filter" placeholder="Filter by fandom">
        </label>
        <label>
            Rating:
            <select id="rating-filter">
                <option value="">All</option>
                <option value="General Audiences">General Audiences</option>
                <option value="Teen And Up Audiences">Teen And Up Audiences</option>
                <option value="Mature">Mature</option>
                <option value="Explicit">Explicit</option>
                <option value="Not Rated">Not Rated</option>
            </select>
        </label>
        <label>
            <input type="checkbox" id="complete-only"> Complete works only
        </label>
        <label>
            Min word count:
            <input type="number" id="min-words" min="0">
        </label>
        <label>
            Max word count:
            <input type="number" id="max-words" min="0">
        </label>
        <button onclick="loadRecommendations()">Apply Filters</button>
    </div>
    
    <div id="loading" style="display: none;">Loading recommendations...</div>
    <div id="error" style="display: none; color: red;"></div>
    
    <div id="recommendations-list">
        <!-- Recommendations will be loaded here -->
    </div>
    
    <div id="empty-state" style="display: none;">
        <p>No recommendations available yet. Start reading and interacting with works to get personalized recommendations!</p>
    </div>
</div>

<script src="/static/recommendations.js"></script>
{% endblock %}
```

### 7.3 Add Recommendations Route
Add to `src/ao3tracker/routes_html.py`:

```python
@router.get("/recommendations", response_class=HTMLResponse)
async def recommendations_page(request: Request):
    """Show recommendations page."""
    return templates.TemplateResponse(
        "recommendations.html",
        {"request": request},
    )
```

### 7.4 Frontend JavaScript
File: `static/recommendations.js`

```javascript
let currentFilters = {};

async function loadRecommendations() {
    const loadingEl = document.getElementById('loading');
    const errorEl = document.getElementById('error');
    const listEl = document.getElementById('recommendations-list');
    const emptyEl = document.getElementById('empty-state');
    
    loadingEl.style.display = 'block';
    errorEl.style.display = 'none';
    listEl.innerHTML = '';
    emptyEl.style.display = 'none';
    
    // Build query params
    const params = new URLSearchParams({
        user_id: 1,
        limit: 50,
    });
    
    const fandom = document.getElementById('fandom-filter').value;
    const rating = document.getElementById('rating-filter').value;
    const completeOnly = document.getElementById('complete-only').checked;
    const minWords = document.getElementById('min-words').value;
    const maxWords = document.getElementById('max-words').value;
    
    if (fandom) params.append('fandom', fandom);
    if (rating) params.append('rating', rating);
    if (completeOnly) params.append('is_complete', 'true');
    if (minWords) params.append('min_word_count', minWords);
    if (maxWords) params.append('max_word_count', maxWords);
    
    try {
        const response = await fetch(`/api/v1/recommendations?${params}`);
        if (!response.ok) throw new Error('Failed to load recommendations');
        
        const data = await response.json();
        loadingEl.style.display = 'none';
        
        if (data.recommendations.length === 0) {
            emptyEl.style.display = 'block';
            return;
        }
        
        // Render recommendations
        listEl.innerHTML = data.recommendations.map(work => `
            <div class="recommendation-item">
                <h3><a href="${work.url || '#'}" target="_blank">${work.title}</a></h3>
                <p class="author">by ${work.author}</p>
                <p class="metadata">
                    ${work.fandoms || 'No fandom'} | 
                    ${work.rating || 'Not rated'} | 
                    ${work.word_count ? work.word_count.toLocaleString() + ' words' : 'Unknown length'} |
                    ${work.is_complete ? 'Complete' : 'Incomplete'}
                </p>
                <p class="summary">${work.summary || 'No summary'}</p>
                <p class="score">Match: ${(work.score * 100).toFixed(1)}%</p>
                <div class="actions">
                    <button onclick="trackView(${work.id})">View</button>
                    <button onclick="trackSubscribe(${work.id}, true)">Subscribe</button>
                    <button onclick="trackBookmark(${work.id}, true)">Bookmark</button>
                    <button onclick="hideRecommendation(${work.id})">Not interested</button>
                </div>
            </div>
        `).join('');
    } catch (error) {
        loadingEl.style.display = 'none';
        errorEl.textContent = error.message;
        errorEl.style.display = 'block';
    }
}

async function hideRecommendation(workId) {
    // Mark as not interested (could add a "hidden" flag to interactions)
    await fetch('/api/v1/recommendations/feedback', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({user_id: 1, work_id: workId, liked: false})
    });
    
    // Remove from display
    loadRecommendations();
}

// Load on page load
document.addEventListener('DOMContentLoaded', loadRecommendations);
```

### 7.5 Add CSS Styling
Add to `static/style.css`:

```css
.recommendations-page {
    padding: 20px;
}

.filters {
    margin-bottom: 20px;
    padding: 15px;
    background: #f5f5f5;
    border-radius: 5px;
}

.filters label {
    margin-right: 15px;
}

.recommendation-item {
    border: 1px solid #ddd;
    padding: 15px;
    margin-bottom: 15px;
    border-radius: 5px;
}

.recommendation-item h3 {
    margin-top: 0;
}

.recommendation-item .metadata {
    color: #666;
    font-size: 0.9em;
}

.recommendation-item .summary {
    margin: 10px 0;
    color: #333;
}

.recommendation-item .score {
    font-weight: bold;
    color: #0066cc;
}

.recommendation-item .actions {
    margin-top: 10px;
}

.recommendation-item .actions button {
    margin-right: 10px;
    padding: 5px 10px;
}
```

---

## 8. User Feedback Hooks

### 8.1 Add Feedback Buttons
Already included in `recommendations.html` template (see section 7.2).

### 8.2 Implement Feedback Functions
Add to `static/recommendations.js`:

```javascript
async function trackView(workId) {
    await fetch('/api/v1/interactions/view', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({user_id: 1, work_id: workId})
    });
    // Optionally open work detail page
    window.location.href = `/works/${workId}`;
}

async function trackSubscribe(workId, subscribed) {
    await fetch('/api/v1/interactions/subscribe', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({user_id: 1, work_id: workId, subscribed})
    });
    // Refresh recommendations to reflect change
    loadRecommendations();
}

async function trackBookmark(workId, bookmarked) {
    await fetch('/api/v1/interactions/bookmark', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({user_id: 1, work_id: workId, bookmarked})
    });
}
```

### 8.3 Auto-track Views
Modify work detail page template or add JavaScript to auto-track views when page loads.

---

## 9. Model Training/Rebuild Workflow

### 9.1 Option A: Build on Startup (Simple)
Modify `src/ao3tracker/main.py`:

```python
@app.on_event("startup")
async def startup_event():
    """Start background tasks when the application starts."""
    # ... existing IMAP ingestion code ...
    
    # Build recommendation model in background
    from ao3tracker.recommendation import get_recommendation_service
    service = get_recommendation_service()
    asyncio.create_task(rebuild_model_async(service))

async def rebuild_model_async(service):
    """Rebuild recommendation model asynchronously."""
    await asyncio.sleep(60)  # Wait 1 minute after startup
    try:
        service.rebuild_model()
        logger.info("Recommendation model built successfully")
    except Exception as e:
        logger.error(f"Error building recommendation model: {e}")
```

### 9.2 Option B: Management Command
File: `src/ao3tracker/recommendation/build_model.py`:

```python
"""Management script to rebuild recommendation model."""
import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from ao3tracker.recommendation import get_recommendation_service

if __name__ == "__main__":
    print("Building recommendation model...")
    service = get_recommendation_service()
    service.rebuild_model()
    print("Model built successfully!")
```

Usage: `python -m ao3tracker.recommendation.build_model`

### 9.3 Option C: Admin Endpoint
Already implemented in section 6.1: `POST /api/v1/recommendations/rebuild`

**Recommendation**: Use Option A (build on startup) for automatic updates, with Option C (admin endpoint) for manual rebuilds.

---

## 10. Testing

### 10.1 Test Database Extensions
File: `tests/test_db_interactions.py`:

```python
import pytest
from ao3tracker.db import get_connection, init_db, update_interaction, get_user_interactions

def test_interaction_creation():
    init_db()
    conn = get_connection()
    # Test creating interaction
    update_interaction(conn, user_id=1, work_id=1, subscribed=True, increment_view=True)
    interactions = get_user_interactions(conn, user_id=1)
    assert len(interactions) > 0
    conn.close()
```

### 10.2 Test Recommendation Engine
File: `tests/test_recommendations.py`:

```python
import pytest
from ao3tracker.recommendation.content_based import ContentBasedRecommender, compute_preference_score

def test_tfidf_model_building():
    recommender = ContentBasedRecommender()
    works = [
        {'id': 1, 'fandoms': 'Harry Potter', 'characters': 'Harry/Draco', 'additional_tags': 'Enemies to Lovers'},
        {'id': 2, 'fandoms': 'Harry Potter', 'characters': 'Hermione/Ron', 'additional_tags': 'Friends to Lovers'},
    ]
    recommender.build_model(works)
    assert recommender.vectorizer is not None
    assert recommender.tfidf_matrix is not None

def test_preference_score():
    interaction = {
        'subscribed': True,
        'bookmarked': True,
        'left_kudos': True,
        'view_count': 5
    }
    score = compute_preference_score(interaction)
    assert score > 0
```

### 10.3 Test API Endpoints
File: `tests/test_recommendations_api.py`:

```python
from fastapi.testclient import TestClient
from ao3tracker.main import app

client = TestClient(app)

def test_get_recommendations():
    response = client.get("/api/v1/recommendations?user_id=1&limit=10")
    assert response.status_code == 200
    data = response.json()
    assert 'recommendations' in data
    assert 'count' in data
```

### 10.4 Test Filters
Verify that filters (fandom, rating, completion status, word count) are applied correctly.

---

## 11. Configuration

### 11.1 Environment Variables
Add to `.env` or configuration file:

```python
# Recommendation settings
RECOMMENDATION_MODEL_CACHE_DIR = "data/recommendations"
RECOMMENDATION_MODEL_TTL_HOURS = 24
RECOMMENDATION_MAX_WORKS = 10000  # Max works to include in model
RECOMMENDATION_DEFAULT_LIMIT = 50
RECOMMENDATION_MIN_SIMILARITY = 0.01  # Minimum similarity score to include
```

### 11.2 Configuration Module
File: `src/ao3tracker/config.py` (if not exists):

```python
import os
from pathlib import Path

RECOMMENDATION_MODEL_CACHE_DIR = Path(
    os.getenv("RECOMMENDATION_MODEL_CACHE_DIR", "data/recommendations")
)
RECOMMENDATION_MODEL_TTL_HOURS = int(
    os.getenv("RECOMMENDATION_MODEL_TTL_HOURS", "24")
)
RECOMMENDATION_DEFAULT_LIMIT = int(
    os.getenv("RECOMMENDATION_DEFAULT_LIMIT", "50")
)
```

---

## 12. Documentation

### 12.1 Feature Documentation
File: `docs/recommendations.md` (create this file):

```markdown
# Recommendations Feature Documentation

## Overview
The recommendations feature uses content-based filtering to suggest works to users based on their interaction history.

## Data Model

### Interactions Table
Tracks user interactions with works:
- `subscribed`: User has subscribed to work updates
- `bookmarked`: User has bookmarked the work
- `left_kudos`: User has left kudos
- `view_count`: Number of times user viewed the work
- `last_viewed_at`: Timestamp of last view

### Preference Score
Computed from interactions:
- subscribed: +2.0
- bookmarked: +1.5
- left_kudos: +1.0
- view_count: +0.1 per view (capped at 5.0)

## How It Works

1. **TF-IDF Vectorization**: Each work is converted to a text document using:
   - Fandoms
   - Characters
   - Relationships
   - Additional tags
   - Summary (HTML stripped)

2. **User Profile**: Weighted average of TF-IDF vectors for works the user has interacted with.

3. **Similarity**: Cosine similarity between user profile and all works.

4. **Filtering**: Excludes works user has already heavily interacted with, applies optional filters.

## Rebuilding the Model

### Automatic
Model rebuilds automatically on startup (after 1 minute delay) and when TTL expires.

### Manual
- API: `POST /api/v1/recommendations/rebuild`
- Command: `python -m ao3tracker.recommendation.build_model`

## Extending the Feature

### Collaborative Filtering
Add user-user similarity based on interaction patterns.

### Hybrid Models
Combine content-based and collaborative filtering.

### Machine Learning
Train a neural network on interaction data for better recommendations.
```

---

## Implementation Checklist

### Phase 1: Database & Tracking
- [ ] Create `interactions` table in `init_db()`
- [ ] Add helper functions: `get_or_create_interaction()`, `update_interaction()`, `get_user_interactions()`, `compute_preference_score()`
- [ ] Add interaction tracking endpoints: `/api/v1/interactions/view`, `/subscribe`, `/bookmark`, `/kudos`
- [ ] Add auto-tracking on work detail page load

### Phase 2: Recommendation Engine
- [ ] Create `src/ao3tracker/recommendation/` directory
- [ ] Implement `ContentBasedRecommender` class
- [ ] Implement `RecommendationService` class
- [ ] Add dependencies: `scikit-learn`, `numpy`, `beautifulsoup4`

### Phase 3: API
- [ ] Create `routes_recommendations.py`
- [ ] Implement `GET /api/v1/recommendations`
- [ ] Implement `POST /api/v1/recommendations/feedback`
- [ ] Implement `POST /api/v1/recommendations/rebuild`
- [ ] Register router in `main.py`

### Phase 4: UI
- [ ] Add "Recommendations" tab to `base.html`
- [ ] Create `templates/recommendations.html`
- [ ] Create `static/recommendations.js`
- [ ] Add CSS styling
- [ ] Add recommendations route to `routes_html.py`

### Phase 5: Model Building
- [ ] Implement model rebuild on startup (optional)
- [ ] Create management command script (optional)
- [ ] Test model building with sample data

### Phase 6: Testing
- [ ] Write tests for database interactions
- [ ] Write tests for recommendation engine
- [ ] Write tests for API endpoints
- [ ] Test filters and edge cases

### Phase 7: Documentation
- [ ] Write `docs/recommendations.md`
- [ ] Update main README with recommendations feature
- [ ] Add API documentation

---

## Notes

- **Single User Assumption**: Initial implementation assumes single-user (user_id=1). Can be extended later.
- **Model Caching**: Model is cached to disk and rebuilt periodically. In-memory cache with TTL for performance.
- **Performance**: For large databases (>10k works), consider:
  - Limiting works included in model (e.g., only works with sufficient metadata)
  - Incremental model updates
  - Background job processing
- **Future Enhancements**:
  - Collaborative filtering
  - Hybrid recommendation models
  - Real-time model updates
  - Multi-user support with user authentication
  - Recommendation explanations ("Why this rec?")

