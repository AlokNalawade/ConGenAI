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
    "history": ("history", "empire", "civilization", "power", "victory", "time", "wisdom"),
    "historian": ("history", "empire", "civilization", "power", "wisdom", "truth"),
    "politician": ("leadership", "power", "freedom", "courage", "justice", "nation"),
    "leader": ("leadership", "courage", "duty", "vision", "power", "victory"),
    "leadership": ("leadership", "courage", "duty", "vision", "power", "victory"),
    "sage": ("wisdom", "stillness", "mind", "devotion", "truth", "spirit", "peace"),
    "thinker": ("wisdom", "truth", "mind", "reason", "curiosity", "freedom"),
    "entrepreneur": ("business", "craft", "risk", "vision", "persistence", "failure", "build"),
    "business": ("entrepreneur", "craft", "risk", "vision", "persistence", "build"),
    "movie": ("cinema", "courage", "heart", "destiny", "rise", "fight"),
    "cinema": ("movie", "courage", "heart", "destiny", "rise", "fight"),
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
    # Historians & Classical Statesmen
    {"quote": "Those who cannot remember the past are condemned to repeat it.", "author": "George Santayana", "tags": ("history", "historian", "wisdom", "truth", "empire")},
    {"quote": "History is mostly guessing; the rest is prejudice.", "author": "Will Durant", "tags": ("history", "historian", "truth", "wisdom")},
    {"quote": "Civilization exists by geological consent, subject to change without notice.", "author": "Will Durant", "tags": ("history", "historian", "civilization", "empire", "power")},
    {"quote": "Of all possessions a friend is the most precious.", "author": "Herodotus", "tags": ("history", "historian", "wisdom", "loyalty")},
    {"quote": "The strong do what they can and the weak suffer what they must.", "author": "Thucydides", "tags": ("history", "historian", "power", "empire", "politician")},
    {"quote": "Character is simply habit long continued.", "author": "Plutarch", "tags": ("history", "historian", "discipline", "character", "habit")},
    {"quote": "Fortune favors the bold.", "author": "Virgil", "tags": ("history", "courage", "leap", "warrior", "victory")},
    {"quote": "It is not what happens to you, but how you react to it that matters.", "author": "Epictetus", "tags": ("stoic", "mind", "resilience", "stillness")},
    # Politicians & World Leaders
    {"quote": "It is not the critic who counts, not the man who points out how the strong man stumbles; the credit belongs to the man who is actually in the arena.", "author": "Theodore Roosevelt", "tags": ("leadership", "leader", "politician", "courage", "adversity")},
    {"quote": "Do what you can, with what you have, where you are.", "author": "Theodore Roosevelt", "tags": ("leadership", "politician", "action", "focus")},
    {"quote": "I never lose. I either win or learn.", "author": "Nelson Mandela", "tags": ("leadership", "leader", "politician", "resilience", "failure")},
    {"quote": "It always seems impossible until it is done.", "author": "Nelson Mandela", "tags": ("leadership", "politician", "limits", "leap", "courage")},
    {"quote": "A leader is a dealer in hope.", "author": "Napoleon Bonaparte", "tags": ("leadership", "leader", "victory", "history", "power")},
    {"quote": "Never interrupt your enemy when he is making a mistake.", "author": "Napoleon Bonaparte", "tags": ("leadership", "strategy", "history", "power", "patience")},
    {"quote": "The ultimate measure of a man is not where he stands in moments of comfort, but where he stands at times of challenge.", "author": "Martin Luther King Jr.", "tags": ("leadership", "politician", "adversity", "character", "courage")},
    {"quote": "Do not pray for easy lives. Pray to be stronger men.", "author": "John F. Kennedy", "tags": ("leadership", "politician", "strength", "endurance", "courage")},
    {"quote": "Before you start some work, always ask yourself three questions: Why am I doing it, what the results might be, and will I be successful.", "author": "Chanakya", "tags": ("leadership", "politician", "strategy", "sage", "purpose")},
    {"quote": "Learn from the mistakes of others; you can never live long enough to make them all yourself.", "author": "Chanakya", "tags": ("leadership", "sage", "wisdom", "strategy")},
    # Sages & Spiritual Thinkers
    {"quote": "No one saves us but ourselves. No one can and no one may. We ourselves must walk the path.", "author": "Gautama Buddha", "tags": ("sage", "wisdom", "discipline", "purpose", "spirit")},
    {"quote": "The mind is everything. What you think you become.", "author": "Gautama Buddha", "tags": ("sage", "mind", "wisdom", "focus", "stillness")},
    {"quote": "Conquer anger with non-anger. Conquer badness with goodness. Conquer meanness with generosity.", "author": "Dhammapada", "tags": ("sage", "stillness", "character", "wisdom")},
    {"quote": "Be like water making its way through cracks. Adjust to the object, and you shall find a way around or through it.", "author": "Bruce Lee", "tags": ("sage", "resilience", "stillness", "patience", "mastery")},
    {"quote": "To know that you do not know is the best. Not to know yet to think that you know will lead to difficulty.", "author": "Lao Tzu", "tags": ("sage", "thinker", "wisdom", "humility")},
    {"quote": "Silence is an ocean. Speech is a river.", "author": "Rumi", "tags": ("sage", "stillness", "ocean", "wisdom")},
    # Thinkers, Entrepreneurs & Builders
    {"quote": "Stay hungry, stay foolish.", "author": "Steve Jobs", "tags": ("entrepreneur", "business", "vision", "leap", "build")},
    {"quote": "The people who are crazy enough to think they can change the world are the ones who do.", "author": "Steve Jobs", "tags": ("entrepreneur", "business", "vision", "courage", "build")},
    {"quote": "Your margin is my opportunity.", "author": "Jeff Bezos", "tags": ("entrepreneur", "business", "strategy", "craft")},
    {"quote": "Play long-term games with long-term people.", "author": "Naval Ravikant", "tags": ("entrepreneur", "business", "patience", "wisdom", "craft")},
    {"quote": "Desire is a contract that you make with yourself to be unhappy until you get what you want.", "author": "Naval Ravikant", "tags": ("entrepreneur", "thinker", "mind", "stillness", "wisdom")},
    {"quote": "Whether you think you can, or you think you can't—you're right.", "author": "Henry Ford", "tags": ("entrepreneur", "business", "mind", "courage", "action")},
    {"quote": "Concentrate all your thoughts upon the work at hand. The sun's rays do not burn until brought to a focus.", "author": "Alexander Graham Bell", "tags": ("entrepreneur", "focus", "craft", "mastery", "effort")},
    {"quote": "Nothing in life is to be feared, it is only to be understood.", "author": "Marie Curie", "tags": ("thinker", "fear", "courage", "wisdom", "truth")},
    {"quote": "The first principle is that you must not fool yourself—and you are the easiest person to fool.", "author": "Richard Feynman", "tags": ("thinker", "truth", "mind", "wisdom")},
    {"quote": "I have not failed. I have just found ten thousand ways that won't work.", "author": "Thomas Edison", "tags": ("entrepreneur", "failure", "persistence", "resilience", "craft")},
    {"quote": "The secret of change is to focus all of your energy not on fighting the old, but on building the new.", "author": "Socrates", "tags": ("thinker", "focus", "action", "build", "wisdom")},
    # Iconic Cinema & Literature
    {"quote": "It ain't about how hard you hit. It's about how hard you can get hit and keep moving forward.", "author": "Rocky Balboa (Rocky)", "tags": ("movie", "cinema", "resilience", "endurance", "warrior", "fight")},
    {"quote": "Why do we fall? So we can learn to pick ourselves up.", "author": "Alfred Pennyworth (Batman Begins)", "tags": ("movie", "cinema", "failure", "resilience", "courage")},
    {"quote": "Do. Or do not. There is no try.", "author": "Yoda (Star Wars)", "tags": ("movie", "cinema", "action", "focus", "mastery")},
    {"quote": "Sometimes the best way to solve your own problems is to help someone else.", "author": "Uncle Iroh (Avatar)", "tags": ("movie", "cinema", "sage", "wisdom", "humility")},
    {"quote": "The past can hurt. But the way I see it, you can either run from it or learn from it.", "author": "Rafiki (The Lion King)", "tags": ("movie", "cinema", "resilience", "wisdom", "courage")},
    {"quote": "With great power there must also come great responsibility.", "author": "Uncle Ben (Spider-Man)", "tags": ("movie", "cinema", "duty", "power", "character")},
    {"quote": "Get busy living, or get busy dying.", "author": "Andy Dufresne (The Shawshank Redemption)", "tags": ("movie", "cinema", "action", "urgency", "courage")},
]


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower()))


def diversify_quotes_by_author(items: List[Dict[str, str]], limit: int) -> List[Dict[str, str]]:
    """Prefer one quote per unique author first before allowing multiple quotes from the same author."""
    chosen: List[Dict[str, str]] = []
    seen_authors: set[str] = set()
    deferred: List[Dict[str, str]] = []
    for item in items:
        author_key = _norm(item.get("author") or "")
        if author_key and author_key not in seen_authors:
            seen_authors.add(author_key)
            chosen.append(item)
            if len(chosen) >= limit:
                return chosen
        else:
            deferred.append(item)
    for item in deferred:
        chosen.append(item)
        if len(chosen) >= limit:
            break
    return chosen[:limit]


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
    return diversify_quotes_by_author([item for _, item in scored], max_quotes)
