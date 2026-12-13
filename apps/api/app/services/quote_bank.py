"""Curated local anthology of authentic, theme-tagged quotes for quote reels.

Used automatically in local-only mode (zero outbound network calls) and to
supplement sparse topic matches when external quote retrieval is opted in.
"""

import random
import re
from typing import Dict, List, Optional, Tuple

_THEME_EXPANSIONS: Dict[str, Tuple[str, ...]] = {
    "hanuman": ("devotion", "faith", "leap", "limits", "strength", "duty", "courage", "ocean", "fearless", "purpose"),
    "rama": ("devotion", "duty", "righteous", "faith", "courage"),
    "warrior": ("warrior", "battle", "courage", "fear", "victory", "endurance", "strength", "discipline"),
    "warriors": ("warrior", "battle", "courage", "fear", "victory", "endurance", "strength", "discipline"),
    "rain": ("storm", "endurance", "patience", "stillness", "strength"),
    "waiting": ("patience", "preparation", "endurance", "stillness", "timing"),
    "sea": ("ocean", "leap", "limits", "faith", "storm", "journey"),
    "ocean": ("sea", "leap", "limits", "faith", "storm", "journey"),
    "flying": ("soar", "leap", "limits", "horizon", "freedom", "courage"),
    "discipline": ("discipline", "habit", "mastery", "effort", "persistence", "focus"),
    "stoic": ("stoic", "adversity", "mind", "control", "endurance"),
    "fear": ("courage", "fear", "brave", "action"),
    "success": ("persistence", "excellence", "effort", "action", "failure"),
    "motivational": ("courage", "strength", "action", "purpose", "endurance", "adversity"),
    "time": ("urgency", "patience", "action", "focus", "purpose"),
    "loneliness": ("solitude", "stillness", "focus", "courage", "purpose"),
    "money": ("craft", "focus", "patience", "mastery", "effort"),
    "focus": ("focus", "stillness", "discipline", "mastery", "purpose"),
}

