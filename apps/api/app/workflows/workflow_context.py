from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List
import uuid
from app.workflows.workflow_state import WorkflowState
from app.models.ai_contracts import ResearchResult, StrategyResult, ScriptResult, ScenePlan, QualityResult

@dataclass
class WorkflowContext:
    content_id: uuid.UUID
    current_state: WorkflowState = WorkflowState.IDEA
    idea_id: Optional[uuid.UUID] = None
    title: str = "Untitled Video"
    description: str = ""
    topic: str = "General"
    target_audience: str = "General"
    platform: str = "Shorts"
    target_duration: Optional[int] = None
    enable_voice: bool = True
    audio_mode: str = "hybrid"
    enable_music: bool = True
    enable_sfx: bool = True
    enable_text: bool = False
    music_style: str = "auto"
    music_track: Optional[str] = None
    background_music_path: Optional[str] = None
    voice_name: Optional[str] = None
    reel_format: str = "standard"
    brand_handle: Optional[str] = None
    comfyui_path: Optional[str] = None
    video_engine: str = "auto"  # "wan" | "comfyui" | "auto"
    music_engine: str = "comfyui"  # "comfyui" | "procedural"
    pipeline_run_id: Optional[uuid.UUID] = None
    model_overrides: Dict[str, str] = field(default_factory=dict)
    strategy_dna: Dict[str, Any] = field(default_factory=dict)
    seed_offset: int = 0
    scene_seed_offsets: Dict[int, int] = field(default_factory=dict)
    
    # Execution outputs
    research: Optional[ResearchResult] = None
    strategy: Optional[StrategyResult] = None
    script: Optional[ScriptResult] = None
    scene_plan: Optional[ScenePlan] = None
    scene_directions: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    reel_direction: Optional[Dict[str, Any]] = None
    scene_assets: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    final_video_path: Optional[str] = None
    final_video_asset_id: Optional[uuid.UUID] = None
    quality_result: Optional[QualityResult] = None
    thumbnails: List[Dict[str, Any]] = field(default_factory=list)
    visual_dna_pack: Optional[str] = None
    broll_assets: Dict[int, str] = field(default_factory=dict)
    candidate_quotes: List[Dict[str, str]] = field(default_factory=list)
    recent_quotes: List[str] = field(default_factory=list)
    quotes_fetched: bool = False
    channel_id: Optional[uuid.UUID] = None
    channel_name: Optional[str] = None
    reference_channels: List[Dict[str, Any]] = field(default_factory=list)
    reference_sheets: Dict[str, Any] = field(default_factory=dict)
    
    # Audit & Diagnostics
    logs: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    retry_counts: Dict[str, int] = field(default_factory=dict)

    def log(self, message: str):
        self.logs.append(message)

    def add_error(self, step: str, error: str):
        err_msg = f"[{step}] {error}"
        self.errors.append(err_msg)
        self.logs.append(f"ERROR: {err_msg}")
