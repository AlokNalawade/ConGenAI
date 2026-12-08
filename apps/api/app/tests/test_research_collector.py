"""Local-only regression tests for curated quote collection."""

from unittest.mock import patch

import pytest

from app.services.research_collector import collect_quotes


@pytest.mark.asyncio
async def test_quote_collection_is_local_only_by_default():
    with patch("app.services.research_collector.httpx.AsyncClient") as client_cls:
        result = await collect_quotes("courage and discipline")

    assert result == []
    client_cls.assert_not_called()


@pytest.mark.asyncio
async def test_quote_collection_requires_explicit_live_network_opt_in():
    with patch("app.services.research_collector.httpx.AsyncClient") as client_cls:
        result = await collect_quotes("courage and discipline", allow_live_network=False)

    assert result == []
    client_cls.assert_not_called()


@pytest.mark.asyncio
async def test_grounded_fact_collection_is_local_only_by_default():
    with patch("app.services.research_collector.httpx.AsyncClient") as client_cls:
        result = await __import__(
            "app.services.research_collector", fromlist=["collect_grounded_facts"]
        ).collect_grounded_facts("Mughal Empire")

    assert result == []
    client_cls.assert_not_called()
