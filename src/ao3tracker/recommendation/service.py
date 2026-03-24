"""Recommendation service layer."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Optional

from ao3tracker.db import get_connection, compute_preference_score
from ao3tracker.recommendation.content_based import ContentBasedRecommender

logger = logging.getLogger(__name__)


class RecommendationService:
    """Service layer for recommendation operations."""
    
    def __init__(self, model_cache_dir: Optional[Path] = None):
        """Initialize recommendation service.
        
        Args:
            model_cache_dir: Directory to cache the TF-IDF model
        """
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
                    logger.info("Loaded cached recommendation model")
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
        
        print(f"[Recommendations] Building model with {len(works)} works")
        
        if not works:
            logger.warning("No works with metadata found. Cannot build recommendation model.")
            print(f"[Recommendations] WARNING: No works with metadata found. Cannot build recommendation model.")
            return
        
        try:
            self.recommender.build_model(works)
            self.model_built_at = datetime.now()
            
            # Save model
            self.recommender.save_model(self.model_file)
            logger.info(f"Model built and saved. {len(works)} works processed.")
        except Exception as e:
            logger.error(f"Failed to build/save model: {e}")
            raise
    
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
        
        # Get user interactions (including ratings and dropped status)
        interactions = cur.execute("""
            SELECT work_id, subscribed, bookmarked, left_kudos, view_count, rating, dropped
            FROM interactions
            WHERE user_id = ?
        """, (user_id,)).fetchall()
        
        interactions = [dict(row) for row in interactions]
        conn.close()
        
        print(f"[Recommendations] User {user_id} has {len(interactions)} interactions")
        
        if not interactions:
            print(f"[Recommendations] No interactions found. User needs to interact with works first.")
            return []
        
        # Compute preference scores
        preference_scores = [compute_preference_score(inter) for inter in interactions]
        
        # Get recommendations
        # Exclude works with high preference scores (already heavily interacted with)
        # Also exclude dropped works (negative preference score)
        exclude_work_ids = [
            inter['work_id'] for inter in interactions 
            if compute_preference_score(inter) > 2.0 or inter.get('dropped', 0)
        ]
        
        print(f"[Recommendations] Excluding {len(exclude_work_ids)} works user has heavily interacted with")
        
        recommendations = self.recommender.recommend_for_user(
            user_id=user_id,
            user_interactions=interactions,
            preference_scores=preference_scores,
            limit=limit * 2,  # Get more to allow for filtering
            exclude_work_ids=exclude_work_ids
        )
        
        print(f"[Recommendations] Recommender returned {len(recommendations)} candidate recommendations")
        
        if not recommendations:
            print(f"[Recommendations] No recommendations generated. Possible reasons:")
            print(f"  - No works in database with metadata")
            print(f"  - All works already interacted with")
            print(f"  - Model not built properly")
            return []
        
        # Fetch full work details
        conn = get_connection()
        cur = conn.cursor()
        
        work_ids = [rec['work_id'] for rec in recommendations]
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
            work['is_complete'] = (
                work.get('chapters_current') is not None and
                work.get('chapters_max') is not None and
                work.get('chapters_current') == work.get('chapters_max')
            )
            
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
        
        # Apply fandom diversity reranking: diminishing returns per fandom
        results = self._diversify_by_fandom(results)

        print(f"[Recommendations] After filtering and diversifying: {len(results)} recommendations")

        return results[:limit]

    @staticmethod
    def _diversify_by_fandom(
        results: List[Dict],
        decay: float = 0.3,
    ) -> List[Dict]:
        """Rerank results so no single fandom dominates the list.

        Each work's effective score is multiplied by 1/(1 + count * decay)
        where count is how many works from that fandom already appear higher
        in the list.  A decay of 0.3 means the 4th work from the same fandom
        is scored at ~half its raw similarity.
        """
        from collections import Counter
        fandom_counts: Counter = Counter()
        reranked: List[tuple] = []  # (effective_score, original_index, work)

        for idx, work in enumerate(results):
            primary_fandom = ""
            if work.get("fandoms"):
                primary_fandom = work["fandoms"].split(",")[0].strip()
            count = fandom_counts[primary_fandom]
            effective = work["score"] / (1.0 + count * decay)
            reranked.append((effective, idx, work))
            fandom_counts[primary_fandom] += 1

        reranked.sort(key=lambda t: t[0], reverse=True)

        # Re-assign fandom counts for final ordering (greedy pass)
        fandom_counts.clear()
        final: List[Dict] = []
        # Use greedy selection: pick best effective score, update counts, re-score remaining
        remaining = list(reranked)
        while remaining:
            # Find best candidate given current fandom counts
            best_idx = 0
            best_eff = -1.0
            for i, (_, orig_idx, work) in enumerate(remaining):
                primary_fandom = ""
                if work.get("fandoms"):
                    primary_fandom = work["fandoms"].split(",")[0].strip()
                count = fandom_counts[primary_fandom]
                eff = work["score"] / (1.0 + count * decay)
                if eff > best_eff:
                    best_eff = eff
                    best_idx = i
            _, _, chosen = remaining.pop(best_idx)
            primary_fandom = ""
            if chosen.get("fandoms"):
                primary_fandom = chosen["fandoms"].split(",")[0].strip()
            fandom_counts[primary_fandom] += 1
            final.append(chosen)

        return final
    
    def rebuild_model(self) -> None:
        """Force rebuild of the recommendation model."""
        with self.model_lock:
            self._build_model()

