"""Recommendation system for AO3 Tracker."""

from pathlib import Path
from ao3tracker.recommendation.service import RecommendationService

# Global service instance
_recommendation_service: RecommendationService = None


def get_recommendation_service() -> RecommendationService:
    """Get or create the global recommendation service instance."""
    global _recommendation_service
    if _recommendation_service is None:
        cache_dir = Path("data/recommendations")
        _recommendation_service = RecommendationService(model_cache_dir=cache_dir)
    return _recommendation_service

