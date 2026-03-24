"""Content-based recommendation engine using TF-IDF."""

from __future__ import annotations

from typing import List, Dict, Optional
import numpy as np
try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    _SKLEARN_IMPORT_ERROR: Optional[Exception] = None
except Exception as exc:
    TfidfVectorizer = None  # type: ignore[assignment]
    cosine_similarity = None  # type: ignore[assignment]
    _SKLEARN_IMPORT_ERROR = exc
import pickle
from pathlib import Path


def compute_preference_score(interaction: dict) -> float:
    """Compute a preference score from interaction data.
    
    Scoring formula:
    - subscribed: +2.0
    - bookmarked: +1.5
    - left_kudos: +1.0
    - view_count: +0.1 per view (capped at 5.0)
    
    Args:
        interaction: Dict with 'subscribed', 'bookmarked', 'left_kudos', 'view_count'
    
    Returns:
        Preference score (0.0 to ~10.0+)
    """
    score = 0.0
    
    if interaction.get('subscribed', 0):
        score += 2.0
    
    if interaction.get('bookmarked', 0):
        score += 1.5
    
    if interaction.get('left_kudos', 0):
        score += 1.0
    
    view_count = interaction.get('view_count', 0) or 0
    view_score = min(view_count * 0.1, 5.0)  # Cap at 5.0
    score += view_score
    
    return score


