from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List


# Text that means the model left a field unfilled. Bare "..." and "example" are
# deliberately absent: real analysis prose contains both.
PLACEHOLDER_TOKENS = ("n/a", "todo", "tbd", "lorem ipsum", "placeholder", "calculating")

# The prompt schema describes fields as "<TAM in INR Cr>". If one of those comes
# back it means the model echoed the schema instead of answering.
PLACEHOLDER_PATTERN = re.compile(r"<[^>]{3,60}>")

MIN_PAIN_POINTS = 2
MIN_TITLE_CHARS = 10
MIN_DESCRIPTION_CHARS = 30
MIN_OPPORTUNITY_CHARS = 20
MIN_RECOMMENDATION_CHARS = 10


def check_response_quality(response: Dict[str, Any]) -> Dict[str, Any]:
    """Score an analyser response 0-100 against the schema it actually emits.

    Supports both the current shape (pain_points/opportunity/score) and the
    legacy shape (top_pain_points/best_opportunity/severity).
    """
    issues: List[str] = []
    checks_passed = 0
    total_checks = 5

    # A degraded response is deliberately empty, so grading it as poor quality
    # would only produce noise. Report it as such and skip the rubric.
    if response.get("analysis_available") is False:
        return {
            "passed": False,
            "score": 0,
            "issues": ["analysis unavailable; raw scraped evidence only"],
            "skipped": True,
            "response": response,
        }

    pain_points = _get_pain_points(response)

    if isinstance(pain_points, list) and len(pain_points) >= MIN_PAIN_POINTS:
        checks_passed += 1
    else:
        issues.append(f"pain_points must have at least {MIN_PAIN_POINTS} items")

    if _pain_points_valid(pain_points):
        checks_passed += 1
    else:
        issues.append("each pain point needs a title, a description, and a severity or score")

    if _opportunity_valid(response):
        checks_passed += 1
    else:
        issues.append(f"opportunity must be a string longer than {MIN_OPPORTUNITY_CHARS} chars")

    if _recommendation_valid(response, pain_points):
        checks_passed += 1
    else:
        issues.append("build_recommendation must describe something buildable")

    if not _contains_placeholder(response):
        checks_passed += 1
    else:
        issues.append("response contains placeholder text")

    score = int((checks_passed / total_checks) * 100)
    return {
        "passed": score == 100,
        "score": score,
        "issues": issues,
        "skipped": False,
        "response": response,
    }


def _get_pain_points(response: Dict[str, Any]) -> Any:
    return response.get("pain_points") or response.get("top_pain_points")


def _pain_points_valid(pain_points: Any) -> bool:
    if not isinstance(pain_points, list) or len(pain_points) < MIN_PAIN_POINTS:
        return False

    for point in pain_points:
        if not isinstance(point, dict):
            return False
        if not _point_has_valid_title(point):
            return False
        if not _point_has_valid_description(point):
            return False
        if not _point_has_valid_weight(point):
            return False

    return True


def _point_has_valid_title(point: Dict[str, Any]) -> bool:
    title = point.get("title") or point.get("pain")
    return isinstance(title, str) and len(title.strip()) > MIN_TITLE_CHARS


def _point_has_valid_description(point: Dict[str, Any]) -> bool:
    description = point.get("description") or point.get("solution")
    return isinstance(description, str) and len(description.strip()) > MIN_DESCRIPTION_CHARS


def _point_has_valid_weight(point: Dict[str, Any]) -> bool:
    """Current schema uses a 0-10 `score`; the legacy one used `severity`."""
    score = point.get("score")
    if isinstance(score, bool):
        return False
    if isinstance(score, (int, float)):
        return 0 <= score <= 10
    if isinstance(score, str):
        try:
            return 0 <= float(score.strip()) <= 10
        except ValueError:
            return False

    severity = point.get("severity")
    if isinstance(severity, bool):
        return False
    if isinstance(severity, (int, float)):
        return 1 <= severity <= 10
    if isinstance(severity, str):
        return severity.strip().lower() in {"high", "medium", "low"}

    return False


def _opportunity_valid(response: Dict[str, Any]) -> bool:
    opportunity = response.get("opportunity") or response.get("best_opportunity")
    return isinstance(opportunity, str) and len(opportunity.strip()) > MIN_OPPORTUNITY_CHARS


def _recommendation_valid(response: Dict[str, Any], pain_points: Any) -> bool:
    recommendation = response.get("build_recommendation")

    if isinstance(recommendation, dict):
        text = f"{recommendation.get('title') or ''} {recommendation.get('description') or ''}"
        if len(text.strip()) > MIN_RECOMMENDATION_CHARS:
            return True
    elif isinstance(recommendation, str) and len(recommendation.strip()) > MIN_RECOMMENDATION_CHARS:
        return True

    # Legacy shapes carried solutions instead of a single recommendation.
    suggested = response.get("suggested_solutions")
    if isinstance(suggested, list) and len(suggested) >= 2:
        return True

    if isinstance(pain_points, list):
        solutions = [
            point.get("solution")
            for point in pain_points
            if isinstance(point, dict)
        ]
        valid = [s for s in solutions if isinstance(s, str) and len(s.strip()) > MIN_RECOMMENDATION_CHARS]
        return len(valid) >= 2

    return False


def _contains_placeholder(value: Any) -> bool:
    for text in _iter_strings(value):
        lowered = text.lower()
        if any(token in lowered for token in PLACEHOLDER_TOKENS):
            return True
        if PLACEHOLDER_PATTERN.search(text):
            return True
    return False


def _iter_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)
