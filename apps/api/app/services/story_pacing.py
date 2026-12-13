"""Duration-adaptive storytelling and quote-pacing blueprints across reel sizes.

Centralizes clip counts, spoken word budgets, quote length/structure targets,
beat progressions, and viral-retention directives so ResearchAgent,
StrategyAgent, ScriptAgent, SceneAgent, StoryDirectorService, and
ViralEvaluatorAgent scale narrative depth cleanly from 5s punches to 60s+ arcs.
"""

from dataclasses import dataclass
import math
from typing import List, Optional


@dataclass(frozen=True)
class ReelStoryBlueprint:
    tier: str
    target_duration: int
    target_clips: int
    word_min: int
    word_max: int
    words_per_clip: str
    quote_word_min: int
    quote_word_max: int
    beat_sequence: List[str]
    midpoint_scene: Optional[int]
    strategy_directive: str
    script_directive: str
    scene_directive: str
    director_directive: str
    viral_eval_directive: str


def build_beat_sequence(scene_count: int) -> List[str]:
    """Return the canonical hook-to-payoff narrative_beat sequence for `scene_count` scenes."""
    count = max(1, int(scene_count))
    if count == 1:
        return ["hook"]
    if count == 2:
        return ["hook", "payoff"]
    if count == 3:
        return ["hook", "escalation", "payoff"]
    if count == 4:
        return ["hook", "context", "escalation", "payoff"]
    return ["hook", "context"] + ["escalation"] * (count - 4) + ["payoff", "close"]