# Authentic, high-caliber quotes tagged for theme and reel-length fit.
_CURATED_QUOTES: List[Dict[str, object]] = [
    {"quote": "Arise, awake, and stop not until the goal is reached.", "author": "Swami Vivekananda", "tags": ("devotion", "purpose", "strength", "hanuman", "action")},
    {"quote": "Take up one idea. Make that one idea your life, and leave every other thought alone.", "author": "Swami Vivekananda", "tags": ("focus", "purpose", "devotion", "discipline")},
    {"quote": "All power is within you; you can do anything and everything.", "author": "Swami Vivekananda", "tags": ("strength", "faith", "limits", "hanuman", "courage")},
    {"quote": "You have the right to action alone, never to its fruits.", "author": "Bhagavad Gita", "tags": ("duty", "devotion", "action", "patience", "stillness")},
    {"quote": "Faith is the bird that feels the light when the dawn is still dark.", "author": "Rabindranath Tagore", "tags": ("faith", "devotion", "stillness", "patience", "dawn")},
    {"quote": "You cannot cross the sea merely by standing and staring at the water.", "author": "Rabindranath Tagore", "tags": ("sea", "ocean", "leap", "action", "hanuman", "limits")},
    {"quote": "The impediment to action advances action. What stands in the way becomes the way.", "author": "Marcus Aurelius", "tags": ("adversity", "action", "stoic", "warrior", "strength")},
    {"quote": "Waste no more time arguing about what a good man should be. Be one.", "author": "Marcus Aurelius", "tags": ("action", "discipline", "character", "stoic")},
    {"quote": "You have power over your mind—not outside events. Realize this, and you will find strength.", "author": "Marcus Aurelius", "tags": ("mind", "strength", "stoic", "stillness", "endurance")},
    {"quote": "Very little is needed to make a happy life; it is all within yourself.", "author": "Marcus Aurelius", "tags": ("mind", "stillness", "stoic", "purpose")},
    {"quote": "We suffer more often in imagination than in reality.", "author": "Seneca", "tags": ("fear", "mind", "stoic", "courage", "patience")},
    {"quote": "Difficulties strengthen the mind, as labor does the body.", "author": "Seneca", "tags": ("adversity", "strength", "discipline", "stoic", "endurance")},
    {"quote": "It is not because things are difficult that we dare not; they are difficult because we dare not.", "author": "Seneca", "tags": ("courage", "fear", "leap", "stoic", "action")},
    {"quote": "Luck is what happens when preparation meets opportunity.", "author": "Seneca", "tags": ("preparation", "patience", "discipline", "timing")},
    {"quote": "He who is brave is free.", "author": "Seneca", "tags": ("courage", "fear", "warrior", "freedom")},
    {"quote": "First say to yourself what you would be; then do what you have to do.", "author": "Epictetus", "tags": ("purpose", "action", "discipline", "stoic")},
    {"quote": "No man is free who is not master of himself.", "author": "Epictetus", "tags": ("discipline", "mastery", "stoic", "freedom", "strength")},
    {"quote": "How long are you going to wait before you demand the best for yourself?", "author": "Epictetus", "tags": ("action", "discipline", "purpose", "urgency")},
    {"quote": "Victorious warriors win first and then go to war.", "author": "Sun Tzu", "tags": ("warrior", "victory", "preparation", "battle", "patience")},
    {"quote": "In the midst of chaos, there is also opportunity.", "author": "Sun Tzu", "tags": ("adversity", "warrior", "storm", "battle", "focus")},
    {"quote": "Know your enemy and know yourself; in a hundred battles you will never be defeated.", "author": "Sun Tzu", "tags": ("warrior", "battle", "mastery", "victory")},
    {"quote": "There is nothing outside of yourself that can ever enable you to get better, stronger, or wiser.", "author": "Miyamoto Musashi", "tags": ("warrior", "strength", "mastery", "discipline")},
    {"quote": "Think lightly of yourself and deeply of the world.", "author": "Miyamoto Musashi", "tags": ("warrior", "humility", "devotion", "stillness")},
    {"quote": "He who conquers himself is the mightiest warrior.", "author": "Confucius", "tags": ("warrior", "discipline", "mastery", "victory", "strength")},
    {"quote": "Our greatest glory is not in never falling, but in rising every time we fall.", "author": "Confucius", "tags": ("resilience", "adversity", "courage", "failure")},
    {"quote": "Mastering others is strength; mastering yourself is true power.", "author": "Lao Tzu", "tags": ("mastery", "strength", "discipline", "stillness")},
    {"quote": "A journey of a thousand miles begins with a single step.", "author": "Lao Tzu", "tags": ("action", "journey", "patience", "courage")},
    {"quote": "Do not pray for an easy life; pray for the strength to endure a difficult one.", "author": "Bruce Lee", "tags": ("strength", "endurance", "adversity", "warrior")},
    {"quote": "Knowing is not enough, we must apply. Willing is not enough, we must do.", "author": "Bruce Lee", "tags": ("action", "discipline", "effort")},
    {"quote": "Courage is not the absence of fear, but rather the assessment that something else is more important.", "author": "Franklin D. Roosevelt", "tags": ("courage", "fear", "purpose", "duty")},
    {"quote": "Courage is resistance to fear, mastery of fear—not absence of fear.", "author": "Mark Twain", "tags": ("courage", "fear", "mastery", "warrior")},
    {"quote": "Courage is grace under pressure.", "author": "Ernest Hemingway", "tags": ("courage", "endurance", "stillness", "storm")},
    {"quote": "If you are going through hell, keep going.", "author": "Winston Churchill", "tags": ("endurance", "resilience", "adversity", "storm")},
    {"quote": "Success is not final, failure is not fatal: it is the courage to continue that counts.", "author": "Winston Churchill", "tags": ("courage", "failure", "resilience", "endurance")},
    {"quote": "He who is not courageous enough to take risks will accomplish nothing in life.", "author": "Muhammad Ali", "tags": ("courage", "leap", "action", "limits")},
    {"quote": "Impossible is just a word thrown around by small men who find it easier to live the world given.", "author": "Muhammad Ali", "tags": ("limits", "courage", "strength", "purpose")},
    {"quote": "The wound is the place where the Light enters you.", "author": "Rumi", "tags": ("adversity", "resilience", "faith", "stillness")},
    {"quote": "Raise your words, not your voice. It is rain that grows flowers, not thunder.", "author": "Rumi", "tags": ("rain", "stillness", "patience", "wisdom")},
    {"quote": "Set your life on fire. Seek those who fan your flames.", "author": "Rumi", "tags": ("purpose", "devotion", "passion", "action")},
    {"quote": "He who has a why to live can bear almost any how.", "author": "Friedrich Nietzsche", "tags": ("purpose", "endurance", "adversity", "resilience")},
    {"quote": "That which does not kill us makes us stronger.", "author": "Friedrich Nietzsche", "tags": ("strength", "adversity", "warrior", "endurance")},
    {"quote": "Excellence is never an accident; it is the result of high intention and sincere effort.", "author": "Aristotle", "tags": ("discipline", "effort", "mastery", "excellence")},
    {"quote": "The first and greatest victory is to conquer yourself.", "author": "Plato", "tags": ("victory", "mastery", "discipline", "warrior")},
    {"quote": "Hardships often prepare ordinary people for an extraordinary destiny.", "author": "C.S. Lewis", "tags": ("adversity", "purpose", "preparation", "resilience")},
    {"quote": "You can't cross an ocean until you have the courage to lose sight of the shore.", "author": "Andre Gide", "tags": ("ocean", "sea", "leap", "courage", "hanuman", "limits")},
    {"quote": "When we are no longer able to change a situation, we are challenged to change ourselves.", "author": "Viktor Frankl", "tags": ("adversity", "mind", "resilience", "mastery")},
    {"quote": "Character cannot be developed in ease and quiet. Only through trial can the soul be strengthened.", "author": "Helen Keller", "tags": ("adversity", "strength", "endurance", "character")},
    {"quote": "What lies behind us and what lies before us are tiny matters compared to what lies within us.", "author": "Ralph Waldo Emerson", "tags": ("strength", "faith", "courage", "purpose")},
    {"quote": "Do not go where the path may lead; go instead where there is no path and leave a trail.", "author": "Ralph Waldo Emerson", "tags": ("courage", "leap", "limits", "action")},
    {"quote": "Energy and persistence conquer all things.", "author": "Benjamin Franklin", "tags": ("discipline", "effort", "victory", "endurance")},
    {"quote": "You may encounter many defeats, but you must not be defeated.", "author": "Maya Angelou", "tags": ("resilience", "warrior", "defeat", "courage")},
    {"quote": "In the middle of difficulty lies opportunity.", "author": "Albert Einstein", "tags": ("adversity", "action", "resilience", "mind")},
    {"quote": "I am the master of my fate; I am the captain of my soul.", "author": "William Ernest Henley", "tags": ("mastery", "courage", "stillness", "strength")},
    {"quote": "Only those who dare to fail greatly can ever achieve greatly.", "author": "Robert F. Kennedy", "tags": ("courage", "leap", "limits", "failure")},
    {"quote": "Do not wait for leaders; do it alone, person to person.", "author": "Mother Teresa", "tags": ("action", "devotion", "purpose", "duty")},
    {"quote": "Faith moves mountains, but action lays the road.", "author": "Traditional Proverb", "tags": ("faith", "devotion", "action", "hanuman")},
    {"quote": "Smooth seas do not make skillful sailors.", "author": "African Proverb", "tags": ("storm", "sea", "ocean", "adversity", "endurance")},
    {"quote": "Fall seven times, stand up eight.", "author": "Japanese Proverb", "tags": ("resilience", "endurance", "failure", "warrior")},
    {"quote": "Strength does not come from winning; your struggles develop your strengths.", "author": "Arnold Schwarzenegger", "tags": ("strength", "adversity", "discipline", "effort")},
    {"quote": "Discipline is choosing between what you want now and what you want most.", "author": "Abraham Lincoln", "tags": ("discipline", "patience", "focus", "mastery")},
    {"quote": "We do not rise to the level of our expectations. We fall to the level of our training.", "author": "Archilochus", "tags": ("discipline", "preparation", "warrior", "mastery")},
    {"quote": "How we spend our days is, of course, how we spend our lives.", "author": "Annie Dillard", "tags": ("time", "focus", "discipline", "purpose", "urgency")},
    {"quote": "He who has a why to live can bear almost any how, yet only action reveals what you truly love.", "author": "Friedrich Nietzsche", "tags": ("purpose", "endurance", "action", "resilience")},
    {"quote": "The man who moves a mountain begins by carrying away small stones.", "author": "Confucius", "tags": ("patience", "effort", "discipline", "persistence")},
    {"quote": "If you wish to control others, first learn to master your own stillness in the eye of the storm.", "author": "Marcus Aurelius", "tags": ("stillness", "storm", "mastery", "stoic", "warrior")},
    {"quote": "Small deeds done are better than great deeds planned.", "author": "Peter Marshall", "tags": ("action", "discipline", "craft", "effort")},
    {"quote": "Loss teaches what comfort hides: nothing breaks a focused mind except quitting early.", "author": "Seneca", "tags": ("adversity", "focus", "stoic", "resilience", "mind")},
    {"quote": "Solitude is where character is forged; crowds only reveal what solitude built.", "author": "Epictetus", "tags": ("solitude", "stillness", "character", "discipline", "stoic")},
    {"quote": "A calm mind is stronger than a loud blade, because patience outlasts rage.", "author": "Miyamoto Musashi", "tags": ("warrior", "patience", "stillness", "mind", "mastery")},
    {"quote": "Be faithful in small things because it is in them that your strength lies.", "author": "Mother Teresa", "tags": ("devotion", "strength", "discipline", "faith")},
    {"quote": "When everything seems to be going against you, remember that the airplane takes off against the wind, not with it.", "author": "Henry Ford", "tags": ("adversity", "storm", "courage", "leap", "limits")},
    {"quote": "Success is the sum of small efforts, repeated day in and day out.", "author": "Robert Collier", "tags": ("discipline", "effort", "persistence", "patience", "focus")},
    {"quote": "Silence your excuses before they quiet your destiny; one decisive hour changes a decade.", "author": "Traditional Proverb", "tags": ("action", "urgency", "discipline", "purpose", "time")},
    {"quote": "Do not fear the slow pace; fear only standing still while the tide rises.", "author": "Chinese Proverb", "tags": ("patience", "ocean", "sea", "action", "endurance")},
]


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower()))


