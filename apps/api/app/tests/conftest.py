import os
from unittest.mock import AsyncMock
import pytest

# Set testing environment variables before any test modules run
os.environ["TESTING"] = "1"
os.environ["DEV_MODE"] = "1"


@pytest.fixture(autouse=True)
def _stub_live_story_qa(monkeypatch):
    """Avoid unmocked live Ollama calls in Story/Visual QA during tests unless a test explicitly patches it."""
    monkeypatch.setattr("app.core.config.settings.ENABLE_VISUAL_QA", False)
    monkeypatch.setattr(
        "app.quality.evaluator._evaluate_story_quality",
        AsyncMock(return_value={"enabled": False, "score": 0.0, "feedback": [], "suggestions": []}),
    )