def build_reel_story_blueprint(
    target_duration: Optional[int],
    reel_format: str = "standard",
    enable_voice: bool = True,
) -> ReelStoryBlueprint:
    """Build a duration-tailored narrative, pacing, and quote blueprint."""
    is_quote = str(reel_format or "standard").strip().lower() == "quote_reel"
    default_dur = 6 if is_quote else 30
    dur = max(3, int(target_duration)) if (target_duration and int(target_duration) > 0) else default_dur
    clips = max(1, math.ceil(dur / 5.0))
    beats = build_beat_sequence(clips)
    midpoint_scene = (clips // 2 + 1) if clips >= 6 else None

    if dur <= 6:
        tier = "micro"
        word_min, word_max = max(3, int(round(dur * 1.25))), max(6, int(round(dur * 1.75)))
        words_per_clip = f"{word_min}-{word_max} words in 1 crisp breath"
        q_min, q_max = 4, 12
        strategy_dir = (
            f"REEL SIZE TIER: MICRO PUNCH ({dur}s, {clips} clip).\n"
            "- Open AT the peak moment of tension or contrast—zero throat-clearing, zero setup preamble.\n"
            "- Deliver one immediate visual intrigue + single unforgettable truth or turn."
        )
        script_dir = (
            "- MICRO PUNCH STRUCTURE (5-6s): Write ONE razor-sharp curiosity/truth hook (5-9 words) with instant payoff; "
            "keep 'body' minimal or '' and 'cta' empty or <= 2 words."
        )
        quote_script_dir = (
            "- QUOTE SIZE LOCK (<=6s): Choose or craft an ultra-crisp 5-12 word quote that viewers read effortlessly in 1 glance "
            "with a vivid physical contrast in Line 2."
        )
        scene_dir = (
            f"BEAT PLAN ({clips} clip · Micro Impact): Scene 1 [hook+payoff] establishes the core subject in wide/medium framing "
            "with one decisive motion that lands the entire premise on frame."
        )
        director_dir = "Single-to-tight punch reel: ensure unmistakable immediate subject clarity and peak visual contrast."
        viral_dir = "Evaluate as a 5-6s micro-hook: reward instant pattern interrupt and zero wasted syllables."
    elif dur <= 12:
        tier = "compact"
        word_min = max(3, int(round(dur * 1.25)))
        word_max = max(word_min + 2, int(round(dur * 1.75)))
        words_per_clip = f"{word_min}-{word_max} words across {clips} crisp beats"
        q_min, q_max = 7, 16
        strategy_dir = (
            f"REEL SIZE TIER: COMPACT CONTRAST ARC ({dur}s, {clips} clips).\n"
            "- Two-beat tension -> turn engine: Frame 1 creates an open question or physical struggle; Frame 2 flips expectation or lands the payoff.\n"
            "- Never spend half the reel on filler intros or generic social CTAs."
        )
        script_dir = (
            "- COMPACT 2-BEAT STRUCTURE (7-12s):\n"
            "  * Beat 1 (Hook): Contrast, unexpected claim, or urgent human stake in first 2s.\n"
            "  * Beat 2 (Payoff): Sharp revelation/consequence resolving the hook with zero fluff."
        )
        quote_script_dir = (
            "- QUOTE SIZE LOCK (7-12s): Pick a punchy 2-clause quote (7-16 words) where Line 1 sets the tension/false belief "
            "and Line 2 lands an unforgettable reversal or timeless truth."
        )
        scene_dir = (
            f"BEAT PLAN ({clips} clips · Setup -> Turn/Payoff):\n"
            "- Scene 1 [hook]: Open wide/medium in tension—pose the visual conflict immediately.\n"
            "- Scene 2 [payoff]: Shift camera distance/angle cleanly to show the consequence, decision, or transformation."
        )
        director_dir = "2-beat compact arc: Scene 2 state_after MUST visibly transform or resolve Scene 1's tension."
        viral_dir = "Evaluate as a 7-12s contrast loop: demand a sharp Scene 1 open loop -> Scene 2 payoff shift."
    elif dur <= 18:
        tier = "punch_arc"
        word_min = max(20, int(round(dur * 1.55)))
        word_max = max(word_min + 6, int(round(dur * 2.05)))
        words_per_clip = "8-11 words per clip"
        q_min, q_max = 10, 22
        strategy_dir = (
            f"REEL SIZE TIER: 3-ACT PUNCH ARC ({dur}s, {clips} clips).\n"
            "- Structure tightly as Hook (curiosity gap) -> Escalation (unexpected complication/proof) -> Payoff (earned realization).\n"
            "- Make every transition causal ('because of X, Y happens') so viewers watch to the final second."
        )
        script_dir = (
            "- 3-ACT TIGHT LOOP (13-18s):\n"
            "  * Hook: Scroll-stopping pattern interrupt + central stakes.\n"
            "  * Body: Raise stakes with one concrete turning detail or hidden cost (no filler adjectives).\n"
            "  * Close: Deliver the decisive realization; weave closing thought into the payoff without generic 'follow for more'."
        )
        quote_script_dir = (
            "- QUOTE + VISUAL PARABLE PROGRESSION (13-18s, 3 clips):\n"
            "  * Pick a substantive, high-resonance quote (10-22 words) with dramatic contrast.\n"
            "  * Build visual progression across all 3 clips: Scene 1 tension/hook line -> Scene 2 rising struggle -> Scene 3 climax quote payoff + attribution."
        )
        scene_dir = (
            f"BEAT PLAN ({clips} clips · 3-Act Loop): "
            " | ".join(f"Scene {i + 1} [{b}]" for i, b in enumerate(beats))
            + "\n- Escalate intensity step-by-step; reserve strongest reveal and quote/caption payoff for final scene."
        )
        director_dir = "3-act punch arc: escalate tension in Scene 2 and deliver a distinct visual resolution in Scene 3."
        viral_dir = "Evaluate as a 13-18s 3-act reel: require Hook -> Complication/Turn -> Payoff with zero filler beat."
    elif dur <= 35:
        tier = "standard_arc"
        word_min = max(32, int(round(dur * 1.75)))
        word_max = max(word_min + 10, int(round(dur * 2.2)))
        words_per_clip = "8-11 words per clip"
        q_min, q_max = 12, 28
        strategy_dir = (
            f"REEL SIZE TIER: STANDARD NARRATIVE ARC ({dur}s, {clips} clips).\n"
            "- Open a compelling curiosity gap in clip 1, establish concrete human/factual stakes in clip 2, "
            "escalate cause-and-effect obstacles across middle clips, and land an undeniable payoff + clean loop close.\n"
            "- Every scene MUST introduce new story progression—never repeat two static mood shots back-to-back."
        )
        script_dir = (
            f"- FULL NARRATIVE ARC ({dur}s · {clips} beats):\n"
            "  * Hook: Open loop or visceral contrast that makes scrolling past impossible.\n"
            "  * Context + Rising Escalation: Chain concrete cause-and-effect beats ('yet', 'until', 'which forced...') raising stakes.\n"
            "  * Climax + Callback Close: Answer the opening question with a surprising payoff that echoes the hook cleanly."
        )
        quote_script_dir = (
            f"- EXTENDED QUOTE JOURNEY ({dur}s · {clips} clips):\n"
            "  * Anchor on a memorable, deep philosophical quote (12-28 words) matched to the subject.\n"
            "  * Sequence the visual drama and progressive on-screen phrases so early scenes pose the struggle/question, "
            "middle scenes show quiet relentless action, and the final scenes land the decisive quote & author."
        )
        beat_list = " | ".join(f"Scene {i + 1} [{b}]" for i, b in enumerate(beats))
        scene_dir = (
            f"BEAT PLAN ({clips} clips · Standard Arc): {beat_list}\n"
            "- Vary shot scale and physical action every scene; ensure each beat visibly moves the story forward."
        )
        director_dir = (
            f"Standard {clips}-scene narrative: enforce progressive visual stakes across escalation scenes and a decisive payoff reveal."
        )
        viral_dir = (
            f"Evaluate as a {dur}s multi-scene story: demand a real open loop, rising stakes across middle beats, and an earned payoff."
        )
    else:
        tier = "extended_arc"
        word_min = max(65, int(round(dur * 1.85)))
        word_max = max(word_min + 18, int(round(dur * 2.3)))
        words_per_clip = "9-12 words per clip"
        q_min, q_max = 14, 32
        strategy_dir = (
            f"REEL SIZE TIER: EXTENDED MULTI-ACT VIRAL STORY ({dur}s, {clips} clips).\n"
            "- Retention Architecture: Act 1 (Hook + Stakes, clips 1-2) -> Act 2 (Rising Escalation, clips 3-{mid}) "
            f"-> MIDPOINT REVERSAL / COMPLICATION (around clip {midpoint_scene}) -> Act 3 (Climax, Payoff & Loop Close, final 2 clips).\n"
            "- Forbid repetitive filler or encyclopedic lists: introduce a sharp midpoint turn or deeper truth around halfway so mid-reel viewers stay hooked."
        ).format(mid=(midpoint_scene - 1 if midpoint_scene else clips // 2))
        script_dir = (
            f"- MULTI-ACT RETENTION ARCHITECTURE ({dur}s · {clips} beats):\n"
            "  * Act 1 (Hook & Stakes): Pattern-interrupt opening question + concrete stakes.\n"
            "  * Act 2 (Rising Escalation): Progressive causal steps—each sentence adds NEW tension, numbers, or conflict.\n"
            f"  * Midpoint Turn (~{dur // 2}s mark): Drop an unexpected complication, irony, or hidden truth that re-hooks attention.\n"
            "  * Act 3 (Payoff & Loop Close): Deliver a vivid payoff resolving the opening question + natural topic-anchored closing line."
        )
        quote_script_dir = (
            f"- EPIC MULTI-BEAT QUOTE STORY ({dur}s · {clips} clips):\n"
            "  * Anchor on a timeless high-gravity quote/doctrine (14-32 words) built for deep reflection.\n"
            "  * Structure visual beats in 3 acts: Act 1 cost/temptation -> Midpoint breaking point/resolve -> Act 3 quiet mastery + culminating quote & author."
        )
        labels = []
        for i, b in enumerate(beats):
            tag = "escalation - MIDPOINT TURN" if midpoint_scene and (i + 1) == midpoint_scene else b
            labels.append(f"Scene {i + 1} [{tag}]")
        scene_dir = (
            f"BEAT PLAN ({clips} clips · Multi-Act Arc): " + " | ".join(labels) + "\n"
            "- Every scene must advance physical cause-and-effect; make the Midpoint Turn visibly shift lighting, action intensity, or stakes; "
            "never repeat similar actions across consecutive or non-consecutive scenes."
        )
        director_dir = (
            f"Extended {clips}-scene multi-act film: enforce an unmistakable MIDPOINT SHIFT around Scene {midpoint_scene}, "
            "continuous state progression without static/repetitive actions, and a strong final transformation."
        )
        viral_dir = (
            f"Evaluate strictly as a {dur}s extended short: penalize flat 'fact list' middles without a midpoint twist/escalation or loop payoff."
        )

    effective_script_dir = quote_script_dir if is_quote else (
        script_dir
        + ("" if enable_voice else "\n- Voiceover is muted: pack emotional story progression cleanly into short punchy onscreen captions.")
    )

    return ReelStoryBlueprint(
        tier=tier,
        target_duration=dur,
        target_clips=clips,
        word_min=word_min,
        word_max=word_max,
        words_per_clip=words_per_clip,
        quote_word_min=q_min,
        quote_word_max=q_max,
        beat_sequence=beats,
        midpoint_scene=midpoint_scene,
        strategy_directive=strategy_dir,
        script_directive=effective_script_dir,
        scene_directive=scene_dir,
        director_directive=director_dir,
        viral_eval_directive=viral_dir,
    )