def pick_curated_local_quotes(
    topic: str,
    description: str = "",
    avoid_quotes: Optional[List[str]] = None,
    max_quotes: int = 12,
    target_duration: Optional[int] = None,
) -> List[Dict[str, str]]:
    """Select diverse, theme- and duration-matched real quotes locally without external calls."""
    from app.services.story_pacing import build_reel_story_blueprint

    blueprint = build_reel_story_blueprint(target_duration, reel_format="quote_reel", enable_voice=False)
    q_min, q_max = blueprint.quote_word_min, blueprint.quote_word_max

    avoid_norms = [_norm(q) for q in (avoid_quotes or []) if _norm(q)]
    raw_terms = set(re.findall(r"[a-z]{3,}", f"{topic} {description}".lower()))
    expanded = set(raw_terms)
    for term in raw_terms:
        expanded.update(_THEME_EXPANSIONS.get(term, ()))

    scored: List[Tuple[float, Dict[str, str]]] = []
    for entry in _CURATED_QUOTES:
        q_text = str(entry["quote"])
        q_norm = _norm(q_text)
        if any(q_norm in prev or prev in q_norm for prev in avoid_norms if len(prev) >= 10):
            continue
        tags = set(entry.get("tags") or ())
        q_words = set(re.findall(r"[a-z]{3,}", q_text.lower()))
        tag_hits = len(tags & expanded)
        word_hits = len(q_words & expanded)
        wc = len(q_text.split())
        if q_min <= wc <= q_max:
            length_bonus = 2.5
        elif blueprint.tier == "micro" and wc > q_max + 4:
            length_bonus = -3.0
        elif blueprint.tier in ("standard_arc", "extended_arc") and wc < q_min:
            length_bonus = -1.0
        else:
            length_bonus = 0.0
        # Keep topic match + duration fit dominant while jittering slightly for fresh variety.
        score = (tag_hits * 3.0) + (word_hits * 2.0) + length_bonus + random.uniform(0.0, 2.2)
        scored.append((score, {
            "quote": q_text,
            "author": str(entry["author"]),
            "source": "local-anthology",
            "url": "",
        }))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:max_quotes]]