class ContentBasedRecommender:
    """Content-based recommendation engine using TF-IDF."""

    def __init__(self):
        self.vectorizer: Optional[TfidfVectorizer] = None
        self.tfidf_matrix: Optional[np.ndarray] = None
        self.work_id_to_index: Dict[int, int] = {}  # work_id -> matrix index
        self.index_to_work_id: Dict[int, int] = {}  # matrix index -> work_id
        self.work_id_to_fandom: Dict[int, str] = {}  # work_id -> primary fandom

    def _ensure_sklearn_available(self) -> None:
        """Raise a helpful error if scikit-learn is not installed."""
        if _SKLEARN_IMPORT_ERROR is not None:
            raise RuntimeError(
                "scikit-learn is required for recommendations. "
                "Install it with: pip install -r requirements.txt"
            )
        
    def build_document_text(self, work: dict) -> str:
        """Build a text document from work metadata.
        
        Combines: fandoms + characters + relationships + additional_tags + summary
        
        Args:
            work: Dict with work metadata
        
        Returns:
            Combined text string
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
            try:
                from bs4 import BeautifulSoup
                soup = BeautifulSoup(work['summary_html'], 'html.parser')
                parts.append(soup.get_text())
            except ImportError:
                # Fallback: basic HTML tag removal
                import re
                text = re.sub(r'<[^>]+>', '', work['summary_html'])
                parts.append(text)
        
        return ' '.join(parts)
    
    def build_model(self, works: List[dict]) -> None:
        """Build TF-IDF model from list of works.
        
        Args:
            works: List of work dicts with metadata
        """
        self._ensure_sklearn_available()
        if not works:
            raise ValueError("Cannot build model with empty works list")
        
        documents = [self.build_document_text(work) for work in works]
        
        # Filter out empty documents
        valid_works = []
        valid_documents = []
        for work, doc in zip(works, documents):
            if doc.strip():  # Only include works with non-empty text
                valid_works.append(work)
                valid_documents.append(doc)
        
        if not valid_documents:
            raise ValueError("No works with valid text content found")
        
        self.vectorizer = TfidfVectorizer(
            max_features=5000,  # Limit vocabulary size
            stop_words='english',
            ngram_range=(1, 2),  # Unigrams and bigrams
            min_df=2,  # Term must appear in at least 2 works
            max_df=0.95  # Ignore terms in >95% of works
        )
        
        self.tfidf_matrix = self.vectorizer.fit_transform(valid_documents)
        
        # Build mappings
        self.work_id_to_index = {}
        self.index_to_work_id = {}
        
        for idx, work in enumerate(valid_works):
            work_id = work['id']
            self.work_id_to_index[work_id] = idx
            self.index_to_work_id[idx] = work_id
            # Store primary fandom (first listed) for diversity features
            if work.get('fandoms'):
                primary = work['fandoms'].split(',')[0].strip()
                if primary:
                    self.work_id_to_fandom[work_id] = primary
    
    def compute_user_profile_vector(
        self,
        user_interactions: List[dict],
        preference_scores: List[float]
    ) -> np.ndarray:
        """Compute user profile vector from interactions, normalized by fandom.

        Groups interactions by primary fandom and computes a per-fandom centroid,
        then combines centroids using sqrt-weighted fandom importance. This prevents
        a single dominant fandom from overwhelming the profile.

        Args:
            user_interactions: List of interaction dicts with 'work_id'
            preference_scores: List of preference scores (same order as interactions)

        Returns:
            User profile vector (1D numpy array)
        """
        if not user_interactions or self.tfidf_matrix is None:
            if self.tfidf_matrix is not None:
                return np.zeros(self.tfidf_matrix.shape[1])
            return np.array([])

        # Group interactions by fandom
        fandom_data: Dict[str, List[tuple]] = {}  # fandom -> [(vector, score)]
        unknown_fandom: List[tuple] = []

        for interaction, score in zip(user_interactions, preference_scores):
            work_id = interaction['work_id']
            if work_id not in self.work_id_to_index:
                continue
            idx = self.work_id_to_index[work_id]
            work_vector = self.tfidf_matrix[idx].toarray()[0]
            fandom = self.work_id_to_fandom.get(work_id)
            if fandom:
                fandom_data.setdefault(fandom, []).append((work_vector, score))
            else:
                unknown_fandom.append((work_vector, score))

        if not fandom_data and not unknown_fandom:
            return np.zeros(self.tfidf_matrix.shape[1])

        # Compute per-fandom centroids with internal preference weighting
        fandom_centroids = []
        fandom_weights = []

        for fandom, items in fandom_data.items():
            vectors = np.array([v for v, _ in items])
            scores = np.array([s for _, s in items])
            total_score = scores.sum()
            if total_score > 0:
                scores_norm = scores / total_score
            else:
                scores_norm = np.ones(len(scores)) / len(scores)
            centroid = np.average(vectors, axis=0, weights=scores_norm)
            fandom_centroids.append(centroid)
            # sqrt weighting: diminishing returns for dominant fandoms
            fandom_weights.append(np.sqrt(max(total_score, 1.0)))

        # Include unknown-fandom works as their own group
        if unknown_fandom:
            vectors = np.array([v for v, _ in unknown_fandom])
            scores = np.array([s for _, s in unknown_fandom])
            total_score = scores.sum()
            if total_score > 0:
                scores_norm = scores / total_score
            else:
                scores_norm = np.ones(len(scores)) / len(scores)
            centroid = np.average(vectors, axis=0, weights=scores_norm)
            fandom_centroids.append(centroid)
            fandom_weights.append(np.sqrt(max(total_score, 1.0)))

        # Combine fandom centroids
        fandom_centroids = np.array(fandom_centroids)
        fandom_weights = np.array(fandom_weights)
        fandom_weights = fandom_weights / fandom_weights.sum()

        user_vector = np.average(fandom_centroids, axis=0, weights=fandom_weights)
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
        
        Args:
            user_id: User ID (for logging/debugging)
            user_interactions: List of interaction dicts
            preference_scores: List of preference scores
            limit: Maximum number of recommendations
            exclude_work_ids: List of work IDs to exclude from results
        
        Returns:
            List of dicts: [{'work_id': int, 'score': float}, ...]
        """
        self._ensure_sklearn_available()
        if self.tfidf_matrix is None or self.vectorizer is None:
            print(f"[Recommendations] Model not built - tfidf_matrix or vectorizer is None")
            return []
        
        if not user_interactions:
            print(f"[Recommendations] No user interactions provided")
            return []
        
        # Compute user profile
        user_vector = self.compute_user_profile_vector(user_interactions, preference_scores)
        
        if user_vector.size == 0:
            print(f"[Recommendations] User profile vector is empty")
            return []
        
        user_vector = user_vector.reshape(1, -1)
        
        # Compute cosine similarity with all works
        similarities = cosine_similarity(user_vector, self.tfidf_matrix)[0]
        
        print(f"[Recommendations] Computed similarities for {len(similarities)} works")
        
        # Build results
        results = []
        exclude_set = set(exclude_work_ids or [])
        low_score_count = 0
        excluded_count = 0
        
        for idx, score in enumerate(similarities):
            work_id = self.index_to_work_id.get(idx)
            if work_id is None:
                continue
            
            # Exclude works user has already interacted with
            if work_id in exclude_set:
                excluded_count += 1
                continue
            
            # Exclude works with very low similarity
            if score < 0.01:
                low_score_count += 1
                continue
            
            results.append({'work_id': work_id, 'score': float(score)})
        
        print(f"[Recommendations] Found {len(results)} recommendations (excluded {excluded_count} already interacted, {low_score_count} low similarity)")
        
        # Sort by score descending
        results.sort(key=lambda x: x['score'], reverse=True)
        
        return results[:limit]
    
    def save_model(self, filepath: Path) -> None:
        """Save model to disk.
        
        Args:
            filepath: Path to save the model
        """
        if self.vectorizer is None or self.tfidf_matrix is None:
            raise ValueError("Cannot save model: model not built")
        
        with open(filepath, 'wb') as f:
            pickle.dump({
                'vectorizer': self.vectorizer,
                'tfidf_matrix': self.tfidf_matrix,
                'work_id_to_index': self.work_id_to_index,
                'index_to_work_id': self.index_to_work_id,
                'work_id_to_fandom': self.work_id_to_fandom,
            }, f)
    
    def load_model(self, filepath: Path) -> None:
        """Load model from disk.
        
        Args:
            filepath: Path to load the model from
        """
        self._ensure_sklearn_available()
        with open(filepath, 'rb') as f:
            data = pickle.load(f)
            self.vectorizer = data['vectorizer']
            self.tfidf_matrix = data['tfidf_matrix']
            self.work_id_to_index = data['work_id_to_index']
            self.index_to_work_id = data['index_to_work_id']
            self.work_id_to_fandom = data.get('work_id_to_fandom', {})


def sklearn_available() -> bool:
    """Return True if scikit-learn imports successfully."""
    return _SKLEARN_IMPORT_ERROR is None


def sklearn_import_error() -> Optional[Exception]:
    """Return the scikit-learn import error, if any."""
    return _SKLEARN_IMPORT_ERROR

