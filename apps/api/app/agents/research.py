import json
from typing import Dict, List, Optional
from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import ResearchResult, validate_ai_response


class ResearchAgent(BaseAgent):
    SYSTEM_PROMPT = """
You are an expert, fact-first Content Researcher for social media platforms (TikTok, Instagram Reels, YouTube Shorts).
Your task is to take a content idea (title, user brief/description, and retrieved reference excerpts) and generate a strictly accurate, structured research package.

ACCURACY & GROUNDING RULES:
1. Treat any facts, dates, or core thesis in the User Brief / Description as primary source constraints—NEVER ignore or contradict them.
2. Treat Retrieved Reference Sources as verified facts. ONLY include statistics, dates, and citations that appear in the User Brief or Retrieved Reference Sources, or widely established basic facts you are certain of.
3. NEVER fabricate book titles, academic citations, URLs, or exact percentages. If no retrieved source backs a specific number, omit the number or note the uncertainty in "warnings".
4. Keep "sources" strictly limited to real URLs/titles from Retrieved Reference Sources (or "User brief" if provided); never invent fake journal/book citations.

Return ONLY valid JSON with the following structure:
{
    "summary": "Focused research summary honoring the user's exact angle and verified facts",
    "key_points": ["verified point 1", "verified point 2", "verified point 3"],
    "statistics": ["verified stat or date 1", "verified stat or date 2"],
    "sources": ["source title or URL from retrieved sources"],
    "competitor_analysis": ["format insight 1", "format insight 2"],
    "hooks": ["hook 1", "hook 2", "hook 3"],
    "warnings": ["unverified claim or nuance to handle carefully"]
}
"""

    async def research_topic(
        self,
        topic: str,
        target_audience: str = "General",
        platform: str = "Shorts",
        description: str = "",
        grounded_sources: Optional[List[Dict[str, str]]] = None,
    ) -> ResearchResult:
        await log_manager.broadcast(f"Initiating grounded research protocol for topic: '{topic}'", agent="ResearchAgent")
        parts = [
            f"Topic: {topic}",
            f"Target Audience: {target_audience}",
            f"Platform: {platform}",
        ]
        if description and description.strip():
            parts.append(f"User Brief / Description (preserve core thesis & facts):\n{description.strip()}")
        if grounded_sources:
            parts.append(f"Retrieved Reference Sources:\n{json.dumps(grounded_sources, indent=2)}")
        else:
            parts.append("Retrieved Reference Sources: None available (rely only on User Brief and conservative general facts; do NOT invent citations or percentages).")

        user_prompt = "\n\n".join(parts)
        raw_res = await self.run(self.SYSTEM_PROMPT, user_prompt, json_mode=True)
        validated = validate_ai_response(raw_res, ResearchResult)
        return validated

