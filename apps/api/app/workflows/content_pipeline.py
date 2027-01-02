import os
import re
import uuid
import inspect
import logging
import asyncio
from typing import Optional, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import update

from app.workflows.workflow_state import WorkflowState, update_workflow_state
from app.workflows.workflow_context import WorkflowContext
from app.workflows.retry import retry_async
from app.workflows.cancellation import PipelineCancelledError, ensure_not_cancelled, is_cancelled_sync

from app.db.models import (
    Content as DBContent,
    ContentIdea as DBContentIdea,
    Channel as DBChannel,
    Research as DBResearch,
    Strategy as DBStrategy,
    Script as DBScript,
    Scene as DBScene,
    Asset as DBAsset,
    PipelineRun as DBPipelineRun
)

from app.models.ai_contracts import (
    ResearchResult,
    StrategyResult,
    ScriptResult,
    Scene,
    ScenePlan
)

from app.agents.research import ResearchAgent
from app.agents.strategy import StrategyAgent
from app.agents.script import ScriptAgent
from app.agents.scene import SceneAgent
from app.agents.image import ImageAgent
from app.agents.voice import VoiceAgent
from app.agents.video import VideoAgent
from app.quality.evaluator import QualityAgent
from app.core.config import settings
from app.core.logging import log_manager, asset_url_for_path
from app.core.agent_tracker import AgentTracker
from app.core.compute_config import compute_config, ResourceSemaphores
from app.core.model_manager import ModelManager
from app.core.model_router import ModelRouter
from app.services.higgsfield_service import HiggsfieldVideoService
from app.services.wan_service import DEFAULT_NEGATIVE_PROMPT, WanVideoService, sanitize_video_prompt

logger = logging.getLogger(__name__)


def _is_verbose_dev_logs() -> bool:
    """Only emit full prompts and stage payloads to the live terminal outside production."""
    from app.core.config import settings
    return (getattr(settings, "ENV", "development") or "development").lower() != "production"


def _format_bullets(items: Optional[list], empty_label: str = "(none)") -> str:
    if not items:
        return f"  {empty_label}"
    return "\n".join(f"  - {item}" for item in items)


def _select_scene_reference_images(reference_sheets: Optional[Dict[str, Any]], scene_text: str = "") -> list[str]:
    """Select active Hero/Villain/Environment reference sheet images for a scene."""
    if not isinstance(reference_sheets, dict) or not reference_sheets:
        return []
    text_low = (scene_text or "").lower()
    selected: list[str] = []

    def _valid_img(role: str) -> Optional[str]:
        entry = reference_sheets.get(role)
        if not isinstance(entry, dict):
            return None
        p = str(entry.get("image_path") or "").strip()
        return p if p and os.path.isfile(p) else None

    hero_img = _valid_img("hero")
    villain_img = _valid_img("villain")
    env_img = _valid_img("environment")

    villain_desc = str((reference_sheets.get("villain") or {}).get("description") or "").lower()
    villain_tokens = [w for w in re.findall(r"[a-z]{4,}", villain_desc)][:8]
    has_villain_cue = bool(
        villain_img
        and (
            any(k in text_low for k in ("villain", "enemy", "opponent", "rival", "demon", "monster", "boss", "clash", "duel", "attack"))
            or any(tok in text_low for tok in villain_tokens)
        )
    )
    villain_only = has_villain_cue and not any(k in text_low for k in ("hero", "protagonist", "knight", "warrior", "hanuman"))

    if hero_img and not villain_only:
        selected.append(hero_img)
    if has_villain_cue and villain_img:
        selected.append(villain_img)
    if env_img:
        selected.append(env_img)
    return selected

class ContentPipeline:
    async def _apply_background_music(self, ctx: WorkflowContext, video_path: str) -> str:
        """Apply an explicitly selected soundtrack stored inside local assets."""
        if (getattr(ctx, "audio_mode", "voice") or "voice").lower() != "music":
            return video_path
        raw_path = getattr(ctx, "background_music_path", None)
        if not raw_path:
            raise ValueError("Music mode requires metadata_json.background_music_path.")
        from app.core.config import settings
        from app.services.video_service import VideoService, probe_media_duration
        asset_root = os.path.realpath(settings.ASSETS_DIR)
        music_path = os.path.realpath(raw_path)
        try:
            inside_assets = os.path.commonpath([asset_root, music_path]) == asset_root
        except ValueError:
            inside_assets = False
        if not inside_assets:
            raise ValueError("Background music must be stored inside the local ConGenAI assets directory.")
        if not os.path.isfile(music_path) or os.path.getsize(music_path) <= 100:
            raise FileNotFoundError("Selected local background music file is missing or empty.")
        duration = probe_media_duration(video_path)
        service = VideoService()
        mixed_path = await asyncio.to_thread(service.mux_background_music, video_path, music_path, duration)
        await log_manager.broadcast(f"Applied local background music: {os.path.basename(music_path)}", agent="ContentPipeline")
        return mixed_path

    def __init__(
        self,
        model_manager: Optional[ModelManager] = None,
        model_router: Optional[ModelRouter] = None,
        semaphores: Optional[ResourceSemaphores] = None,
    ):
        self.quality_agent = QualityAgent()
        self.model_manager = model_manager or ModelManager.for_profile(compute_config.profile)
        self.model_router = model_router or ModelRouter.for_profile(compute_config.profile)
        self.semaphores = semaphores or compute_config.create_semaphores()

    async def _load_recent_quotes(self, db: AsyncSession, limit: int = 20) -> list[str]:
        """Load recent generated script quotes so new quote reels do not repeat prior lines."""
        try:
            q_res = await db.execute(
                select(DBScript.hook, DBScript.body)
                .order_by(DBScript.created_at.desc())
                .limit(limit)
            )
            recent: list[str] = []
            for q_hook, q_body in q_res.all():
                combined = " / ".join(p.strip() for p in (q_hook, q_body) if p and str(p).strip())
                if combined and combined not in recent:
                    recent.append(combined)
            return recent
        except Exception:
            return []

    async def _update_job_progress(
        self,
        db: AsyncSession,
        ctx: WorkflowContext,
        progress_percent: int,
        stage_detail: Optional[str] = None,
    ) -> None:
        """Persist live stage/scene progress on the active PipelineJobDB row without breaking mocks."""
        try:
            from app.db.models import PipelineJobDB
            pct = max(0, min(100, int(progress_percent)))
            values: Dict[str, object] = {"progress_percent": pct}
            if stage_detail:
                values["current_stage"] = stage_detail[:120]
            stmt = update(PipelineJobDB)
            if ctx.pipeline_run_id:
                stmt = stmt.where(PipelineJobDB.pipeline_run_id == ctx.pipeline_run_id)
            else:
                stmt = stmt.where(
                    PipelineJobDB.content_id == ctx.content_id,
                    PipelineJobDB.status.in_(["queued", "dispatching", "running", "resuming"]),
                )
            await db.execute(stmt.values(**values))
            if ctx.pipeline_run_id and stage_detail:
                await db.execute(
                    update(DBPipelineRun)
                    .where(DBPipelineRun.id == ctx.pipeline_run_id)
                    .values(current_stage=stage_detail[:120])
                )
            await db.commit()
        except Exception:
            pass

    def _make_wan_step_callback(
        self,
        ctx: WorkflowContext,
        pct_start: int,
        pct_end: int,
        label_prefix: str,
    ):
        """Return a throttled thread-safe callback that writes Wan denoising progress."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        state = {"in_flight": False, "last_pct": -1}

        async def _push(pct: int, detail: str) -> None:
            try:
                from app.db.database import AsyncSessionLocal
                async with AsyncSessionLocal() as progress_db:
                    await self._update_job_progress(progress_db, ctx, pct, detail)
            except Exception:
                pass
            finally:
                state["in_flight"] = False

        def _on_progress(step: int, total_steps: int) -> None:
            if state["in_flight"] or os.getenv("TESTING"):
                return
            ratio = max(0.0, min(1.0, float(step) / max(1, int(total_steps))))
            pct = pct_start + int(round(ratio * max(0, pct_end - pct_start)))
            if step != 1 and step < total_steps and (pct - state["last_pct"]) < 2:
                return
            state["last_pct"] = pct
            state["in_flight"] = True
            detail = f"{label_prefix} (step {step}/{total_steps})"

            def _schedule(p: int = pct, d: str = detail) -> None:
                asyncio.create_task(_push(p, d))

            try:
                loop.call_soon_threadsafe(_schedule)
            except Exception:
                state["in_flight"] = False

        return _on_progress

    async def hydrate_context(self, ctx: WorkflowContext, db: AsyncSession):
        """
        Hydrates WorkflowContext from existing database artifacts when resuming.
        Issue #3: Queries are scoped by pipeline_run_id first, with fallback to content_id-only.
        """
        run_id = ctx.pipeline_run_id

        # 1. Research
        if not ctx.research:
            db_research = await self._find_artifact(
                db, DBResearch, ctx.content_id, run_id, "completed"
            )
            if db_research:
                ctx.research = ResearchResult(
                    summary=db_research.summary or "",
                    key_points=db_research.key_points or [],
                    statistics=db_research.statistics or [],
                    sources=db_research.sources or [],
                    competitor_analysis=db_research.competitor_analysis or [],
                    hooks=db_research.hooks or [],
                    warnings=db_research.warnings or []
                )

        # 2. Strategy
        if not ctx.strategy:
            db_strategy = await self._find_artifact(
                db, DBStrategy, ctx.content_id, run_id, "completed"
            )
            if db_strategy:
                ctx.strategy = StrategyResult(
                    content_angle=db_strategy.content_angle or "Educational",
                    target_audience_analysis=db_strategy.target_audience_analysis or "General Audience",
                    hook_strategy=db_strategy.hook_strategy or "Curiosity Gap",
                    format_guidelines=db_strategy.format_guidelines or []
                )

        # 3. Script
        if not ctx.script:
            db_script = await self._find_artifact(
                db, DBScript, ctx.content_id, run_id, "completed"
            )
            if db_script:
                ctx.script = ScriptResult(
                    hook=db_script.hook or "",
                    body=db_script.body or "",
                    cta=db_script.cta or "Follow for more!",
                    estimated_duration=db_script.estimated_duration or 30,
                    word_count=db_script.word_count or 0
                )

        # 4. Scenes
        if not ctx.scene_plan:
            sc_res = await self._find_artifacts_list(
                db, DBScene, ctx.content_id, run_id, "completed",
                order_by=DBScene.scene_number
            )
            if sc_res:
                dna = ctx.strategy_dna if isinstance(ctx.strategy_dna, dict) else {}
                scene_meta = dna.get("scene_story_meta") if isinstance(dna.get("scene_story_meta"), dict) else {}
                default_beats = ["hook", "context", "escalation", "payoff", "close"]
                hydrated_scenes = []
                for idx, sc in enumerate(sc_res):
                    per_scene = scene_meta.get(str(sc.scene_number)) or scene_meta.get(sc.scene_number) or {}
                    beat = per_scene.get("narrative_beat") or (
                        default_beats[min(idx, len(default_beats) - 1)] if len(sc_res) >= 4 else None
                    )
                    if len(sc_res) >= 4 and idx == len(sc_res) - 1 and beat not in {"payoff", "close"}:
                        beat = "payoff"
                    anchor = per_scene.get("continuity_anchor") or (ctx.title or sc.visual_description or "")[:120]
                    hydrated_scenes.append(
                        Scene(
                            scene_number=sc.scene_number,
                            duration=sc.duration or 5.0,
                            narration=sc.narration or "",
                            visual_description=sc.visual_description or "",
                            visual_prompt=sc.visual_prompt or "",
                            onscreen_text=sc.onscreen_text,
                            transition=sc.transition or "none",
                            sound_effect=sc.sound_effect,
                            narrative_beat=beat,
                            continuity_anchor=anchor,
                        )
                    )
                restored_arc = (
                    dna.get("story_arc")
                    or (ctx.strategy.content_angle if ctx.strategy else None)
                    or ctx.title
                )
                ctx.scene_plan = ScenePlan(
                    story_arc=restored_arc,
                    scenes=hydrated_scenes,
                )
                try:
                    ctx.scene_plan.validate_story_structure()
                except ValueError:
                    pass

        # 5. Scene Assets (strictly scoped to this pipeline run)
        db_scenes = await self._find_artifacts_list(
            db, DBScene, ctx.content_id, run_id, "completed",
            order_by=DBScene.scene_number
        )

        if run_id:
            a_res = await db.execute(
                select(DBAsset).filter(
                    DBAsset.content_id == ctx.content_id,
                    DBAsset.pipeline_run_id == run_id,
                    DBAsset.status == "completed"
                )
            )
            db_assets = a_res.scalars().all()
        else:
            # Legacy fallback — only when content has no pipeline_run_id
            a_res = await db.execute(
                select(DBAsset).filter(
                    DBAsset.content_id == ctx.content_id,
                    DBAsset.status == "completed"
                )
            )
            db_assets = a_res.scalars().all()

        for sc in db_scenes:
            sc_num = sc.scene_number
            img_a = next((a for a in db_assets if a.scene_id == sc.id and a.asset_type == "image" and os.path.exists(a.path) and os.path.getsize(a.path) > 100), None)
            aud_a = next((a for a in db_assets if a.scene_id == sc.id and a.asset_type == "audio" and os.path.exists(a.path) and os.path.getsize(a.path) > 100), None)
            vid_a = next((a for a in db_assets if a.scene_id == sc.id and a.asset_type == "scene_video" and os.path.exists(a.path) and os.path.getsize(a.path) > 1000), None)
            if img_a or aud_a or vid_a:
                ctx.scene_assets[sc_num] = {
                    "scene_id": sc.id,
                    "duration": (aud_a.duration if aud_a and aud_a.duration else sc.duration),
                    "onscreen_text": sc.onscreen_text,
                    "narration": sc.narration,
                    "visual_prompt": sc.visual_prompt,
                    "image_path": img_a.path if img_a else None,
                    "audio_path": aud_a.path if aud_a else None,
                    "video_path": vid_a.path if vid_a else None,
                    "video_prompt": vid_a.prompt if vid_a else None,
                    "video_provider": vid_a.provider if vid_a else None,
                    "video_model": vid_a.model if vid_a else None,
                    "video_seed": vid_a.seed if vid_a else None,
                }

    async def _find_artifact(self, db, model_cls, content_id, run_id, status):
        """
        Find a single artifact scoped strictly to pipeline_run_id.

        Isolation contract:
        - When run_id is provided: query is STRICTLY scoped to that run only.
          No cross-run fallback. Run B can never see Run A's artifacts.
        - When run_id is None: legacy content (pre-dates pipeline_run_id); fall
          back to content_id-only query so old data remains readable.
        """
        if run_id:
            result = await db.execute(
                select(model_cls).filter(
                    model_cls.content_id == content_id,
                    model_cls.pipeline_run_id == run_id,
                    model_cls.status == status,
                ).order_by(model_cls.created_at.desc())
            )
            return result.scalars().first()

        # Legacy fallback — only reached when run_id is None (no pipeline_run_id column value)
        result = await db.execute(
            select(model_cls).filter(
                model_cls.content_id == content_id,
                model_cls.status == status,
            ).order_by(model_cls.created_at.desc())
        )
        return result.scalars().first()

    async def _find_artifacts_list(self, db, model_cls, content_id, run_id, status, order_by=None):
        """
        Find multiple artifacts scoped strictly to pipeline_run_id.

        Isolation contract:
        - When run_id is provided: STRICTLY scoped — no cross-run fallback.
        - When run_id is None: legacy content fallback to content_id-only.
        """
        order = order_by if order_by is not None else model_cls.created_at.desc()

        if run_id:
            result = await db.execute(
                select(model_cls).filter(
                    model_cls.content_id == content_id,
                    model_cls.pipeline_run_id == run_id,
                    model_cls.status == status,
                ).order_by(order)
            )
            return result.scalars().all()

        # Legacy fallback — only reached when run_id is None
        result = await db.execute(
            select(model_cls).filter(
                model_cls.content_id == content_id,
                model_cls.status == status,
            ).order_by(order)
        )
        return result.scalars().all()

    async def run(
        self,
        content_id: uuid.UUID,
        db: AsyncSession,
        model_overrides: Optional[Dict[str, str]] = None,
        resume: bool = True,
        pipeline_run_id: Optional[uuid.UUID] = None,
        raise_on_failure: bool = True,
    ) -> WorkflowContext:
        ctx = WorkflowContext(content_id=content_id, model_overrides=model_overrides or {})
        run_id = pipeline_run_id or uuid.uuid4()
        ctx.pipeline_run_id = run_id

        # Fetch content from database
        result = await db.execute(select(DBContent).filter(DBContent.id == content_id))
        content = result.scalars().first()
        if not content:
            err_msg = f"Content with ID {content_id} not found."
            ctx.add_error("INIT", err_msg)
            raise ValueError(err_msg)

        ctx.title = content.title or "Untitled Topic"
        ctx.description = content.description or ""
        ctx.platform = content.platform or "Shorts"
        ctx.idea_id = content.idea_id
        ctx.channel_id = getattr(content, "channel_id", None)
        channel_comfy_path: Optional[str] = None
        channel_brand_handle: Optional[str] = None
        channel_meta: Dict[str, Any] = {}
        idea_comfy_path: Optional[str] = None
        if ctx.idea_id:
            try:
                idea_row = await db.get(DBContentIdea, ctx.idea_id)
                if idea_row and getattr(idea_row, "comfyui_path", None):
                    idea_comfy_path = str(idea_row.comfyui_path).strip() or None
            except Exception:
                pass
        if ctx.channel_id:
            try:
                ch_row = await db.get(DBChannel, ctx.channel_id)
                if ch_row:
                    ctx.channel_name = ch_row.name
                    ch_desc = (getattr(ch_row, "description", None) or "").strip()
                    if ch_desc and ch_desc.lower() not in (ctx.description or "").lower():
                        ctx.description = f"{ctx.description}\nChannel Creative Direction: {ch_desc}".strip()
                    if isinstance(ch_row.reference_channels, list):
                        ctx.reference_channels = list(ch_row.reference_channels)
                    if getattr(ch_row, "comfyui_path", None):
                        channel_comfy_path = str(ch_row.comfyui_path).strip() or None
                    if getattr(ch_row, "brand_handle", None):
                        channel_brand_handle = str(ch_row.brand_handle).strip() or None
                    if isinstance(getattr(ch_row, "metadata_json", None), dict):
                        channel_meta = dict(ch_row.metadata_json)
            except Exception:
                pass
        raw_target_dur = content.target_duration
        if not raw_target_dur and isinstance(content.metadata_json, dict):
            raw_target_dur = content.metadata_json.get("target_duration")
        if raw_target_dur:
            try:
                parsed_dur = int(raw_target_dur)
                if parsed_dur > 0:
                    ctx.target_duration = max(3, min(180, parsed_dur))
            except (TypeError, ValueError):
                pass
        effective_meta = {**channel_meta, **(content.metadata_json or {})}
        title_desc_lower = f"{ctx.title} {ctx.description}".lower()
        channel_theme_text = " ".join(
            filter(
                None,
                [
                    ctx.channel_name,
                    str(effective_meta.get("channel_niche") or ""),
                    ctx.title,
                    ctx.description,
                ],
            )
        ).lower()
        has_quote_niche = bool(
            re.search(
                r"\b(?:motivat\w*|stoic\w*|quote\w*|discipline|wisdom|mindset|philosoph\w*|leader\w*|sage\w*)\b",
                channel_theme_text,
            )
        )
        is_text_without_voice = (
            effective_meta.get("enable_voice") is False
            and bool(effective_meta.get("enable_text"))
        )
        inferred_quote_reel = bool(
            str(content.content_type or "").strip().lower() in {"quote reel", "quote_reel"}
            or re.search(
                r"\b(?:motivational|stoic|inspirational|discipline|dark)\s+quote\b|\bquote\s+(?:reel|video|with\s+background)\b",
                title_desc_lower,
            )
            or (is_text_without_voice and has_quote_niche)
        )
        if inferred_quote_reel:
            ctx.reel_format = "quote_reel"
        if effective_meta:
            ctx.strategy_dna = effective_meta
            if ctx.strategy_dna.get("target_audience"):
                ctx.target_audience = ctx.strategy_dna["target_audience"]
            if ctx.strategy_dna.get("reel_format") and not inferred_quote_reel:
                ctx.reel_format = str(ctx.strategy_dna["reel_format"])
            if inferred_quote_reel:
                ctx.reel_format = "quote_reel"
            if ctx.strategy_dna.get("brand_handle"):
                ctx.brand_handle = str(ctx.strategy_dna["brand_handle"]).strip() or None
            if ctx.reel_format == "quote_reel" and "voice" not in title_desc_lower and "narrat" not in title_desc_lower and "enable_voice" not in ctx.strategy_dna:
                ctx.enable_voice = False
            elif "enable_voice" in ctx.strategy_dna:
                ctx.enable_voice = bool(ctx.strategy_dna["enable_voice"])
            elif "include_narration" in ctx.strategy_dna:
                ctx.enable_voice = bool(ctx.strategy_dna["include_narration"])
            elif ctx.reel_format == "quote_reel":
                ctx.enable_voice = False
            requested_audio_mode = str(ctx.strategy_dna.get("audio_mode") or "").lower()
            if requested_audio_mode in {"voice", "music", "silent"}:
                ctx.audio_mode = requested_audio_mode
                ctx.enable_voice = requested_audio_mode == "voice"
                if requested_audio_mode == "music":
                    ctx.enable_music = True
                elif requested_audio_mode == "silent":
                    ctx.enable_music = False
                    ctx.enable_sfx = False
            if "enable_music" in ctx.strategy_dna:
                ctx.enable_music = bool(ctx.strategy_dna["enable_music"])
            if "enable_sfx" in ctx.strategy_dna:
                ctx.enable_sfx = bool(ctx.strategy_dna["enable_sfx"])
            if "enable_text" in ctx.strategy_dna:
                ctx.enable_text = bool(ctx.strategy_dna["enable_text"])
            elif "include_captions" in ctx.strategy_dna:
                ctx.enable_text = bool(ctx.strategy_dna["include_captions"])
            elif ctx.reel_format == "quote_reel":
                ctx.enable_text = True
            if ctx.strategy_dna.get("music_style"):
                ctx.music_style = str(ctx.strategy_dna["music_style"]).strip() or "auto"
            ctx.background_music_path = ctx.strategy_dna.get("background_music_path")
            if ctx.strategy_dna.get("music_track") or ctx.strategy_dna.get("background_music") or ctx.background_music_path:
                ctx.music_track = str(
                    ctx.strategy_dna.get("music_track")
                    or ctx.strategy_dna.get("background_music")
                    or ctx.background_music_path
                ).strip() or None
            if ctx.strategy_dna.get("voice_name"):
                ctx.voice_name = str(ctx.strategy_dna["voice_name"]).strip() or None
            try:
                ctx.seed_offset = int(ctx.strategy_dna.get("seed_offset") or 0)
            except (TypeError, ValueError):
                ctx.seed_offset = 0
            raw_sc_offsets = ctx.strategy_dna.get("scene_seed_offsets")
            if isinstance(raw_sc_offsets, dict):
                ctx.scene_seed_offsets = {
                    int(k): int(v) for k, v in raw_sc_offsets.items()
                    if str(k).isdigit() and isinstance(v, (int, float))
                }
        elif ctx.reel_format == "quote_reel":
            ctx.enable_voice = False
            ctx.enable_text = True
        if not ctx.brand_handle and channel_brand_handle:
            ctx.brand_handle = channel_brand_handle

        # Resolve effective ComfyUI path/URL/workflow (Content metadata > Idea > Channel > global setting)
        from app.core.config import settings as _app_settings
        meta_comfy = str((ctx.strategy_dna or {}).get("comfyui_path") or "").strip() or None
        global_comfy = str(getattr(_app_settings, "COMFYUI_PATH", "") or "").strip() or None
        raw_vengine = str(
            (ctx.strategy_dna or {}).get("video_engine")
            or channel_meta.get("video_engine")
            or "auto"
        ).strip().lower()
        ctx.video_engine = raw_vengine if raw_vengine in {"wan", "comfyui", "auto"} else "auto"
        raw_mengine = str(
            (ctx.strategy_dna or {}).get("music_engine")
            or channel_meta.get("music_engine")
            or "comfyui"
        ).strip().lower()
        ctx.music_engine = raw_mengine if raw_mengine in {"comfyui", "procedural"} else "comfyui"
        raw_sheets = (ctx.strategy_dna or {}).get("reference_sheets") or channel_meta.get("reference_sheets")
        if isinstance(raw_sheets, dict) and raw_sheets:
            ctx.reference_sheets = raw_sheets
            sheet_notes = []
            for role_key, role_label in (("hero", "Main Hero"), ("villain", "Villain"), ("environment", "Environment")):
                entry = raw_sheets.get(role_key)
                if isinstance(entry, dict) and str(entry.get("description") or "").strip():
                    sheet_notes.append(f"{role_label}: {str(entry['description']).strip()}")
            if sheet_notes and "Reference Sheets:" not in (ctx.description or ""):
                ctx.description = f"{ctx.description}\nReference Sheets: {'; '.join(sheet_notes)}".strip()
        ctx.comfyui_path = meta_comfy or idea_comfy_path or channel_comfy_path or global_comfy
        if ctx.video_engine == "comfyui" and not ctx.comfyui_path:
            ctx.comfyui_path = str(getattr(_app_settings, "COMFYUI_HOST", "http://127.0.0.1:8188") or "http://127.0.0.1:8188").strip()
        if ctx.comfyui_path:
            await log_manager.broadcast(
                f"🎛️ [ComfyUI] Active path configured: {ctx.comfyui_path} (video_engine={ctx.video_engine}, music_engine={ctx.music_engine})",
                agent="ContentPipeline",
            )

        # Issue #2: Distinguish start_new_run vs resume_run
        if resume and pipeline_run_id:
            # RESUME path: try to load existing PipelineRun
            existing_run = await db.execute(
                select(DBPipelineRun).filter(DBPipelineRun.id == run_id)
            )
            pipeline_run = existing_run.scalars().first()
            if pipeline_run:
                # Reuse existing run — set status back to running
                pipeline_run.status = "running"
                pipeline_run.current_stage = "RESUMING"
                pipeline_run.error = None
                await db.commit()
                await log_manager.broadcast(
                    f"🔄 Resuming PipelineRun {run_id} for '{ctx.title}'",
                    agent="ContentPipeline"
                )
            else:
                # pipeline_run_id provided but not found — create new
                pipeline_run = DBPipelineRun(
                    id=run_id,
                    content_id=content_id,
                    status="running",
                    current_stage="INIT",
                    model_overrides=model_overrides or {}
                )
                db.add(pipeline_run)
                await db.commit()
        else:
            # NEW path: reuse pre-created PipelineRun if present, otherwise insert
            existing_run = await db.get(DBPipelineRun, run_id) if run_id else None
            if existing_run:
                pipeline_run = existing_run
                pipeline_run.status = "running"
                pipeline_run.current_stage = "INIT"
                pipeline_run.error = None
                if model_overrides:
                    pipeline_run.model_overrides = model_overrides
                await db.commit()
            else:
                pipeline_run = DBPipelineRun(
                    id=run_id,
                    content_id=content_id,
                    status="running",
                    current_stage="INIT",
                    model_overrides=model_overrides or {}
                )
                db.add(pipeline_run)
                await db.commit()

        await log_manager.broadcast(
            f"🚀 Content Pipeline initiated for '{ctx.title}' ({content_id}) [Run ID: {run_id}] [Resume: {resume}]",
            agent="ContentPipeline"
        )

        try:
            has_research = False
            has_strategy = False
            has_script = False
            has_scenes = False
            has_render = False

            if resume:
                if content.status in {
                    WorkflowState.RESEARCH.value,
                    WorkflowState.STRATEGY.value,
                    WorkflowState.SCRIPT.value,
                    WorkflowState.SCENES.value,
                    WorkflowState.ASSETS.value,
                    WorkflowState.VOICE.value,
                    WorkflowState.RENDER.value,
                    WorkflowState.QUALITY_CHECK.value,
                }:
                    await update_workflow_state(db, content_id, WorkflowState.FAILED)
                await self.hydrate_context(ctx, db)

                if ctx.research:
                    has_research = True
                    await log_manager.broadcast("⏩ [Resume] Valid Research artifact loaded. Skipping Research step.", agent="ContentPipeline")

                if ctx.strategy:
                    has_strategy = True
                    await log_manager.broadcast("⏩ [Resume] Valid Strategy artifact loaded. Skipping Strategy step.", agent="ContentPipeline")

                if ctx.script:
                    has_script = True
                    await log_manager.broadcast("⏩ [Resume] Valid Script artifact loaded. Skipping Script step.", agent="ContentPipeline")

                if ctx.scene_plan:
                    has_scenes = True
                    c_meta = content.metadata_json if isinstance(content.metadata_json, dict) else {}
                    if isinstance(c_meta.get("scene_directions"), dict):
                        ctx.scene_directions = {int(k): v for k, v in c_meta["scene_directions"].items() if str(k).isdigit()}
                    if isinstance(c_meta.get("reel_direction"), dict):
                        ctx.reel_direction = c_meta["reel_direction"]
                    await log_manager.broadcast(f"⏩ [Resume] {len(ctx.scene_plan.scenes)} Scenes loaded. Skipping Scene Planning step.", agent="ContentPipeline")

                # Check final video asset — strictly scoped to this pipeline run
                if run_id:
                    a_res = await db.execute(
                        select(DBAsset).filter(
                            DBAsset.content_id == content_id,
                            DBAsset.pipeline_run_id == run_id,
                            DBAsset.asset_type == "video",
                            DBAsset.status == "completed",
                        )
                    )
                else:
                    a_res = await db.execute(
                        select(DBAsset).filter(
                            DBAsset.content_id == content_id,
                            DBAsset.asset_type == "video",
                            DBAsset.status == "completed",
                        )
                    )
                db_assets = a_res.scalars().all()
                vid_asset = next(
                    (a for a in db_assets
                     if os.path.exists(a.path) and os.path.getsize(a.path) > 1000),
                    None
                )
                if vid_asset:
                    has_render = True
                    ctx.final_video_path = vid_asset.path
                    ctx.final_video_asset_id = vid_asset.id
                    await log_manager.broadcast("⏩ [Resume] Valid final video asset found on disk. Skipping Render step.", agent="ContentPipeline")

            # STEP 1: RESEARCH
            await ensure_not_cancelled(str(content_id), db, run_id)
            if not has_research:
                await self._run_research_step(ctx, db)

            # STEP 2: STRATEGY
            await ensure_not_cancelled(str(content_id), db, run_id)
            if not has_strategy:
                await self._run_strategy_step(ctx, db)

            # STEP 3 & 4: SHORT-FORM REEL DIRECTOR (or fallback Script + Scene agents)
            use_reel_director = (
                getattr(settings, "ENABLE_REEL_DIRECTOR", True)
                and str(ctx.platform or "").lower() in {"reels", "shorts", "tiktok"}
                and (ctx.target_duration or 20) <= 50
                and ctx.reel_format != "quote_reel"
                and not os.getenv("TESTING")
            )
            if use_reel_director and not has_script and not has_scenes:
                await ensure_not_cancelled(str(content_id), db, run_id)
                await self._run_reel_director_step(ctx, db)
                has_script = True
                has_scenes = True

            # STEP 3: SCRIPT
            await ensure_not_cancelled(str(content_id), db, run_id)
            if not has_script:
                await self._run_script_step(ctx, db)

            # STEP 4: SCENES
            await ensure_not_cancelled(str(content_id), db, run_id)
            if not has_scenes:
                await self._run_scenes_step(ctx, db)

            # STEP 5: MEDIA (Images & Voice - Granular scene level)
            await ensure_not_cancelled(str(content_id), db, run_id)
            if not has_render:
                await self._run_media_step(ctx, db)

            # STEP 6: RENDER (Video Assembly)
            await ensure_not_cancelled(str(content_id), db, run_id)
            if not has_render:
                await self._run_render_step(ctx, db)

            # STEP 7: QUALITY CHECK
            await ensure_not_cancelled(str(content_id), db, run_id)
            await self._run_quality_step(ctx, db)

            # Generate & save copy-paste viral post caption alongside the final video
            try:
                from app.services.social_caption_service import SocialCaptionService

                dna = ctx.strategy_dna if isinstance(ctx.strategy_dna, dict) else {}
                caption_model = self.model_router.route("script", ctx.model_overrides)
                social_caption = await SocialCaptionService.generate_caption(
                    title=ctx.title,
                    hook=ctx.script.hook if ctx.script else None,
                    body=ctx.script.body if ctx.script else None,
                    selected_quote=dna.get("selected_quote"),
                    selected_author=dna.get("selected_author"),
                    brand_handle=ctx.brand_handle,
                    platform=ctx.platform,
                    niche=str(dna.get("channel_niche") or ""),
                    content_type=getattr(content, "content_type", "") or "",
                    model=caption_model,
                )
                db_content_row = await db.get(DBContent, content_id)
                if db_content_row is not None:
                    updated_meta = dict(db_content_row.metadata_json or {})
                    updated_meta["social_caption"] = social_caption
                    db_content_row.metadata_json = updated_meta
                    await db.commit()
            except Exception as cap_err:
                logger.warning(f"Social caption generation skipped: {cap_err}")

            # STEP 8: TRANSITION TO AWAITING APPROVAL
            await ensure_not_cancelled(str(content_id), db, run_id)
            await update_workflow_state(
                db,
                content_id,
                WorkflowState.AWAITING_APPROVAL,
                quality_score=ctx.quality_result.overall_score if ctx.quality_result else None
            )
            ctx.current_state = WorkflowState.AWAITING_APPROVAL
            await self._update_job_progress(db, ctx, 100, "AWAITING_APPROVAL")

            # Mark this run as completed and current
            await db.execute(
                update(DBPipelineRun)
                .where(DBPipelineRun.content_id == content_id, DBPipelineRun.id != pipeline_run.id)
                .values(is_current=False)
            )
            pipeline_run.status = "completed"
            pipeline_run.is_current = True
            pipeline_run.current_stage = WorkflowState.AWAITING_APPROVAL.value
            await db.commit()

            await log_manager.broadcast(
                f"✅ Pipeline completed successfully! Content is now AWAITING_APPROVAL.",
                agent="ContentPipeline"
            )

        except (PipelineCancelledError, asyncio.CancelledError) as cancel_exc:
            cancel_msg = str(cancel_exc).strip() or "Stopped by user"
            logger.info(f"Pipeline stopped/cancelled for content {content_id}: {cancel_msg}")
            ctx.add_error("CANCELLED", cancel_msg)
            ctx.current_state = WorkflowState.CANCELLED

            try:
                from app.services.wan_service import unload_wan_pipeline
                unload_wan_pipeline()
            except Exception:
                pass

            try:
                pipeline_run.status = "cancelled"
                pipeline_run.error = cancel_msg
                pipeline_run.is_current = False
                await db.commit()
                await update_workflow_state(db, content_id, WorkflowState.CANCELLED, force=True)
            except Exception as db_err:
                logger.warning(f"Failed to persist pipeline cancelled state for {content_id}: {db_err}")
            try:
                await log_manager.broadcast(
                    f"🛑 Pipeline stopped: {cancel_msg}",
                    agent="ContentPipeline"
                )
            except Exception:
                pass
            raise

        except Exception as e:
            err_msg = str(e).strip() or f"{type(e).__name__}: pipeline failed"
            logger.error(f"Pipeline execution failed for content {content_id}: {err_msg}", exc_info=True)
            ctx.add_error("PIPELINE", err_msg)
            ctx.current_state = WorkflowState.FAILED

            try:
                pipeline_run.status = "failed"
                pipeline_run.error = err_msg
                pipeline_run.is_current = False
                await db.commit()
                await update_workflow_state(db, content_id, WorkflowState.FAILED, force=True)
            except Exception as db_err:
                logger.warning(f"Failed to persist pipeline failure state for {content_id}: {db_err}")
            try:
                await log_manager.broadcast(
                    f"❌ Pipeline failed: {err_msg}",
                    agent="ContentPipeline"
                )
            except Exception:
                pass
            if raise_on_failure:
                raise
        finally:
            try:
                await self.model_manager.release_idle()
            except Exception as ex:
                logger.warning(f"Error releasing idle models after pipeline run: {ex}")

        return ctx

    async def _ensure_candidate_quotes(self, ctx: WorkflowContext, db: AsyncSession) -> None:
        """Load attributed quotes once per run, honoring batch pre-assigned quotes first."""
        if ctx.quotes_fetched:
            return
        if not ctx.recent_quotes:
            ctx.recent_quotes = await self._load_recent_quotes(db)

        from app.services.quote_bank import pick_curated_local_quotes
        from app.services.research_collector import collect_quotes

        batch_quote = str((ctx.strategy_dna or {}).get("selected_quote") or "").strip()
        batch_author = str((ctx.strategy_dna or {}).get("selected_author") or "").strip()

        fetched = await collect_quotes(
            ctx.title,
            ctx.description,
            avoid_quotes=ctx.recent_quotes,
            max_quotes=12,
            target_duration=ctx.target_duration,
        )
        local_quotes = pick_curated_local_quotes(
            ctx.title,
            ctx.description,
            avoid_quotes=ctx.recent_quotes,
            max_quotes=12,
            target_duration=ctx.target_duration,
        )

        combined: list[dict[str, str]] = []
        seen_q: set[str] = set()
        if batch_quote:
            combined.append({
                "quote": batch_quote,
                "author": batch_author or "Unknown",
                "source": "channel-batch",
                "url": "",
            })
            seen_q.add(batch_quote.lower())

        for item in fetched:
            qt = str(item.get("quote") or "").strip()
            if qt and qt.lower() not in seen_q:
                combined.append(item)
                seen_q.add(qt.lower())

        if not fetched or not os.getenv("TESTING"):
            for item in local_quotes:
                qt = str(item.get("quote") or "").strip()
                if qt and qt.lower() not in seen_q and len(combined) < 12:
                    combined.append(item)
                    seen_q.add(qt.lower())

        ctx.candidate_quotes = combined
        ctx.quotes_fetched = True

    @retry_async(max_attempts=2, delay=1.0)
    async def _run_research_step(self, ctx: WorkflowContext, db: AsyncSession):
        await update_workflow_state(db, ctx.content_id, WorkflowState.RESEARCH)
        ctx.current_state = WorkflowState.RESEARCH
        await self._update_job_progress(db, ctx, 6, "RESEARCH")
        
        research_model = self.model_router.route("research", ctx.model_overrides)
        await self.model_manager.ensure_loaded(research_model)
        agent = ResearchAgent(model=research_model)

        from app.services.research_collector import collect_grounded_facts
        grounded_sources = await collect_grounded_facts(ctx.title, ctx.description)
        if ctx.reel_format == "quote_reel":
            await self._ensure_candidate_quotes(ctx, db)
            for qh in ctx.candidate_quotes[:8]:
                grounded_sources.append({
                    "title": f"Real Quote ({qh.get('author', 'Unknown')})",
                    "url": qh.get("url", ""),
                    "extract": f"\"{qh.get('quote', '')}\" — {qh.get('author', 'Unknown')}",
                })
        if _is_verbose_dev_logs():
            if grounded_sources:
                src_lines = [
                    f"  [{i}] {s.get('title', 'Source')} — {s.get('url', '')}\n      {(s.get('extract') or '').strip()}"
                    for i, s in enumerate(grounded_sources, 1)
                ]
                await log_manager.broadcast(
                    f"📚 Grounded sources fetched ({len(grounded_sources)}) for '{ctx.title}':\n" + "\n".join(src_lines),
                    agent="ResearchCollector",
                )
            else:
                await log_manager.broadcast(
                    f"📚 No external grounded sources returned for '{ctx.title}'. Relying on user brief + LLM knowledge.",
                    agent="ResearchCollector",
                )
        
        channel_ctx: Optional[Dict] = None
        dna_ref = ctx.strategy_dna if isinstance(ctx.strategy_dna, dict) else {}
        refs = ctx.reference_channels or dna_ref.get("reference_channels") or []
        if ctx.channel_name or dna_ref.get("channel_name") or refs or dna_ref.get("trend_signal"):
            channel_ctx = {
                "channel_name": ctx.channel_name or dna_ref.get("channel_name") or "",
                "niche": dna_ref.get("channel_niche") or "",
                "reference_channels": refs,
                "trend_signal": dna_ref.get("trend_signal") or "",
                "angle": dna_ref.get("angle") or "",
                "avoid_overlap_with": dna_ref.get("avoid_overlap_with") or [],
            }

        research_desc = ctx.description
        if ctx.reel_format == "quote_reel" and ctx.candidate_quotes:
            from app.agents.script import _brief_has_explicit_quote_or_overlay
            has_batch_quote = bool(
                isinstance(ctx.strategy_dna, dict)
                and ctx.strategy_dna.get("selected_quote")
            )
            if has_batch_quote or not _brief_has_explicit_quote_or_overlay(ctx.description, title=ctx.title):
                pq = ctx.candidate_quotes[0]
                pq_text = str(pq.get("quote") or "").strip()
                pq_author = str(pq.get("author") or "").strip()
                if pq_text:
                    attr = f" — {pq_author}" if pq_author else ""
                    anchor_note = (
                        f'PINNED QUOTE ANCHOR (USE THIS EXACT QUOTE FOR THIS REEL): "{pq_text}"{attr}\n'
                        "Align the theme, mood, and simple visual scenes strictly around this quote so visuals and text tell one unified story."
                    )
                    research_desc = f"{ctx.description}\n\n{anchor_note}".strip() if ctx.description else anchor_note

        async with self.semaphores.research:
            async with AgentTracker(db, ctx.content_id, "RESEARCH", "ResearchAgent", provider=compute_config.llm.provider, model=research_model, pipeline_run_id=ctx.pipeline_run_id):
                research_res = await agent.research_topic(
                    topic=ctx.title,
                    target_audience=ctx.target_audience,
                    platform=ctx.platform,
                    description=research_desc,
                    grounded_sources=grounded_sources,
                    channel_context=channel_ctx,
                )
        ctx.research = research_res
        if _is_verbose_dev_logs():
            await log_manager.broadcast(
                "🔬 ResearchAgent output -> StrategyAgent:\n"
                f"Summary: {research_res.summary}\n"
                f"Key Points:\n{_format_bullets(research_res.key_points)}\n"
                f"Statistics:\n{_format_bullets(research_res.statistics)}\n"
                f"Hooks:\n{_format_bullets(research_res.hooks)}\n"
                f"Sources:\n{_format_bullets(research_res.sources)}\n"
                f"Warnings:\n{_format_bullets(research_res.warnings)}",
                agent="ResearchAgent",
            )

        db_research = DBResearch(
            content_id=ctx.content_id,
            pipeline_run_id=ctx.pipeline_run_id,
            summary=research_res.summary,
            key_points=research_res.key_points,
            statistics=research_res.statistics,
            sources=research_res.sources,
            competitor_analysis=research_res.competitor_analysis,
            hooks=research_res.hooks,
            warnings=research_res.warnings,
            status="completed"
        )
        db.add(db_research)
        await db.commit()

    @retry_async(max_attempts=2, delay=1.0)
    async def _run_strategy_step(self, ctx: WorkflowContext, db: AsyncSession):
        await update_workflow_state(db, ctx.content_id, WorkflowState.STRATEGY)
        ctx.current_state = WorkflowState.STRATEGY
        await self._update_job_progress(db, ctx, 12, "STRATEGY")

        strategy_model = self.model_router.route("strategy", ctx.model_overrides)
        await self.model_manager.ensure_loaded(strategy_model)
        agent = StrategyAgent(model=strategy_model)

        from app.services.visual_dna_service import VisualDNAService
        requested_pack = ctx.strategy_dna.get("visual_style_pack") if isinstance(ctx.strategy_dna, dict) else None
        resolved_style = VisualDNAService.choose_style_pack(
            ctx.title,
            requested_pack=requested_pack,
            description=ctx.description,
            reel_format=ctx.reel_format,
        )
        strategy_desc = ctx.description
        if ctx.reel_format == "quote_reel" and ctx.candidate_quotes:
            from app.agents.script import _brief_has_explicit_quote_or_overlay
            if not _brief_has_explicit_quote_or_overlay(ctx.description, title=ctx.title):
                pq = ctx.candidate_quotes[0]
                pq_text = str(pq.get("quote") or "").strip()
                pq_author = str(pq.get("author") or "").strip()
                if pq_text:
                    attr = f" — {pq_author}" if pq_author else ""
                    strategy_desc = (
                        f"{ctx.description or ''}\n\n"
                        f'PINNED QUOTE ANCHOR: "{pq_text}"{attr}'
                    ).strip()

        research_dict = ctx.research.model_dump() if ctx.research else {}
        async with self.semaphores.llm:
            async with AgentTracker(db, ctx.content_id, "STRATEGY", "StrategyAgent", provider=compute_config.llm.provider, model=strategy_model, pipeline_run_id=ctx.pipeline_run_id):
                strategy_res = await agent.develop_strategy(
                    topic=ctx.title,
                    research_data=research_dict,
                    platform=ctx.platform,
                    strategy_dna=ctx.strategy_dna,
                    description=strategy_desc,
                    visual_style=resolved_style,
                    reel_format=ctx.reel_format,
                    target_duration=ctx.target_duration,
                )
        ctx.strategy = strategy_res
        if _is_verbose_dev_logs():
            await log_manager.broadcast(
                "🧠 StrategyAgent output -> ScriptAgent:\n"
                f"Content Angle: {strategy_res.content_angle}\n"
                f"Audience Analysis: {strategy_res.target_audience_analysis}\n"
                f"Hook Strategy: {strategy_res.hook_strategy}\n"
                f"Format Guidelines:\n{_format_bullets(strategy_res.format_guidelines)}",
                agent="StrategyAgent",
            )

        db_strategy = DBStrategy(
            content_id=ctx.content_id,
            pipeline_run_id=ctx.pipeline_run_id,
            content_angle=strategy_res.content_angle,
            target_audience_analysis=strategy_res.target_audience_analysis,
            hook_strategy=strategy_res.hook_strategy,
            format_guidelines=strategy_res.format_guidelines,
            status="completed"
        )
        db.add(db_strategy)
        await db.commit()

    @retry_async(max_attempts=2, delay=1.0)
    async def _run_reel_director_step(self, ctx: WorkflowContext, db: AsyncSession):
        """Unified short-form ReelDirectorAgent pass replacing mechanical word-per-scene splitting."""
        from app.agents.reel_director import ReelDirectorAgent
        from app.services.editorial_memory import EditorialMemoryService
        from app.services.visual_dna_service import VisualDNAService
        from sqlalchemy.orm.attributes import flag_modified

        await update_workflow_state(db, ctx.content_id, WorkflowState.SCRIPT)
        await self._update_job_progress(db, ctx, 20, "REEL_DIRECTOR")

        model_name = self.model_router.route("scene", ctx.model_overrides)
        await self.model_manager.ensure_loaded(model_name)
        director = ReelDirectorAgent(model=model_name)

        requested_style = ctx.strategy_dna.get("visual_style_pack") if isinstance(ctx.strategy_dna, dict) else None
        resolved_style = VisualDNAService.choose_style_pack(
            ctx.title,
            requested_pack=requested_style,
            description=ctx.description,
            reel_format=ctx.reel_format,
        )
        editorial_guidelines = EditorialMemoryService.get_instance().get_editorial_guidelines()
        channel_ctx = {
            "channel_name": ctx.channel_name,
            "brand_handle": ctx.brand_handle,
            "reference_sheets": {
                k: (v.get("description") or "attached")
                for k, v in (ctx.reference_sheets or {}).items()
                if isinstance(v, dict)
            },
            "channel_prompt": (ctx.strategy_dna or {}).get("channel_prompt"),
        }

        approved_dir = (ctx.strategy_dna or {}).get("approved_reel_direction") if isinstance(ctx.strategy_dna, dict) else None
        if isinstance(approved_dir, dict) and isinstance(approved_dir.get("beats"), list) and approved_dir["beats"]:
            from app.agents.reel_director import ReelBeatDirection, ReelDirectionPlan
            atmo = str(approved_dir.get("atmosphere") or "").strip()
            built_beats = []
            for idx, raw_b in enumerate(approved_dir["beats"], start=1):
                if not isinstance(raw_b, dict):
                    continue
                cam = str(raw_b.get("camera_direction") or raw_b.get("camera") or "Medium shot, 35mm lens, subtle handheld").strip()
                act = str(raw_b.get("visual_action") or raw_b.get("action") or ctx.description or ctx.title).strip()
                vis = str(raw_b.get("visual_prompt") or f"{act}. {atmo}".strip(" .")).strip()
                spoken = str(raw_b.get("spoken_line") or raw_b.get("dialogue") or "").strip()
                sp_type = str(raw_b.get("speech_type") or ("dialogue" if spoken else "none")).lower()
                if sp_type not in {"none", "dialogue", "narration"}:
                    sp_type = "dialogue" if spoken else "none"
                speaker = str(raw_b.get("speaker") or ("she" if sp_type != "none" else "none")).lower()
                if speaker not in {"none", "she", "he", "narrator"}:
                    speaker = "narrator" if sp_type != "none" else "none"
                delivery = str(raw_b.get("delivery") or "neutral").lower()
                if delivery not in {"neutral", "deadpan", "whisper", "sarcastic", "excited", "tense", "warm"}:
                    delivery = "neutral"
                mcue = str(raw_b.get("music_cue") or "warm_groove").lower()
                if mcue not in {"none", "build", "drop_silence", "sting", "warm_groove", "tension_pulse"}:
                    mcue = "warm_groove"
                btype = str(raw_b.get("beat_type") or ("hook" if idx == 1 else "escalation")).lower()
                if btype not in {"hook", "escalation", "reaction", "reveal", "payoff"}:
                    btype = "escalation"
                built_beats.append(
                    ReelBeatDirection(
                        beat_number=idx,
                        duration=max(2.5, min(8.0, float(raw_b.get("duration") or 4.0))),
                        beat_type=btype,
                        visual_action=act,
                        camera_direction=cam,
                        visual_prompt=vis,
                        speech_type=sp_type if spoken else "none",
                        speaker=speaker if spoken else "none",
                        spoken_line=spoken,
                        delivery=delivery,
                        pause_before_ms=int(raw_b.get("pause_before_ms") or 0),
                        pause_after_ms=int(raw_b.get("pause_after_ms") or 0),
                        onscreen_text=str(raw_b.get("onscreen_text") or "").strip(),
                        sound_cue=str(raw_b.get("sound_cue") or "").strip(),
                        sfx_offset_s=float(raw_b.get("sfx_offset_s") or 0.0),
                        sfx_volume=(float(raw_b["sfx_volume"]) if raw_b.get("sfx_volume") is not None else 0.32),
                        music_cue=mcue,
                    )
                )
            if len(built_beats) >= 2:
                plan = ReelDirectionPlan(
                    concept_hook=str(approved_dir.get("concept_hook") or ctx.title),
                    emotional_payoff=str(approved_dir.get("emotional_payoff") or "Payoff"),
                    story_arc=str(approved_dir.get("story_arc") or " -> ".join(b.visual_action[:40] for b in built_beats)),
                    continuity_anchor=str(approved_dir.get("continuity_anchor") or atmo or ctx.description or ctx.title),
                    music_mood=str(approved_dir.get("music_mood") or "warm_groove"),
                    beats=built_beats,
                )
                await log_manager.broadcast(
                    f"🎬 [ReelDirector] Using user-approved direction from Qwen Agent ({len(built_beats)} beats).",
                    agent="ReelDirectorAgent",
                )
            else:
                plan = None
        else:
            plan = None

        if plan is None:
            async with self.semaphores.llm:
                async with AgentTracker(
                    db,
                    ctx.content_id,
                    "REEL_DIRECTOR",
                    "ReelDirectorAgent",
                    provider=compute_config.llm.provider,
                    model=model_name,
                    pipeline_run_id=ctx.pipeline_run_id,
                ):
                    plan = await director.direct_reel(
                        topic=ctx.title,
                        description=ctx.description,
                        platform=ctx.platform,
                        content_type=getattr(ctx, "content_type", None) or (ctx.strategy_dna or {}).get("content_type") or "Comedy",
                        target_duration=ctx.target_duration or 20,
                        channel_context=channel_ctx,
                        visual_style=resolved_style,
                        editorial_guidelines=editorial_guidelines,
                    )

        script_res, scene_plan, directions = ReelDirectorAgent.to_script_and_scene_plan(
            plan, visual_style=resolved_style
        )
        scene_plan.validate_consistency(target_duration=ctx.target_duration)

        ctx.script = script_res
        ctx.scene_plan = scene_plan
        ctx.scene_directions = directions
        ctx.reel_direction = {
            "concept_hook": plan.concept_hook,
            "emotional_payoff": plan.emotional_payoff,
            "music_mood": plan.music_mood,
        }

        await log_manager.broadcast(
            f"🎬 [ReelDirector] Hook: '{plan.concept_hook}' | {len(scene_plan.scenes)} beats | "
            f"spoken={sum(1 for d in directions.values() if d.get('speech_type') != 'none')}, "
            f"silent={sum(1 for d in directions.values() if d.get('speech_type') == 'none')}",
            agent="ReelDirectorAgent",
        )

        db_script = DBScript(
            content_id=ctx.content_id,
            pipeline_run_id=ctx.pipeline_run_id,
            hook=script_res.hook,
            body=script_res.body,
            cta=script_res.cta,
            estimated_duration=script_res.estimated_duration,
            word_count=script_res.word_count,
        )
        db.add(db_script)

        for sc in scene_plan.scenes:
            db.add(
                DBScene(
                    content_id=ctx.content_id,
                    pipeline_run_id=ctx.pipeline_run_id,
                    scene_number=sc.scene_number,
                    duration=sc.duration,
                    narration=sc.narration,
                    visual_description=sc.visual_description,
                    visual_prompt=sc.visual_prompt,
                    onscreen_text=sc.onscreen_text,
                    transition=sc.transition,
                    sound_effect=sc.sound_effect,
                    status="completed",
                )
            )

        db_content = await db.get(DBContent, ctx.content_id)
        if isinstance(db_content, DBContent):
            meta = dict(db_content.metadata_json or {})
            meta["story_arc"] = scene_plan.story_arc
            meta["continuity_anchor"] = scene_plan.continuity_anchor
            meta["scene_directions"] = {str(k): v for k, v in directions.items()}
            meta["reel_direction"] = ctx.reel_direction
            db_content.metadata_json = meta
            flag_modified(db_content, "metadata_json")

        await update_workflow_state(db, ctx.content_id, WorkflowState.SCENES)
        await db.commit()

    async def _run_script_step(self, ctx: WorkflowContext, db: AsyncSession):
        await update_workflow_state(db, ctx.content_id, WorkflowState.SCRIPT)
        ctx.current_state = WorkflowState.SCRIPT
        await self._update_job_progress(db, ctx, 18, "SCRIPT")
        
        script_model = self.model_router.route("script", ctx.model_overrides)
        await self.model_manager.ensure_loaded(script_model)
        agent = ScriptAgent(model=script_model)
        
        research_dict = ctx.research.model_dump() if ctx.research else {}
        strategy_dict = ctx.strategy.model_dump() if ctx.strategy else None

        from app.services.editorial_memory import EditorialMemoryService
        editorial_guidelines = EditorialMemoryService.get_instance().get_editorial_guidelines()

        recent_quotes: list[str] = list(ctx.recent_quotes or [])
        candidate_quotes: list[dict[str, str]] = list(ctx.candidate_quotes or [])
        if ctx.reel_format == "quote_reel":
            was_fetched = bool(ctx.quotes_fetched)
            await self._ensure_candidate_quotes(ctx, db)
            recent_quotes = list(ctx.recent_quotes or [])
            candidate_quotes = list(ctx.candidate_quotes or [])
            if candidate_quotes:
                if not was_fetched:
                    source_kind = candidate_quotes[0].get("source", "curated")
                    await log_manager.broadcast(
                        f"📜 Loaded {len(candidate_quotes)} curated quotes ({source_kind}) for quote selection.",
                        agent="ScriptAgent",
                    )
                else:
                    await log_manager.broadcast(
                        f"📜 Reusing {len(candidate_quotes)} curated quotes retrieved during research.",
                        agent="ScriptAgent",
                    )

        async with self.semaphores.llm:
            async with AgentTracker(db, ctx.content_id, "SCRIPT", "ScriptAgent", provider=compute_config.llm.provider, model=script_model, pipeline_run_id=ctx.pipeline_run_id):
                script_res = await agent.generate_script(
                    research_data=research_dict,
                    platform=ctx.platform,
                    topic=ctx.title,
                    description=ctx.description,
                    strategy_data=strategy_dict,
                    editorial_guidelines=editorial_guidelines,
                    reel_format=ctx.reel_format,
                    target_duration=ctx.target_duration,
                    avoid_quotes=(recent_quotes or None),
                    candidate_quotes=(candidate_quotes or None),
                )
                if _is_verbose_dev_logs():
                    guidelines_note = f"\nEditorial Guidelines Applied:\n{editorial_guidelines}" if editorial_guidelines else ""
                    await log_manager.broadcast(
                        f"📝 ScriptAgent draft (word_count={script_res.word_count}, est={script_res.estimated_duration}s):\n"
                        f"Hook: {script_res.hook}\n"
                        f"Body: {script_res.body}\n"
                        f"CTA: {script_res.cta}"
                        f"{guidelines_note}",
                        agent="ScriptAgent",
                    )

                # Run pre-render viral & retention gate in live mode and rewrite once if needed (skip for <=12s ultra-short / quote reels)
                is_ultra_short = bool(ctx.target_duration and ctx.target_duration <= 12)
                if not os.getenv("TESTING") and ctx.reel_format != "quote_reel" and not is_ultra_short:
                    try:
                        from app.agents.viral_evaluator import ViralEvaluatorAgent, ViralDecision
                        evaluator = ViralEvaluatorAgent(model=script_model)
                        full_text = f"{script_res.hook}\n{script_res.body}\n{script_res.cta}"
                        eval_target_dur = ctx.target_duration or script_res.estimated_duration or 45
                        viral_score = await evaluator.evaluate_script(
                            title=ctx.title,
                            hook=script_res.hook,
                            script_text=full_text,
                            target_duration=eval_target_dur,
                        )
                        if _is_verbose_dev_logs():
                            await log_manager.broadcast(
                                f"📊 ViralEvaluatorAgent scorecard (decision={viral_score.decision.value}, overall={viral_score.overall_score}/10):\n"
                                f"  hook={viral_score.hook_score}, novelty={viral_score.novelty_score}, retention={viral_score.retention_score}, emotion={viral_score.emotional_intensity}\n"
                                f"  Hook Critique: {viral_score.hook_critique}\n"
                                f"  Pacing Critique: {viral_score.pacing_critique}\n"
                                f"Improvements:\n{_format_bullets(viral_score.actionable_improvements)}",
                                agent="ViralEvaluatorAgent",
                            )
                        if viral_score.decision == ViralDecision.REWRITE_NEEDED:
                            feedback = list(viral_score.actionable_improvements or [])
                            if viral_score.hook_critique:
                                feedback.append(f"Hook critique: {viral_score.hook_critique}")
                            if viral_score.pacing_critique:
                                feedback.append(f"Pacing critique: {viral_score.pacing_critique}")
                            await log_manager.broadcast(
                                f"✍️ Viral score {viral_score.overall_score}/10 — rewriting script for higher retention...",
                                agent="ViralEvaluatorAgent",
                            )
                            script_res = await agent.generate_script(
                                research_data=research_dict,
                                platform=ctx.platform,
                                topic=ctx.title,
                                description=ctx.description,
                                strategy_data=strategy_dict,
                                editorial_guidelines=editorial_guidelines,
                                critique_feedback=feedback,
                                reel_format=ctx.reel_format,
                                target_duration=ctx.target_duration,
                            )
                            if _is_verbose_dev_logs():
                                await log_manager.broadcast(
                                    f"📝 ScriptAgent REWRITTEN output -> SceneAgent (word_count={script_res.word_count}, est={script_res.estimated_duration}s):\n"
                                    f"Feedback Passed:\n{_format_bullets(feedback)}\n"
                                    f"Hook: {script_res.hook}\n"
                                    f"Body: {script_res.body}\n"
                                    f"CTA: {script_res.cta}",
                                    agent="ScriptAgent",
                                )
                    except Exception as eval_err:
                        logger.warning(f"ViralEvaluator check skipped: {eval_err}")
        ctx.script = script_res

        db_script = DBScript(
            content_id=ctx.content_id,
            pipeline_run_id=ctx.pipeline_run_id,
            version=1,
            hook=script_res.hook,
            body=script_res.body,
            cta=script_res.cta,
            estimated_duration=script_res.estimated_duration,
            word_count=script_res.word_count,
            status="completed"
        )
        db.add(db_script)
        await db.commit()

    @retry_async(max_attempts=2, delay=1.0)
    async def _run_scenes_step(self, ctx: WorkflowContext, db: AsyncSession):
        await update_workflow_state(db, ctx.content_id, WorkflowState.SCENES)
        ctx.current_state = WorkflowState.SCENES
        await self._update_job_progress(db, ctx, 24, "SCENES")
        
        scene_model = self.model_router.route("scene", ctx.model_overrides)
        await self.model_manager.ensure_loaded(scene_model)
        agent = SceneAgent(model=scene_model)
        
        from app.services.visual_dna_service import VisualDNAService
        from app.services.editorial_memory import EditorialMemoryService
        editorial_guidelines = EditorialMemoryService.get_instance().get_editorial_guidelines()
        script_dict = ctx.script.model_dump() if ctx.script else {}
        strategy_dict = ctx.strategy.model_dump() if ctx.strategy else None
        requested_style = ctx.strategy_dna.get("visual_style_pack") if isinstance(ctx.strategy_dna, dict) else None
        resolved_style = VisualDNAService.choose_style_pack(
            ctx.title,
            requested_pack=requested_style,
            description=ctx.description,
            reel_format=ctx.reel_format,
        )
        async with self.semaphores.llm:
            async with AgentTracker(db, ctx.content_id, "SCENES", "SceneAgent", provider=compute_config.llm.provider, model=scene_model, pipeline_run_id=ctx.pipeline_run_id):
                scene_plan = await agent.plan_scenes(
                    script_data=script_dict,
                    platform=ctx.platform,
                    visual_style=resolved_style,
                    topic=ctx.title,
                    description=ctx.description,
                    strategy_data=strategy_dict,
                    reel_format=ctx.reel_format,
                    target_duration=ctx.target_duration,
                    editorial_guidelines=editorial_guidelines,
                )

                target_dur = ctx.target_duration or (ctx.script.estimated_duration if ctx.script else None)
                from app.core.config import settings
                if (
                    len(scene_plan.scenes) > 1
                    and not (ctx.reel_format == "quote_reel" and len(scene_plan.scenes) <= 2)
                    and getattr(settings, "ENABLE_STORY_DIRECTOR", True)
                    and not os.getenv("TESTING")
                ):
                    from app.services.story_director import StoryDirectorService
                    await log_manager.broadcast(
                        "Local Story Director: checking cause/effect, action contracts, and visual state continuity before media generation.",
                        agent="StoryDirector",
                    )
                    director = StoryDirectorService(model=scene_model)
                    scene_plan = await director.direct(
                        scene_plan=scene_plan,
                        script_data=script_dict,
                        topic=ctx.title,
                        description=ctx.description,
                        visual_style=resolved_style,
                        target_duration=target_dur,
                    )

        # Fail before media generation when the storyboard lacks consistency or coherent story arc.
        scene_plan.validate_consistency(target_duration=target_dur)
        scene_plan.validate_story_structure()
        ctx.scene_plan = scene_plan
        if _is_verbose_dev_logs():
            scene_blocks = []
            for sc in scene_plan.scenes:
                scene_blocks.append(
                    f"  [Scene {sc.scene_number} | {sc.duration}s | transition={sc.transition or 'none'} | sfx={sc.sound_effect or 'none'}]\n"
                    f"    Narration: {sc.narration}\n"
                    f"    On-screen Text: {sc.onscreen_text}\n"
                    f"    Visual Description: {sc.visual_description}\n"
                    f"    Visual Prompt: {sc.visual_prompt}"
                )
            await log_manager.broadcast(
                f"🎬 SceneAgent output -> Media & Render ({len(scene_plan.scenes)} scenes, style={resolved_style}, target={target_dur}s):\n"
                + "\n".join(scene_blocks),
                agent="SceneAgent",
            )

        for sc in scene_plan.scenes:
            db_scene = DBScene(
                content_id=ctx.content_id,
                pipeline_run_id=ctx.pipeline_run_id,
                scene_number=sc.scene_number,
                duration=sc.duration,
                narration=sc.narration,
                visual_description=sc.visual_description,
                visual_prompt=sc.visual_prompt,
                onscreen_text=sc.onscreen_text,
                transition=sc.transition,
                sound_effect=sc.sound_effect,
                status="completed"
            )
            db.add(db_scene)

        # Persist story_arc, narrative_beat, and continuity_anchor on Content.metadata_json
        # so resuming a run reconstructs the full StoryPlan without dropping continuity gates.
        get_fn = getattr(db, "get", None)
        db_content = None
        if callable(get_fn):
            res_or_coro = get_fn(DBContent, ctx.content_id)
            db_content = await res_or_coro if inspect.isawaitable(res_or_coro) else res_or_coro
        if isinstance(db_content, DBContent):
            meta = dict(db_content.metadata_json or {})
            if scene_plan.story_arc:
                meta["story_arc"] = scene_plan.story_arc
            meta["scene_story_meta"] = {
                str(sc.scene_number): {
                    "narrative_beat": getattr(sc, "narrative_beat", None),
                    "continuity_anchor": getattr(sc, "continuity_anchor", None),
                }
                for sc in scene_plan.scenes
            }
            db_content.metadata_json = meta
            ctx.strategy_dna = meta

        await db.commit()

    async def _run_media_step(self, ctx: WorkflowContext, db: AsyncSession):
        await update_workflow_state(db, ctx.content_id, WorkflowState.ASSETS)
        ctx.current_state = WorkflowState.ASSETS
        await self._update_job_progress(db, ctx, 30, "ASSETS")

        image_model = self.model_router.route("image", ctx.model_overrides)
        await self.model_manager.ensure_loaded(image_model)
        if ctx.enable_voice:
            voice_model = self.model_router.route("voice", ctx.model_overrides)
            await self.model_manager.ensure_loaded(voice_model)
        else:
            await log_manager.broadcast("Voice narration disabled — skipping TTS generation.", agent="ContentPipeline")

        db_scenes = await self._find_artifacts_list(
            db, DBScene, ctx.content_id, ctx.pipeline_run_id, "completed",
            order_by=DBScene.scene_number,
        )
        
        # Load existing assets to skip completed scene assets (scoped to this pipeline run when present)
        if ctx.pipeline_run_id:
            a_res = await db.execute(
                select(DBAsset).filter(
                    DBAsset.content_id == ctx.content_id,
                    DBAsset.pipeline_run_id == ctx.pipeline_run_id,
                    DBAsset.status == "completed",
                )
            )
        else:
            a_res = await db.execute(
                select(DBAsset).filter(DBAsset.content_id == ctx.content_id, DBAsset.status == "completed")
            )
        existing_assets = a_res.scalars().all()

        image_agent = ImageAgent()
        voice_agent = VoiceAgent()

        from app.services.visual_dna_service import VisualDNAService
        from app.services.broll_service import BRollService
        from app.services.auto_reframe import AutoReframeService

        broll_service = BRollService()
        requested_pack = ctx.strategy_dna.get("visual_style_pack") if isinstance(ctx.strategy_dna, dict) else None
        style_pack_name = VisualDNAService.choose_style_pack(
            ctx.title,
            requested_pack=requested_pack,
            description=ctx.description,
            reel_format=ctx.reel_format,
        )
        if _is_verbose_dev_logs():
            await log_manager.broadcast(
                f"🎨 Media setup: scenes={len(db_scenes)}, style_pack={style_pack_name}, voice={'enabled' if ctx.enable_voice else 'disabled'}",
                agent="ContentPipeline",
            )

        is_vertical_assets = str(ctx.platform or "shorts").lower() in {"shorts", "reels", "tiktok"}
        asset_w, asset_h = (1080, 1920) if is_vertical_assets else (1920, 1080)
        anchor_keyframe_path: Optional[str] = None

        async def _process_scene_assets(scene_num: int, scene_db_id: uuid.UUID, prompt: str, narration: str, scene_dur: float):
            await ensure_not_cancelled(str(ctx.content_id), db, ctx.pipeline_run_id)
            # Check B-roll anti-repetition matching
            should_broll, broll_clip = broll_service.should_use_broll(prompt)
            if should_broll and broll_clip:
                ctx.broll_assets[scene_num] = broll_clip.id

            # Enhance visual prompt with Visual DNA consistent styling
            dna_result = VisualDNAService.decorate_prompt(prompt, style_pack_name=style_pack_name)
            enhanced_prompt = dna_result.get("positive_prompt", prompt)
            neg_prompt = dna_result.get("negative_prompt") or ""
            scene_seed = (
                int(dna_result.get("seed", 42))
                + int(scene_num)
                + int(ctx.seed_offset or 0)
                + int(ctx.scene_seed_offsets.get(int(scene_num), 0) or 0)
            )

            # Check existing image asset
            existing_img = next((a for a in existing_assets if a.scene_id == scene_db_id and a.asset_type == "image" and os.path.exists(a.path) and os.path.getsize(a.path) > 100), None)
            if existing_img:
                img_path = existing_img.path
                img_provider = existing_img.provider or compute_config.image.provider
                img_model = existing_img.model or compute_config.image.model
            else:
                async with self.semaphores.image_gpu:
                    async with AgentTracker(db, ctx.content_id, "ASSETS_IMAGE", "ImageAgent", provider=compute_config.image.provider, model=compute_config.image.model, pipeline_run_id=ctx.pipeline_run_id):
                        if _is_verbose_dev_logs():
                            await log_manager.broadcast(
                                f"🖌️ Scene {scene_num} image prompt (style={style_pack_name}, comfyui={'yes' if ctx.comfyui_path else 'auto'}):\n"
                                f"  Raw Prompt: {prompt}\n"
                                f"  Decorated Prompt: {enhanced_prompt}",
                                agent="ImageAgent",
                            )
                        kontext_refs = _select_scene_reference_images(
                            ctx.reference_sheets,
                            f"{prompt} {narration}",
                        )
                        if not kontext_refs and scene_num > 1 and anchor_keyframe_path and os.path.isfile(anchor_keyframe_path):
                            kontext_refs = [anchor_keyframe_path]

                        img_path = None
                        img_provider = None
                        img_model = None
                        if kontext_refs and not os.getenv("TESTING"):
                            try:
                                from app.services.comfyui_service import ComfyUIService
                                k_res = await ComfyUIService(timeout_seconds=180.0).generate_kontext_keyframe(
                                    prompt=enhanced_prompt,
                                    reference_images=kontext_refs,
                                    width=asset_w,
                                    height=asset_h,
                                    seed=scene_seed,
                                    comfyui_path=ctx.comfyui_path,
                                )
                                if k_res and k_res.get("path") and os.path.isfile(str(k_res["path"])):
                                    img_path = k_res["path"]
                                    img_provider = k_res.get("provider") or "comfyui_kontext"
                                    img_model = k_res.get("model") or "flux1-dev-kontext"
                                    await log_manager.broadcast(
                                        f"🎨 Scene {scene_num}: Identity-locked Flux.1 Kontext keyframe ({os.path.basename(img_path)})",
                                        agent="ImageAgent",
                                    )
                            except Exception as k_exc:
                                logger.warning("Flux Kontext keyframe fallback to default ImageAgent for Scene %s: %s", scene_num, k_exc)

                        if not img_path:
                            if ctx.comfyui_path or neg_prompt or (asset_w, asset_h) != (1080, 1920):
                                img_path = await image_agent.generate_image(
                                    prompt=enhanced_prompt,
                                    width=asset_w,
                                    height=asset_h,
                                    comfyui_path=ctx.comfyui_path,
                                    negative_prompt=neg_prompt,
                                    seed=scene_seed,
                                )
                            else:
                                img_path = await image_agent.generate_image(prompt=enhanced_prompt)
                            raw_provider = getattr(getattr(image_agent, "service", None), "last_provider", None)
                            raw_model = getattr(getattr(image_agent, "service", None), "last_model", None)
                            img_provider = raw_provider if isinstance(raw_provider, str) and raw_provider else compute_config.image.provider
                            img_model = raw_model if isinstance(raw_model, str) and raw_model else compute_config.image.model
                        # Ensure vertical saliency framing for non-ComfyUI fallback images
                        if img_path and os.path.exists(img_path) and img_provider != "comfyui":
                            try:
                                AutoReframeService.reframe_image(img_path, img_path, target_resolution=(asset_w, asset_h))
                            except Exception:
                                pass
            
            # Check existing audio asset (only when voice narration is enabled and beat has spoken content)
            sc_dir = (ctx.scene_directions or {}).get(scene_num) or {}
            is_silent_beat = sc_dir.get("speech_type") == "none" or (
                bool(ctx.scene_directions) and not (narration or "").strip()
            )
            if not ctx.enable_voice or is_silent_beat:
                audio_path = None
                actual_duration = scene_dur
                return scene_num, scene_db_id, prompt, img_path, img_provider, img_model, audio_path, actual_duration, existing_img is not None, False

            existing_aud = next((a for a in existing_assets if a.scene_id == scene_db_id and a.asset_type == "audio" and os.path.exists(a.path) and os.path.getsize(a.path) > 100), None)
            if existing_aud:
                audio_path = existing_aud.path
                actual_duration = existing_aud.duration or scene_dur
            else:
                async with self.semaphores.tts:
                    async with AgentTracker(db, ctx.content_id, "ASSETS_VOICE", "VoiceAgent", provider=compute_config.tts.provider, model=compute_config.tts.model, pipeline_run_id=ctx.pipeline_run_id):
                        import re as _re
                        raw_narration = (narration or "").strip()
                        dir_speaker = str(sc_dir.get("speaker") or "").strip()
                        dir_speaker_l = dir_speaker.lower()
                        dir_speech_type = str(sc_dir.get("speech_type") or "").strip().lower()
                        voice_map = (ctx.strategy_dna or {}).get("voice_map") if isinstance(ctx.strategy_dna, dict) else None
                        _CHAR_VOICES = ("af_bella", "am_michael", "af_sky", "am_adam", "bf_emma", "bm_george")

                        def _pick_character_voice(sp_name: str, text_hint: str = "") -> str:
                            sp_l = (sp_name or "").strip().lower()
                            if isinstance(voice_map, dict) and sp_l and voice_map.get(sp_l):
                                return str(voice_map[sp_l])
                            if sp_l in {"she", "her", "woman", "girl", "female"} or _re.match(
                                r"^\s*(?:\[(?:she|her|woman|girl|female)[^\]]*\]|(?:she|her|woman|girl|female)\s*:)",
                                text_hint,
                                _re.IGNORECASE,
                            ):
                                return "af_heart"
                            if sp_l in {"he", "him", "man", "boy", "male"} or _re.match(
                                r"^\s*(?:\[(?:he|him|man|boy|male)[^\]]*\]|(?:he|him|man|boy|male)\s*:)",
                                text_hint,
                                _re.IGNORECASE,
                            ):
                                return "am_michael"
                            if sp_l and sp_l not in {"narrator", "none"}:
                                idx_v = sum(ord(ch) for ch in sp_l) % len(_CHAR_VOICES)
                                chosen = _CHAR_VOICES[idx_v]
                                if ctx.voice_name and chosen == ctx.voice_name:
                                    chosen = _CHAR_VOICES[(idx_v + 1) % len(_CHAR_VOICES)]
                                return chosen
                            return ctx.voice_name or "af_heart"

                        cleaned_base = _re.sub(r"\[[^\]]{1,40}\]", "", raw_narration).strip()
                        cleaned_base = _re.sub(r"^\s*[A-Za-z][A-Za-z0-9 _-]{0,24}\s*:\s*", "", cleaned_base).strip()

                        # Strip narrated attribution ("Pip screams from below, You're doing it!") when this beat is character dialogue
                        if (dir_speech_type == "dialogue" or (dir_speaker_l and dir_speaker_l not in {"none", "narrator"})):
                            m_attr = _re.match(
                                r"^[A-Z][A-Za-z0-9 _-]{0,24}\s+(?:says|said|whispers|whispered|screams|screamed|shouts|shouted|asks|asked|replies|replied|mutters|muttered|calls|called)[^,\":]{0,40}[,:]\s*(.+)$",
                                cleaned_base,
                                _re.IGNORECASE,
                            )
                            if m_attr and m_attr.group(1).strip():
                                cleaned_base = m_attr.group(1).strip().strip('"“”')

                        # Split mixed narrator + quoted dialogue into separate voices so characters aren't read by the narrator
                        speech_segments: list[tuple[str, Optional[str]]] = []
                        is_char_beat = bool(dir_speaker_l and dir_speaker_l not in {"none", "narrator"})
                        if not is_char_beat and _re.search(r'["“][^"”]{3,}["”]', cleaned_base):
                            parts = _re.split(r'(["“][^"”]{3,}["”])', cleaned_base)
                            for part in parts:
                                p_clean = part.strip()
                                if not p_clean:
                                    continue
                                if (p_clean.startswith('"') and p_clean.endswith('"')) or (p_clean.startswith("“") and p_clean.endswith("”")):
                                    quote_inner = p_clean[1:-1].strip()
                                    if quote_inner:
                                        speech_segments.append((quote_inner, _pick_character_voice("character", quote_inner)))
                                else:
                                    # Drop trailing attribution verb before quote (e.g. "Pip screams from below,")
                                    narr_part = _re.sub(
                                        r"\b(?:says|said|whispers|whispered|screams|screamed|shouts|shouted|asks|asked|replies|replied)\b[^,.]*[,:]?\s*$",
                                        "",
                                        p_clean,
                                        flags=_re.IGNORECASE,
                                    ).strip(" ,:")
                                    if narr_part:
                                        speech_segments.append((narr_part, ctx.voice_name))
                        elif cleaned_base:
                            v_chosen = _pick_character_voice(dir_speaker_l, raw_narration) if is_char_beat else ctx.voice_name
                            speech_segments.append((cleaned_base, v_chosen))

                        if not speech_segments:
                            audio_path = None
                        else:
                            delivery = str(sc_dir.get("delivery") or "auto")
                            pause_pre = int(sc_dir.get("pause_before_ms") or 0)
                            pause_post = int(sc_dir.get("pause_after_ms") or 0)
                            if len(speech_segments) == 1:
                                seg_text, seg_voice = speech_segments[0]
                                if _is_verbose_dev_logs():
                                    await log_manager.broadcast(
                                        f"🗣️ Scene {scene_num} TTS ({seg_voice or 'default'}, {delivery}): {seg_text}",
                                        agent="VoiceAgent",
                                    )
                                audio_path = await voice_agent.generate_voice(
                                    text=seg_text,
                                    voice=seg_voice,
                                    emotion=delivery,
                                    pause_before_ms=pause_pre,
                                    pause_after_ms=pause_post,
                                )
                            else:
                                seg_paths: list[str] = []
                                for s_idx, (seg_text, seg_voice) in enumerate(speech_segments):
                                    if _is_verbose_dev_logs():
                                        await log_manager.broadcast(
                                            f"🗣️ Scene {scene_num}.{s_idx + 1} TTS ({seg_voice or 'default'}, {delivery}): {seg_text}",
                                            agent="VoiceAgent",
                                        )
                                    sp_path = await voice_agent.generate_voice(
                                        text=seg_text,
                                        voice=seg_voice,
                                        emotion=delivery,
                                        pause_before_ms=(pause_pre if s_idx == 0 else 120),
                                        pause_after_ms=(pause_post if s_idx == len(speech_segments) - 1 else 120),
                                    )
                                    if sp_path and os.path.isfile(sp_path):
                                        seg_paths.append(sp_path)
                                if len(seg_paths) == 1:
                                    audio_path = seg_paths[0]
                                elif len(seg_paths) > 1:
                                    import subprocess as _sp
                                    from app.services.video_service import resolve_ffmpeg_exe
                                    from app.core.config import settings as _cfg
                                    out_mix = os.path.join(_cfg.ASSETS_DIR, "audio", f"sc{scene_num}_multi_{uuid.uuid4().hex[:8]}.wav")
                                    os.makedirs(os.path.dirname(out_mix), exist_ok=True)
                                    ff_cmd = [resolve_ffmpeg_exe(), "-y"]
                                    for p in seg_paths:
                                        ff_cmd.extend(["-i", p])
                                    fc = "".join(f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}];" for i in range(len(seg_paths)))
                                    fc += "".join(f"[a{i}]" for i in range(len(seg_paths))) + f"concat=n={len(seg_paths)}:v=0:a=1[outa]"
                                    ff_cmd.extend(["-filter_complex", fc, "-map", "[outa]", "-c:a", "pcm_s16le", out_mix])
                                    _sp.run(ff_cmd, check=True, stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=30)
                                    audio_path = out_mix
                                else:
                                    audio_path = None

                actual_duration = scene_dur
                if audio_path and os.path.exists(audio_path):
                    from app.services.video_service import probe_media_duration
                    probed = probe_media_duration(audio_path)
                    if probed > 0:
                        # Ensure scene duration covers spoken audio and preserves explicit target_duration when set
                        min_scene_dur = scene_dur if ctx.target_duration else 0.0
                        actual_duration = max(min_scene_dur, round(probed + 0.25, 2))

            return scene_num, scene_db_id, prompt, img_path, img_provider, img_model, audio_path, actual_duration, existing_img is not None, existing_aud is not None

        media_results = []
        if db_scenes:
            first_sc = db_scenes[0]
            first_res = await asyncio.gather(
                _process_scene_assets(
                    first_sc.scene_number,
                    first_sc.id,
                    first_sc.visual_prompt or f"Scene {first_sc.scene_number} for video about {ctx.title}",
                    first_sc.narration or ctx.title,
                    first_sc.duration,
                ),
                return_exceptions=True,
            )
            media_results.extend(first_res)
            if first_res and not isinstance(first_res[0], Exception):
                first_img = first_res[0][3]
                if first_img and os.path.isfile(str(first_img)):
                    anchor_keyframe_path = str(first_img)
            if len(db_scenes) > 1:
                rest_tasks = [
                    _process_scene_assets(
                        sc.scene_number,
                        sc.id,
                        sc.visual_prompt or f"Scene {sc.scene_number} for video about {ctx.title}",
                        sc.narration or ctx.title,
                        sc.duration,
                    )
                    for sc in db_scenes[1:]
                ]
                media_results.extend(await asyncio.gather(*rest_tasks, return_exceptions=True))

        first_error = None
        for res in media_results:
            if isinstance(res, Exception):
                if not first_error:
                    first_error = res
                continue

            scene_num, scene_db_id, prompt, img_path, img_provider, img_model, audio_path, actual_duration, had_img, had_aud = res
            prev_scene_data = dict(ctx.scene_assets.get(scene_num, {}))
            ctx.scene_assets[scene_num] = {}

            if not had_img and img_path:
                img_asset = DBAsset(
                    content_id=ctx.content_id,
                    scene_id=scene_db_id,
                    pipeline_run_id=ctx.pipeline_run_id,
                    asset_type="image",
                    path=img_path,
                    filename=os.path.basename(img_path),
                    mime_type="image/jpeg",
                    provider=img_provider,
                    model=img_model,
                    prompt=prompt,
                    status="completed"
                )
                db.add(img_asset)

            if img_path:
                status_tag = "REUSED" if had_img else "GENERATED"
                prompt_suffix = f": {prompt}" if _is_verbose_dev_logs() else ""
                await log_manager.broadcast(
                    f"🖼️ Scene {scene_num} image {status_tag} ({os.path.basename(img_path)}){prompt_suffix}",
                    agent="ImageAgent",
                    media_url=asset_url_for_path(img_path),
                    media_type="image",
                )

            if not had_aud and audio_path:
                audio_asset = DBAsset(
                    content_id=ctx.content_id,
                    scene_id=scene_db_id,
                    pipeline_run_id=ctx.pipeline_run_id,
                    asset_type="audio",
                    path=audio_path,
                    filename=os.path.basename(audio_path),
                    mime_type="audio/mp3",
                    duration=actual_duration,
                    provider=compute_config.tts.provider,
                    model=compute_config.tts.model,
                    status="completed"
                )
                db.add(audio_asset)

            existing_vid_asset = next(
                (
                    a
                    for a in existing_assets
                    if a.scene_id == scene_db_id
                    and a.asset_type == "scene_video"
                    and (not ctx.pipeline_run_id or a.pipeline_run_id == ctx.pipeline_run_id)
                    and os.path.exists(a.path)
                    and os.path.getsize(a.path) > 1000
                ),
                None,
            )
            scene_record = next((sc for sc in db_scenes if sc.scene_number == scene_num), None)
            prev_video_path = prev_scene_data.get("video_path")
            ctx.scene_assets[scene_num] = {
                "scene_id": scene_db_id,
                "duration": actual_duration,
                "onscreen_text": scene_record.onscreen_text if scene_record else None,
                "narration": scene_record.narration if scene_record else None,
                "sound_effect": scene_record.sound_effect if scene_record else None,
                "visual_prompt": scene_record.visual_prompt if scene_record else prompt,
                "image_path": img_path,
                "image_provider": img_provider,
                "audio_path": audio_path,
                "video_path": prev_video_path or (existing_vid_asset.path if existing_vid_asset else None),
                "video_prompt": prev_scene_data.get("video_prompt") or (existing_vid_asset.prompt if existing_vid_asset else None),
                "video_provider": prev_scene_data.get("video_provider") or (existing_vid_asset.provider if existing_vid_asset else None),
                "video_model": prev_scene_data.get("video_model") or (existing_vid_asset.model if existing_vid_asset else None),
                "video_seed": prev_scene_data.get("video_seed") if prev_scene_data.get("video_seed") is not None else (existing_vid_asset.seed if existing_vid_asset else None),
                "video_has_text": prev_scene_data.get("video_has_text") if "video_has_text" in prev_scene_data else (
                    (existing_vid_asset.metadata_json or {}).get("has_text")
                    if existing_vid_asset and isinstance(existing_vid_asset.metadata_json, dict)
                    else None
                ),
            }

        await db.commit()

        if first_error:
            raise first_error

    @staticmethod
    def _resolve_scene_display_text(
        ctx: WorkflowContext, data: Dict[str, Any], is_first_scene: bool = False
    ) -> Optional[str]:
        """Return burned-in quote/caption text when text overlay is enabled, with script fallback."""
        if not ctx.enable_text:
            return None
        text = data.get("onscreen_text") or (data.get("narration") if ctx.enable_voice else None)
        if not text and is_first_scene and ctx.script and getattr(ctx.script, "hook", None):
            text = ctx.script.hook
        return text

    async def _run_render_step(self, ctx: WorkflowContext, db: AsyncSession):
        await update_workflow_state(db, ctx.content_id, WorkflowState.RENDER)
        ctx.current_state = WorkflowState.RENDER
        await self._update_job_progress(db, ctx, 35, "RENDER · Preparing")
        
        video_model = self.model_router.route("video", ctx.model_overrides)
        await self.model_manager.ensure_loaded(video_model)

        # Cloud video providers generate the visual motion; ConGenAI still owns
        # narration/audio, concatenation, metadata, and QA locally.
        if video_model == "higgsfield-h3":
            return await self._run_higgsfield_render_step(ctx, db)
        if video_model in ("wan-2.2", "wan2.2"):
            return await self._run_wan_render_step(ctx, db)

        video_agent = VideoAgent()
        scene_video_paths = []

        sorted_scenes = sorted(ctx.scene_assets.keys())
        async with self.semaphores.ffmpeg:
            async with AgentTracker(db, ctx.content_id, "RENDER", "VideoAgent", provider="ffmpeg", model="local-h264", pipeline_run_id=ctx.pipeline_run_id):
                for sc_num in sorted_scenes:
                    await ensure_not_cancelled(str(ctx.content_id), db, ctx.pipeline_run_id)
                    data = ctx.scene_assets[sc_num]
                    img_path = data["image_path"]
                    audio_path = data["audio_path"]
                    display_text = self._resolve_scene_display_text(ctx, data, is_first_scene=(sc_num == sorted_scenes[0]))
                    duration = data.get("duration", 5.0)
                    if _is_verbose_dev_logs():
                        await log_manager.broadcast(
                            f"🎞️ Scene {sc_num}: assembling FFmpeg scene (dur={duration}s, overlay={display_text or '(none)'})",
                            agent="VideoAgent",
                        )

                    scene_vid = await video_agent.assemble_scene(
                        image_path=img_path,
                        audio_path=audio_path,
                        text=display_text,
                        duration=duration,
                        brand_handle=ctx.brand_handle or None,
                    )
                    scene_video_paths.append(scene_vid)
                    data["video_path"] = scene_vid

                final_path = await video_agent.assemble_final(scene_video_paths)
                final_path = await self._apply_continuous_bgm(ctx, video_agent, final_path)
        
        final_path = await self._apply_background_music(ctx, final_path)
        ctx.final_video_path = final_path

        final_asset = DBAsset(
            content_id=ctx.content_id,
            pipeline_run_id=ctx.pipeline_run_id,
            asset_type="video",
            path=final_path,
            filename=os.path.basename(final_path),
            mime_type="video/mp4",
            provider="ffmpeg",
            model="local-h264",
            status="completed"
        )
        db.add(final_asset)
        await db.commit()
        await db.refresh(final_asset)
        ctx.final_video_asset_id = final_asset.id

        await self._generate_render_thumbnails(ctx, db, sorted_scenes)

    async def _generate_render_thumbnails(self, ctx: WorkflowContext, db: AsyncSession, sorted_scenes: list):
        """Generate 3-way platform-aware thumbnail candidates using verified evidence."""
        try:
            from app.services.thumbnail_generator import ThumbnailGeneratorService
            from app.services.video_service import extract_video_frame
            from app.core.config import settings
            thumb_gen = ThumbnailGeneratorService()
            first_scene_img = None
            if ctx.final_video_path and os.path.exists(ctx.final_video_path):
                frame_out = os.path.join(settings.ASSETS_DIR, "thumbnails", f"frame_{uuid.uuid4().hex[:8]}.jpg")
                first_scene_img = extract_video_frame(ctx.final_video_path, frame_out, timestamp_seconds=1.5)
            if not first_scene_img:
                for sc_n in sorted_scenes:
                    candidate_img = ctx.scene_assets.get(sc_n, {}).get("image_path")
                    if candidate_img and os.path.exists(candidate_img):
                        first_scene_img = candidate_img
                        break

            if first_scene_img:
                verified_stat = None
                findings = []
                if ctx.research:
                    findings = getattr(ctx.research, "statistics", []) or getattr(ctx.research, "key_points", [])
                for finding in findings:
                    if any(c.isdigit() for c in finding) and len(finding) < 40:
                        verified_stat = finding
                        break
                if not verified_stat and ctx.strategy and getattr(ctx.strategy, "hook", None):
                    hook = ctx.strategy.hook
                    if any(c.isdigit() for c in hook) and len(hook) < 30:
                        verified_stat = hook

                target_res = (1280, 720) if ctx.platform and ctx.platform.lower() == "youtube" else (1080, 1920)
                candidates = thumb_gen.generate_3way_thumbnails(
                    base_image_path=first_scene_img,
                    headline=ctx.title,
                    verified_statistic=verified_stat,
                    target_resolution=target_res,
                )
                ctx.thumbnails = [c.model_dump() for c in candidates]
                if candidates:
                    thumb_asset = DBAsset(
                        content_id=ctx.content_id,
                        pipeline_run_id=ctx.pipeline_run_id,
                        asset_type="thumbnail",
                        path=candidates[0].image_path,
                        filename=os.path.basename(candidates[0].image_path),
                        mime_type="image/jpeg",
                        provider="pillow-generator",
                        model="vidiq-3way",
                        status="completed",
                    )
                    db.add(thumb_asset)
                    await db.commit()
                    await log_manager.broadcast(
                        f"🎯 Generated thumbnail candidate ({os.path.basename(candidates[0].image_path)})",
                        agent="ThumbnailGenerator",
                        media_url=asset_url_for_path(candidates[0].image_path),
                        media_type="image",
                    )
        except Exception as thumb_err:
            logger.warning(f"Thumbnail generation warning in pipeline: {thumb_err}")

    async def _apply_continuous_bgm(
        self,
        ctx: WorkflowContext,
        video_agent: VideoAgent,
        final_path: str,
    ) -> str:
        """Apply one continuous background music track across the entire concatenated video."""
        if not ctx.enable_music:
            return final_path
        if not final_path or not os.path.isfile(final_path):
            return final_path
        if os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
            return final_path

        from app.services.audio_design_service import resolve_or_generate_music_track
        from app.services.video_service import probe_media_duration

        total_dur = await asyncio.to_thread(probe_media_duration, final_path)
        if total_dur <= 0:
            total_dur = sum(float(v.get("duration") or 5.0) for v in ctx.scene_assets.values()) or 6.0

        mood = str((ctx.reel_direction or {}).get("music_mood") or "").lower()
        mood_to_style = {
            "playful_groove": "lofi_chill",
            "comedic_quirky": "lofi_chill",
            "warm_ambient": "lofi_chill",
            "tension_pulse": "epic_tension",
        }
        effective_music_style = ctx.music_style
        if (not effective_music_style or effective_music_style == "auto") and mood in mood_to_style:
            effective_music_style = mood_to_style[mood]

        music_cues = []
        cursor_s = 0.0
        for sc_num in sorted(ctx.scene_assets.keys()):
            dur_s = float((ctx.scene_assets[sc_num] or {}).get("duration") or 5.0)
            cue = str(((ctx.scene_directions or {}).get(sc_num) or {}).get("music_cue") or "").lower()
            if cue in {"drop_silence", "none", "sting", "build", "warm_groove", "tension_pulse"}:
                music_cues.append({"start": cursor_s, "end": cursor_s + dur_s, "cue": cue})
            cursor_s += dur_s

        bgm_path: Optional[str] = None
        if getattr(ctx, "music_engine", "comfyui") != "procedural" and not ctx.music_track:
            try:
                from app.services.comfyui_service import ComfyUIService
                score_prompt = ComfyUIService.build_music_prompt(
                    topic_hint=f"{ctx.title} {ctx.description} {mood}".strip(),
                    music_style=effective_music_style,
                    duration=total_dur,
                )
                comfy_music = ComfyUIService(timeout_seconds=180.0)
                score_res = await comfy_music.generate_music(
                    prompt=score_prompt,
                    duration=total_dur,
                    seed=int(ctx.seed_offset or 42) + 77,
                    comfyui_path=ctx.comfyui_path,
                    free_after=True,
                )
                bgm_path = score_res.get("path")
                if bgm_path:
                    await log_manager.broadcast(
                        f"🎵 [ComfyUI Music] Generated content-aware score ({score_res.get('model')}): {score_prompt[:90]}...",
                        agent="ContentPipeline",
                    )
            except Exception as music_exc:
                logger.warning("ComfyUI music score unavailable (%s); falling back to local procedural score.", music_exc)
                await log_manager.broadcast(
                    f"⚠️ [ComfyUI Music] Unavailable ({str(music_exc)[:120]}); using local procedural score.",
                    agent="ContentPipeline",
                )

        if not bgm_path:
            bgm_path = resolve_or_generate_music_track(
                music_style=effective_music_style,
                preferred_track=ctx.music_track,
                duration=total_dur,
                generate_fallback=True,
                topic_hint=f"{ctx.title} {ctx.description} {mood}".strip(),
            )
        if not bgm_path:
            return final_path

        try:
            mixed_path = await asyncio.to_thread(
                video_agent.service.mix_final_background_music,
                final_path,
                bgm_path,
                has_voice=bool(ctx.enable_voice or ctx.enable_sfx),
                music_cues=music_cues or None,
            )
            if mixed_path and mixed_path != final_path and os.path.exists(mixed_path) and os.path.exists(final_path):
                try:
                    os.remove(final_path)
                except OSError:
                    pass
            return mixed_path or final_path
        finally:
            # Clean up synthesized per-run WAV/MP3 after mixing it into the final video
            bname = os.path.basename(bgm_path)
            if (bname.startswith("bgm_pulse_") or bname.startswith("bgm_synth_") or bname.startswith("comfy_")) and os.path.exists(bgm_path):
                try:
                    os.remove(bgm_path)
                except OSError:
                    pass

    async def _run_wan_render_step(self, ctx: WorkflowContext, db: AsyncSession):
        service = WanVideoService()
        video_agent = VideoAgent()
        scene_video_paths = []
        sorted_scenes = sorted(ctx.scene_assets.keys())
        is_vertical = str(ctx.platform or "shorts").lower() in {"shorts", "reels", "tiktok"}
        aspect_ratio = "9:16" if is_vertical else "16:9"
        target_size = (1080, 1920) if is_vertical else (1920, 1080)

        from app.services.visual_dna_service import VisualDNAService
        requested_pack = ctx.strategy_dna.get("visual_style_pack") if isinstance(ctx.strategy_dna, dict) else None
        style_pack_name = VisualDNAService.choose_style_pack(
            ctx.title,
            requested_pack=requested_pack,
            description=ctx.description,
            reel_format=ctx.reel_format,
        )
        style_pack = VisualDNAService.get_style_pack(style_pack_name)
        caption_style = "quote_minimal" if ctx.reel_format == "quote_reel" else "kinetic"
        raw_cooldown = getattr(service, "scene_cooldown_seconds", 0)
        cooldown_secs = float(raw_cooldown) if isinstance(raw_cooldown, (int, float)) else 0.0
        rendered_any_scene = False

        async def _pause_gpu_cooldown(label: str, progress_pct: int) -> None:
            if cooldown_secs <= 0 or os.getenv("TESTING"):
                return
            try:
                import torch
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
            await self._update_job_progress(
                db, ctx, progress_pct,
                f"RENDER · GPU cooldown ({cooldown_secs:.0f}s)",
            )
            await log_manager.broadcast(
                f"❄️ {label}: GPU/PSU cooldown pause ({cooldown_secs:.0f}s)...",
                agent=video_agent_label,
            )
            remaining = float(cooldown_secs)
            while remaining > 0:
                await ensure_not_cancelled(str(ctx.content_id), db, ctx.pipeline_run_id)
                chunk = min(5.0, remaining)
                await asyncio.sleep(chunk)
                remaining -= chunk
            await ensure_not_cancelled(str(ctx.content_id), db, ctx.pipeline_run_id)

        from app.services.comfyui_service import ComfyUIService, workflow_has_video_output
        engine_pref = str(getattr(ctx, "video_engine", "auto") or "auto").lower()
        comfy_service = ComfyUIService(timeout_seconds=600.0) if (ctx.comfyui_path or engine_pref == "comfyui") else None
        use_comfy_video = False
        if engine_pref == "wan":
            use_comfy_video = False
        elif engine_pref == "comfyui":
            target_path = ctx.comfyui_path or "http://127.0.0.1:8188"
            if comfy_service is not None and (workflow_has_video_output(target_path) or await comfy_service.supports_video_generation(target_path)):
                use_comfy_video = True
                ctx.comfyui_path = target_path
            else:
                raise RuntimeError(f"ComfyUI video engine selected, but '{target_path}' has no video workflow or MiniMax H3 video capability.")
        elif ctx.comfyui_path and comfy_service is not None:
            use_comfy_video = workflow_has_video_output(ctx.comfyui_path) or await comfy_service.supports_video_generation(ctx.comfyui_path)

        video_agent_label = "ComfyUIVideoAgent" if use_comfy_video else "WanVideoAgent"
        video_engine_label = "ComfyUI MiniMax H3" if use_comfy_video else "Wan 2.2"

        try:
            async with self.semaphores.image_gpu:
                async with self.semaphores.ffmpeg:
                    async with AgentTracker(db, ctx.content_id, "RENDER", video_agent_label, provider=("comfyui" if use_comfy_video else "wan-diffusers"), model=("comfyui-minimax-h3" if use_comfy_video else service.model_id), pipeline_run_id=ctx.pipeline_run_id):
                        if not use_comfy_video and (ctx.comfyui_path or any(ctx.scene_assets[s].get("image_provider") == "comfyui" for s in sorted_scenes)):
                            try:
                                await ComfyUIService().free_vram(ctx.comfyui_path)
                            except Exception:
                                pass

                        total_scenes = max(1, len(sorted_scenes))
                        anchor_ref_image: Optional[str] = None
                        for idx, sc_num in enumerate(sorted_scenes):
                            await ensure_not_cancelled(str(ctx.content_id), db, ctx.pipeline_run_id)
                            scene_pct_start = 35 + int((idx / total_scenes) * 45)
                            scene_pct_end = 35 + int(((idx + 1) / total_scenes) * 45)
                            data = ctx.scene_assets[sc_num]
                            raw_prompt = data.get("visual_prompt") or data.get("narration") or ctx.title
                            dna = VisualDNAService.decorate_prompt(raw_prompt, style_pack_name=style_pack.name)
                            duration = max(1.0, float(data.get("duration") or 5.0))
                            total_seed_offset = int(ctx.seed_offset or 0) + int(ctx.scene_seed_offsets.get(int(sc_num), 0) or 0)
                            scene_seed = int(dna.get("seed", 42)) + int(sc_num) + total_seed_offset
                            cond_img_path = (
                                data.get("image_path")
                                if data.get("image_provider") in {"comfyui", "comfyui_kontext"} and data.get("image_path") and os.path.isfile(str(data.get("image_path")))
                                else None
                            )
                            if idx == 0 and cond_img_path and not anchor_ref_image:
                                anchor_ref_image = cond_img_path
                            display_text = self._resolve_scene_display_text(ctx, data, is_first_scene=(idx == 0))
                            brand_overlay = ctx.brand_handle or None
                            is_animated = VisualDNAService.is_animated_pack(style_pack.name)
                            sanitized_prompt = sanitize_video_prompt(
                                dna["positive_prompt"],
                                aspect_ratio=aspect_ratio,
                                is_animated=is_animated,
                            )
                            neg_prompt = dna.get("negative_prompt") or DEFAULT_NEGATIVE_PROMPT

                            # Reuse only when prompt, renderer provenance, text mode, and seed match this scene.
                            existing_scene_vid = data.get("video_path")
                            seed_matches = (
                                data.get("video_seed") == scene_seed
                                or (data.get("video_seed") is None and total_seed_offset == 0)
                            )
                            text_matches = (
                                data.get("video_has_text") is None
                                or bool(data.get("video_has_text")) == bool(display_text)
                            )
                            expected_provider = "comfyui" if use_comfy_video else "wan-diffusers"
                            reusable = (
                                existing_scene_vid
                                and os.path.isfile(existing_scene_vid)
                                and os.path.getsize(existing_scene_vid) > 1000
                                and data.get("video_prompt") == sanitized_prompt
                                and data.get("video_provider") == expected_provider
                                and (use_comfy_video or data.get("video_model") == service.model_id)
                                and seed_matches
                                and text_matches
                            )
                            if reusable:
                                await self._update_job_progress(
                                    db, ctx, scene_pct_end,
                                    f"RENDER · Scene {idx + 1}/{total_scenes} (cached)",
                                )
                                await log_manager.broadcast(
                                    f"⏩ Scene {sc_num}: reusing verified {video_engine_label} clip (prompt/model match)",
                                    agent=video_agent_label,
                                )
                                scene_video_paths.append(existing_scene_vid)
                                continue
                            await self._update_job_progress(
                                db, ctx, scene_pct_start,
                                f"RENDER · Scene {idx + 1}/{total_scenes} (rendering)",
                            )
                            if existing_scene_vid:
                                await log_manager.broadcast(
                                    f"♻️ Scene {sc_num}: cached clip is stale or lacks provenance; regenerating.",
                                    agent=video_agent_label,
                                )
                            if _is_verbose_dev_logs():
                                mode_label = "ComfyUI MiniMax H3" if use_comfy_video else ("Wan 2.2 TI2V (ComfyUI keyframe)" if cond_img_path else "Wan 2.2")
                                await log_manager.broadcast(
                                    f"🎞️ Scene {sc_num}: {mode_label} render starting (style={style_pack.name}, seed={scene_seed}, {aspect_ratio}, dur={min(duration, 5.0):.1f}s)\n"
                                    f"  Raw Visual Prompt: {raw_prompt}\n"
                                    f"  Final Video Prompt: {sanitized_prompt}\n"
                                    f"  Negative Prompt: {neg_prompt}\n"
                                    f"  Overlay Text: {display_text or '(none)'}",
                                    agent=video_agent_label,
                                )
                            else:
                                await log_manager.broadcast(
                                    f"🎞️ Scene {sc_num}: generating clip (seed={scene_seed}, {aspect_ratio})",
                                    agent=video_agent_label,
                                )
                            if use_comfy_video and comfy_service is not None:
                                scene_refs = _select_scene_reference_images(
                                    ctx.reference_sheets,
                                    f"{raw_prompt} {data.get('visual_description') or ''} {data.get('narration') or ''}",
                                )
                                if not scene_refs and anchor_ref_image and idx > 0:
                                    scene_refs = [anchor_ref_image]
                                h3_prompt = VisualDNAService.append_minimax_audio_line(
                                    sanitized_prompt,
                                    dialogue_line=(data.get("narration") or ""),
                                    allow_spoken=(not ctx.enable_voice and ctx.reel_format != "quote_reel"),
                                )
                                result = await comfy_service.generate_video(
                                    prompt=h3_prompt,
                                    negative_prompt=neg_prompt,
                                    width=target_size[0],
                                    height=target_size[1],
                                    duration=min(duration, 6.0),
                                    seed=scene_seed,
                                    image_path=cond_img_path,
                                    reference_images=scene_refs or None,
                                    comfyui_path=ctx.comfyui_path,
                                    cancel_check=lambda: is_cancelled_sync(str(ctx.content_id)),
                                    free_after=(idx == total_scenes - 1),
                                )
                            else:
                                wan_progress_cb = self._make_wan_step_callback(
                                    ctx,
                                    scene_pct_start,
                                    scene_pct_end,
                                    f"RENDER · Scene {idx + 1}/{total_scenes}",
                                )
                                gen_kwargs: Dict[str, Any] = {
                                    "prompt": sanitized_prompt,
                                    "duration": min(duration, 5.0),
                                    "aspect_ratio": aspect_ratio,
                                    "seed": scene_seed,
                                    "negative_prompt": neg_prompt,
                                    "cancel_check": (lambda: is_cancelled_sync(str(ctx.content_id))),
                                    "progress_callback": wan_progress_cb,
                                }
                                if cond_img_path:
                                    gen_kwargs["image_path"] = cond_img_path
                                result = await service.generate(**gen_kwargs)
                            await self._update_job_progress(
                                db, ctx, scene_pct_end,
                                f"RENDER · Scene {idx + 1}/{total_scenes} done",
                            )
                            raw_wan_vid = result["path"]
                            scene_vid = raw_wan_vid
                            extracted = None
                            try:
                                from app.services.video_service import extract_video_frame
                                from app.core.config import settings
                                preview_prefix = "comfy_sc" if use_comfy_video else "wan_sc"
                                preview_path = os.path.join(
                                    settings.ASSETS_DIR,
                                    "thumbnails",
                                    f"{preview_prefix}{sc_num}_{uuid.uuid4().hex[:6]}.jpg",
                                )
                                extracted = extract_video_frame(scene_vid, preview_path, timestamp_seconds=0.5)
                                if extracted:
                                    await log_manager.broadcast(
                                        f"✅ Scene {sc_num} {video_engine_label} keyframe ({os.path.basename(scene_vid)}, {result.get('width')}x{result.get('height')})",
                                        agent=video_agent_label,
                                        media_url=asset_url_for_path(extracted),
                                        media_type="image",
                                    )
                            except Exception:
                                pass
                            scene_sfx_path = None
                            if ctx.enable_sfx and not os.getenv("TESTING"):
                                try:
                                    from app.services.audio_design_service import render_scene_sfx
                                    sc_sfx_cue = (data.get("sound_effect") or "").strip()
                                    if sc_sfx_cue:
                                        scene_sfx_path = render_scene_sfx(
                                            sound_effect=sc_sfx_cue,
                                            visual_prompt="",
                                            duration=duration,
                                            seed=scene_seed,
                                        )
                                except Exception:
                                    scene_sfx_path = None

                            try:
                                sc_dir = (ctx.scene_directions or {}).get(sc_num) or {}
                                scene_vid = await asyncio.to_thread(
                                    video_agent.service.mux_audio,
                                    scene_vid,
                                    data.get("audio_path"),
                                    duration,
                                    display_text,
                                    target_size,
                                    caption_style=caption_style,
                                    brand_handle=brand_overlay,
                                    sfx_path=scene_sfx_path,
                                    sfx_volume=(float(sc_dir["sfx_volume"]) if sc_dir.get("sfx_volume") is not None else 0.32),
                                    sfx_offset_s=(float(sc_dir["sfx_offset_s"]) if sc_dir.get("sfx_offset_s") is not None else 0.0),
                                )
                            finally:
                                if scene_sfx_path and os.path.basename(scene_sfx_path).startswith("sfx_sc_") and os.path.exists(scene_sfx_path):
                                    try:
                                        os.remove(scene_sfx_path)
                                    except OSError:
                                        pass
                            if (
                                scene_vid
                                and scene_vid != raw_wan_vid
                                and os.path.exists(scene_vid)
                                and os.path.exists(raw_wan_vid)
                            ):
                                try:
                                    os.remove(raw_wan_vid)
                                except OSError:
                                    pass
                            data["video_path"] = scene_vid
                            data["video_prompt"] = sanitized_prompt
                            data["video_provider"] = expected_provider
                            data["video_model"] = result.get("model") or service.model_id
                            data["video_seed"] = scene_seed
                            data["video_has_text"] = bool(display_text)
                            scene_video_paths.append(scene_vid)

                            if data.get("scene_id"):
                                scene_row = await db.get(DBScene, data["scene_id"])
                                if scene_row:
                                    scene_meta = {"has_text": bool(display_text)}
                                    if extracted:
                                        scene_meta["preview_thumbnail"] = extracted
                                    scene_asset = DBAsset(
                                        content_id=ctx.content_id,
                                        scene_id=data["scene_id"],
                                        pipeline_run_id=ctx.pipeline_run_id,
                                        asset_type="scene_video",
                                        path=scene_vid,
                                        filename=os.path.basename(scene_vid),
                                        mime_type="video/mp4",
                                        duration=duration,
                                        provider=expected_provider,
                                        model=result.get("model") or service.model_id,
                                        prompt=sanitized_prompt,
                                        seed=scene_seed,
                                        status="completed",
                                        metadata_json=scene_meta,
                                    )
                                    db.add(scene_asset)
                                    await db.commit()

                            rendered_any_scene = True
                            if idx < total_scenes - 1:
                                await _pause_gpu_cooldown(f"Scene {sc_num}", scene_pct_end)

                        await ensure_not_cancelled(str(ctx.content_id), db, ctx.pipeline_run_id)
        finally:
            service.unload()

        review_enabled = bool(
            getattr(__import__("app.core.config", fromlist=["settings"]).settings, "ENABLE_RENDERED_SCENE_REVIEW", False)
            and not os.getenv("TESTING")
        )
        if rendered_any_scene and review_enabled:
            await _pause_gpu_cooldown("Pre-review", 79)

        # Review the actual rendered clips with local Ollama vision after Wan releases VRAM.
        # Failed clips are selectively regenerated once; unrelated scenes are kept intact.
        if review_enabled:
            from app.services.rendered_scene_review import RenderedSceneReviewService
            reviewer = RenderedSceneReviewService()
            previous_path = None
            reviewed_paths = []
            plan_scenes_by_num = {
                int(s.scene_number): s for s in (ctx.scene_plan.scenes if ctx.scene_plan else [])
            }
            continuity_contract_dict = (
                ctx.scene_plan.continuity_contract.model_dump()
                if ctx.scene_plan and getattr(ctx.scene_plan, "continuity_contract", None)
                else {
                    "character_identity": ctx.title or "",
                    "environment": (ctx.description or ctx.title or "")[:260],
                    "props_and_clothing": style_pack.name,
                    "screen_direction": "Consistent forward narrative progression",
                    "story_beats_summary": [
                        f"Scene {s.scene_number} ({s.narrative_beat or 'beat'}): {s.visual_description or s.narration}"[:160]
                        for s in (ctx.scene_plan.scenes if ctx.scene_plan else [])
                    ],
                }
            )
            for idx, sc_num in enumerate(sorted_scenes):
                await ensure_not_cancelled(str(ctx.content_id), db, ctx.pipeline_run_id)
                rev_pct = 80 + int((idx / max(1, len(sorted_scenes))) * 8)
                await self._update_job_progress(
                    db, ctx, rev_pct,
                    f"RENDER · Reviewing Scene {idx + 1}/{len(sorted_scenes)}",
                )
                data = ctx.scene_assets[sc_num]
                plan_scene = plan_scenes_by_num.get(int(sc_num))
                scene_beat = (data.get("narrative_beat") or (plan_scene.narrative_beat if plan_scene else "") or "").strip()
                scene_outcome = (
                    (plan_scene.expected_outcome if plan_scene else None)
                    or (plan_scene.visual_description if plan_scene else None)
                    or data.get("narration")
                    or ""
                )
                current_path = data.get("video_path") or (
                    scene_video_paths[idx] if idx < len(scene_video_paths) else None
                )
                if not current_path or not os.path.exists(current_path):
                    raise RuntimeError(
                        f"Scene {sc_num} video path is missing before rendered-scene review."
                    )
                review = await reviewer.review_clip(
                    video_path=current_path,
                    scene_number=int(sc_num),
                    narration=data.get("narration") or "",
                    visual_prompt=data.get("visual_prompt") or ctx.title,
                    previous_video_path=previous_path,
                    previous_scene_number=(int(sorted_scenes[idx - 1]) if idx > 0 else None),
                    topic=ctx.title or "",
                    onscreen_text=data.get("onscreen_text") or "",
                    continuity_contract=continuity_contract_dict,
                    narrative_beat=scene_beat,
                    intended_outcome=str(scene_outcome),
                )
                await log_manager.broadcast(
                    f"{'✅' if review.get('passed') else '⚠️'} Scene {sc_num} rendered review: "
                    f"{review.get('score', 0):.0f}/100 — {review.get('summary', 'review complete')}",
                    agent="RenderedSceneReview",
                )
                if not review.get("passed"):
                    correction = (review.get("repair_prompt") or "").strip()
                    if not correction:
                        raise RuntimeError(
                            f"Rendered scene review rejected Scene {sc_num} with no repair prompt "
                            f"({float(review.get('score') or 0.0):.0f}/100): "
                            f"{review.get('summary', 'visual mismatch')}"
                        )

                    # Replace overloaded failed prompt with the focused single-shot repair prompt + continuity anchor.
                    anchor_hint = (
                        (plan_scene.continuity_anchor if plan_scene else None)
                        or continuity_contract_dict.get("character_identity")
                        or ""
                    ).strip()
                    env_hint = (continuity_contract_dict.get("environment") or "").strip()
                    continuity_suffix = ", ".join(p for p in (anchor_hint[:100], env_hint[:100]) if p)
                    repair_prompt = (
                        f"{correction}. "
                        + (f"Preserve {continuity_suffix}. " if continuity_suffix else "")
                        + "Single continuous shot, clear subject motion, avoid repeating the previous scene."
                    )
                    base_seed = int(data.get("video_seed") or style_pack.default_seed)
                    max_scene_retries = 3
                    retry_path = None
                    retry_review = {}
                    for retry_attempt in range(1, max_scene_retries + 1):
                        dna = VisualDNAService.decorate_prompt(repair_prompt, style_pack_name=style_pack.name)
                        repaired_prompt = sanitize_video_prompt(
                            dna["positive_prompt"], aspect_ratio=aspect_ratio,
                            is_animated=VisualDNAService.is_animated_pack(style_pack.name),
                        )
                        retry_seed = base_seed + 7919 * (int(sc_num) + retry_attempt)
                        await _pause_gpu_cooldown(f"Scene {sc_num} retry {retry_attempt}/{max_scene_retries}", rev_pct)
                        await log_manager.broadcast(
                            f"♻️ Scene {sc_num}: selective {video_engine_label} retry {retry_attempt}/{max_scene_retries} ({repair_prompt[:110]}...)",
                            agent="RenderedSceneReview",
                        )
                        await self._update_job_progress(
                            db, ctx, rev_pct,
                            f"RENDER · Retrying Scene {idx + 1}/{len(sorted_scenes)} ({retry_attempt}/{max_scene_retries})",
                        )
                        retry_cond_img = (
                            data.get("image_path")
                            if data.get("image_provider") == "comfyui" and data.get("image_path") and os.path.isfile(str(data.get("image_path")))
                            else None
                        )
                        if use_comfy_video and comfy_service is not None:
                            retry_refs = _select_scene_reference_images(
                                ctx.reference_sheets,
                                f"{repair_prompt} {data.get('visual_description') or ''} {data.get('narration') or ''}",
                            )
                            h3_retry_prompt = VisualDNAService.append_minimax_audio_line(
                                repaired_prompt,
                                dialogue_line=(data.get("narration") or ""),
                                allow_spoken=(not ctx.enable_voice and ctx.reel_format != "quote_reel"),
                            )
                            retry_result = await comfy_service.generate_video(
                                prompt=h3_retry_prompt,
                                negative_prompt=dna.get("negative_prompt") or DEFAULT_NEGATIVE_PROMPT,
                                width=target_size[0],
                                height=target_size[1],
                                duration=min(max(1.0, float(data.get("duration") or 5.0)), 6.0),
                                seed=retry_seed,
                                image_path=retry_cond_img,
                                reference_images=retry_refs or None,
                                comfyui_path=ctx.comfyui_path,
                                cancel_check=lambda: is_cancelled_sync(str(ctx.content_id)),
                                free_after=True,
                            )
                        else:
                            retry_cb = self._make_wan_step_callback(
                                ctx,
                                rev_pct,
                                min(88, rev_pct + 4),
                                f"RENDER · Retrying Scene {idx + 1}/{len(sorted_scenes)} ({retry_attempt}/{max_scene_retries})",
                            )
                            retry_gen_kwargs: Dict[str, Any] = {
                                "prompt": repaired_prompt,
                                "duration": min(max(1.0, float(data.get("duration") or 5.0)), 5.0),
                                "aspect_ratio": aspect_ratio,
                                "seed": retry_seed,
                                "negative_prompt": dna.get("negative_prompt") or DEFAULT_NEGATIVE_PROMPT,
                                "cancel_check": (lambda: is_cancelled_sync(str(ctx.content_id))),
                                "progress_callback": retry_cb,
                            }
                            if retry_cond_img:
                                retry_gen_kwargs["image_path"] = retry_cond_img
                            retry_result = await service.generate(**retry_gen_kwargs)
                            service.unload()
                        raw_retry_vid = retry_result["path"]
                        retry_sfx_path = None
                        if ctx.enable_sfx and not os.getenv("TESTING"):
                            try:
                                from app.services.audio_design_service import render_scene_sfx
                                retry_sfx_path = render_scene_sfx(
                                    sound_effect=data.get("sound_effect") or "",
                                    visual_prompt=repair_prompt,
                                    duration=float(data.get("duration") or 5.0),
                                    seed=retry_seed,
                                )
                            except Exception:
                                retry_sfx_path = None
                        try:
                            retry_path = await asyncio.to_thread(
                                video_agent.service.mux_audio,
                                raw_retry_vid, data.get("audio_path"), data.get("duration"),
                                self._resolve_scene_display_text(ctx, data, is_first_scene=(idx == 0)),
                                target_size, caption_style=caption_style,
                                brand_handle=(ctx.brand_handle or None),
                                sfx_path=retry_sfx_path,
                            )
                        finally:
                            if retry_sfx_path and os.path.basename(retry_sfx_path).startswith("sfx_sc_") and os.path.exists(retry_sfx_path):
                                try:
                                    os.remove(retry_sfx_path)
                                except OSError:
                                    pass
                        if retry_path and retry_path != raw_retry_vid and os.path.isfile(retry_path) and os.path.isfile(raw_retry_vid):
                            try:
                                os.remove(raw_retry_vid)
                            except OSError:
                                pass
                        retry_review = await reviewer.review_clip(
                            video_path=retry_path,
                            scene_number=int(sc_num),
                            narration=data.get("narration") or "",
                            visual_prompt=repair_prompt,
                            previous_video_path=previous_path,
                            previous_scene_number=(int(sorted_scenes[idx - 1]) if idx > 0 else None),
                            topic=ctx.title or "",
                            onscreen_text=data.get("onscreen_text") or "",
                            continuity_contract=continuity_contract_dict,
                            narrative_beat=scene_beat,
                            intended_outcome=str(scene_outcome),
                        )
                        if retry_review.get("passed"):
                            break
                        if retry_path and retry_path != current_path and os.path.isfile(retry_path):
                            try:
                                os.remove(retry_path)
                            except OSError:
                                pass
                        next_corr = (retry_review.get("repair_prompt") or retry_review.get("summary") or correction).strip()
                        repair_prompt = (
                            f"{next_corr}. "
                            + (f"Preserve {continuity_suffix}. " if continuity_suffix else "")
                            + "Single continuous shot, clear subject motion, avoid repeating the previous scene."
                        )

                    retry_score = float(retry_review.get("score") or 0.0)
                    if not retry_review.get("passed"):
                        raise RuntimeError(
                            f"Scene {sc_num} still fails rendered-scene review after {max_scene_retries} selective retries "
                            f"({retry_score:.0f}/100): "
                            f"{retry_review.get('summary', 'visual mismatch')}"
                        )

                    old_path = current_path
                    data["video_path"] = retry_path
                    data["video_prompt"] = repaired_prompt
                    data["video_seed"] = retry_seed
                    current_path = retry_path
                    if old_path and old_path != retry_path and os.path.isfile(old_path):
                        try:
                            os.remove(old_path)
                        except OSError:
                            pass
                    if data.get("scene_id"):
                        db.add(DBAsset(
                            content_id=ctx.content_id, scene_id=data["scene_id"],
                            pipeline_run_id=ctx.pipeline_run_id, asset_type="scene_video",
                            path=retry_path, filename=os.path.basename(retry_path), mime_type="video/mp4",
                            duration=float(data.get("duration") or 5.0), provider="wan-diffusers",
                            model=service.model_id, prompt=repaired_prompt, seed=retry_seed,
                            status="completed", metadata_json={"rendered_scene_review_retry": True},
                        ))
                        await db.commit()
                reviewed_paths.append(current_path)
                previous_path = current_path
            scene_video_paths = reviewed_paths

        await self._update_job_progress(db, ctx, 89, "RENDER · Assembling final video")
        final_path = await video_agent.assemble_final(scene_video_paths)
        await self._update_job_progress(db, ctx, 92, "RENDER · Mixing music & thumbnails")
        final_path = await self._apply_continuous_bgm(ctx, video_agent, final_path)

        final_path = await self._apply_background_music(ctx, final_path)

        if review_enabled:
            from app.services.rendered_scene_review import RenderedSceneReviewService
            auditor = RenderedSceneReviewService()
            total_dur = sum(float(ctx.scene_assets[s].get("duration") or 5.0) for s in sorted_scenes)
            scenes_summary = [
                {
                    "scene_number": int(s),
                    "narrative_beat": ctx.scene_assets[s].get("narrative_beat") or "",
                    "narration": (ctx.scene_assets[s].get("narration") or "")[:140],
                    "visual_prompt": (ctx.scene_assets[s].get("visual_prompt") or "")[:160],
                }
                for s in sorted_scenes
            ]
            audit = await auditor.audit_final_video(
                final_video_path=final_path,
                topic=ctx.title or "",
                story_arc=(ctx.scene_plan.story_arc if ctx.scene_plan else "") or "",
                continuity_contract=(
                    ctx.scene_plan.continuity_contract.model_dump()
                    if ctx.scene_plan and getattr(ctx.scene_plan, "continuity_contract", None)
                    else None
                ),
                scenes_summary=scenes_summary,
                total_duration=total_dur,
            )
            await log_manager.broadcast(
                f"{'✅' if audit.get('passed') else '❌'} Final-video story audit: "
                f"story={audit.get('score', 0):.0f}/100, continuity={audit.get('continuity_score', 0):.0f}/100 — {audit.get('summary', '')}",
                agent="FinalStoryAudit",
            )
            if not audit.get("passed"):
                gaps = "; ".join(audit.get("story_gaps") or [])
                raise RuntimeError(
                    f"Final-video story audit rejected assembled video "
                    f"(story={audit.get('score', 0):.0f}/100, continuity={audit.get('continuity_score', 0):.0f}/100): "
                    f"{audit.get('summary', '')}" + (f" [{gaps}]" if gaps else "")
                )

        ctx.final_video_path = final_path
        final_asset = DBAsset(
            content_id=ctx.content_id,
            pipeline_run_id=ctx.pipeline_run_id,
            asset_type="video",
            path=final_path,
            filename=os.path.basename(final_path),
            mime_type="video/mp4",
            provider="wan-diffusers",
            model=service.model_id,
            status="completed",
            metadata_json={
                "provider": "wan-diffusers",
                "mode": "per-scene",
                "aspect_ratio": aspect_ratio,
                "audio_muxed_locally": True,
                "has_burned_text": bool(ctx.enable_text),
                "has_burned_watermark": bool(ctx.brand_handle),
            },
        )
        db.add(final_asset)
        await db.commit()
        await db.refresh(final_asset)
        ctx.final_video_asset_id = final_asset.id

        await self._generate_render_thumbnails(ctx, db, sorted_scenes)

    async def _run_higgsfield_render_step(self, ctx: WorkflowContext, db: AsyncSession):
        service = HiggsfieldVideoService()
        video_agent = VideoAgent()
        scene_video_paths = []
        sorted_scenes = sorted(ctx.scene_assets.keys())

        async with self.semaphores.ffmpeg:
            async with AgentTracker(db, ctx.content_id, "RENDER", "HiggsfieldVideoAgent", provider="higgsfield", model=service.model, pipeline_run_id=ctx.pipeline_run_id):
                for sc_num in sorted_scenes:
                    await ensure_not_cancelled(str(ctx.content_id), db, ctx.pipeline_run_id)
                    data = ctx.scene_assets[sc_num]
                    prompt = data.get("visual_prompt") or data.get("narration") or ctx.title
                    duration = max(5, min(15, int(round(data.get("duration", 5.0)))))
                    if _is_verbose_dev_logs():
                        await log_manager.broadcast(
                            f"🎞️ Scene {sc_num}: Higgsfield render (dur={duration}s)\n  Prompt: {prompt}",
                            agent="HiggsfieldVideoAgent",
                        )
                    result = await service.generate(prompt=prompt, duration=duration, aspect_ratio="9:16" if str(ctx.platform).lower() in {"shorts", "reels", "tiktok"} else "16:9")
                    scene_vid = result["path"]
                    if data.get("audio_path"):
                        scene_vid = await asyncio.to_thread(video_agent.service.mux_audio, scene_vid, data["audio_path"], data.get("duration"))
                    data["video_path"] = scene_vid
                    scene_video_paths.append(scene_vid)

                final_path = await video_agent.assemble_final(scene_video_paths)
                final_path = await self._apply_continuous_bgm(ctx, video_agent, final_path)

        final_path = await self._apply_background_music(ctx, final_path)
        ctx.final_video_path = final_path
        final_asset = DBAsset(
            content_id=ctx.content_id,
            pipeline_run_id=ctx.pipeline_run_id,
            asset_type="video",
            path=final_path,
            filename=os.path.basename(final_path),
            mime_type="video/mp4",
            provider="higgsfield",
            model=service.model,
            status="completed",
            metadata_json={"provider": "higgsfield", "mode": "per-scene", "audio_muxed_locally": True},
        )
        db.add(final_asset)
        await db.commit()
        await db.refresh(final_asset)
        ctx.final_video_asset_id = final_asset.id

    async def _run_quality_step(self, ctx: WorkflowContext, db: AsyncSession):
        await update_workflow_state(db, ctx.content_id, WorkflowState.QUALITY_CHECK)
        ctx.current_state = WorkflowState.QUALITY_CHECK
        await self._update_job_progress(db, ctx, 95, "QUALITY_CHECK")

        async with self.semaphores.qa:
            async with AgentTracker(db, ctx.content_id, "QUALITY_CHECK", "QualityAgent", provider="internal", model="evaluator-v1", pipeline_run_id=ctx.pipeline_run_id):
                if ctx.enable_voice and (ctx.enable_music or ctx.enable_sfx):
                    eval_audio_mode = "hybrid"
                elif ctx.enable_voice:
                    eval_audio_mode = "narration-led"
                elif ctx.enable_music or ctx.enable_sfx:
                    eval_audio_mode = "music-led"
                else:
                    eval_audio_mode = "silent"
                story_brief = f"{ctx.title}. {ctx.description}".strip(". ") if ctx.title else ctx.description
                quality_res = await self.quality_agent.evaluate(
                    script=ctx.script,
                    scene_plan=ctx.scene_plan,
                    scene_assets=ctx.scene_assets,
                    final_video_path=ctx.final_video_path,
                    research=ctx.research,
                    description=story_brief,
                    require_audio=(eval_audio_mode != "silent"),
                    audio_mode=eval_audio_mode,
                    background_music_path=(ctx.background_music_path if not ctx.enable_voice else None),
                    require_narration=ctx.enable_voice,
                )
        ctx.quality_result = quality_res
        if _is_verbose_dev_logs():
            status_word = "PASSED" if quality_res.passed else "FAILED"
            await log_manager.broadcast(
                f"🛡️ QualityAgent {status_word} — overall={quality_res.overall_score} "
                f"(story={quality_res.story_score}, script={quality_res.script_score}, audio={quality_res.audio_score}, video={quality_res.video_score}, visual={quality_res.visual_score}, audio_mode={quality_res.audio_mode})\n"
                f"Feedback:\n{_format_bullets(quality_res.feedback)}\n"
                f"Suggestions:\n{_format_bullets(quality_res.suggestions)}",
                agent="QualityAgent",
            )
        if not quality_res.passed:
            failure_markers = ("failed", "below", "missing", "rejected", "dropped", "unrelated", "weak", "error", "mismatch", "static")
            ordered_feedback = sorted(
                quality_res.feedback or [],
                key=lambda item: (0 if any(m in item.lower() for m in failure_markers) else 1),
            )
            score_prefix = f"overall={quality_res.overall_score} (story={quality_res.story_score}, visual={quality_res.visual_score})"
            err_reasons = ", ".join(ordered_feedback) if ordered_feedback else score_prefix
            raise RuntimeError(f"Quality check rejected render [{score_prefix}]: {err_reasons}")


