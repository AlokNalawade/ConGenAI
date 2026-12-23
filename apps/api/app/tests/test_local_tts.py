"""Regression tests for local-only voice synthesis enforcement."""

from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import settings
from app.services.tts_service import TTSService


@pytest.mark.asyncio
async def test_tts_fails_closed_when_local_unavailable_and_external_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_EXTERNAL_TTS", False)
    svc = TTSService()
    svc.output_dir = str(tmp_path)

    with (
        patch.object(svc, "_synthesize_kokoro", new_callable=AsyncMock, return_value=None),
        patch.object(svc, "_synthesize_piper", new_callable=AsyncMock, return_value=None),
        patch.object(svc, "_synthesize_windows_sapi", new_callable=AsyncMock, return_value=None),
        patch.object(svc, "_synthesize_external", new_callable=AsyncMock) as ext_mock,
    ):
        with pytest.raises(RuntimeError, match="ALLOW_EXTERNAL_TTS=False"):
            await svc.generate_voice("Hanuman leaps across the ocean.")
        assert not ext_mock.called


@pytest.mark.asyncio
async def test_tts_uses_local_backend_without_calling_external(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_EXTERNAL_TTS", True)
    svc = TTSService()
    svc.output_dir = str(tmp_path)
    local_audio = tmp_path / "local.mp3"
    local_audio.write_bytes(b"RIFF" + b"\x00" * 1024)

    with (
        patch.object(svc, "_synthesize_kokoro", new_callable=AsyncMock, return_value=None),
        patch.object(svc, "_synthesize_piper", new_callable=AsyncMock, return_value=str(local_audio)),
        patch.object(svc, "_synthesize_windows_sapi", new_callable=AsyncMock, return_value=None),
        patch.object(svc, "_synthesize_external", new_callable=AsyncMock) as ext_mock,
    ):
        out = await svc.generate_voice("Local piper narration.")
        assert out == str(local_audio)
        assert not ext_mock.called


@pytest.mark.asyncio
async def test_tts_allows_external_only_when_explicitly_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_EXTERNAL_TTS", True)
    svc = TTSService()
    svc.output_dir = str(tmp_path)
    ext_audio = tmp_path / "ext.mp3"
    ext_audio.write_bytes(b"ID3" + b"\x00" * 1024)

    with (
        patch.object(svc, "_synthesize_kokoro", new_callable=AsyncMock, return_value=None),
        patch.object(svc, "_synthesize_piper", new_callable=AsyncMock, return_value=None),
        patch.object(svc, "_synthesize_windows_sapi", new_callable=AsyncMock, return_value=None),
        patch.object(svc, "_synthesize_external", new_callable=AsyncMock, return_value=str(ext_audio)) as ext_mock,
    ):
        out = await svc.generate_voice("Opt-in external narration.")
        assert out == str(ext_audio)
        assert ext_mock.called


@pytest.mark.asyncio
@pytest.mark.skipif(
    __import__("os").name != "nt",
    reason="Windows SAPI smoke test runs on Windows only",
)
async def test_real_windows_sapi_smoke(tmp_path):
    import os

    svc = TTSService()
    svc.output_dir = str(tmp_path)
    out = await svc._synthesize_windows_sapi(
        "You burned the ledger!",
        str(tmp_path / "sapi_smoke.mp3"),
        voice_hint="female_crisp",
        emotion="intense",
    )
    assert out is not None and os.path.isfile(out) and os.path.getsize(out) > 500


@pytest.mark.asyncio
async def test_real_kokoro_smoke_when_models_present(tmp_path):
    import os

    model_p, voices_p = TTSService._resolve_kokoro_paths()
    if not (os.path.isfile(model_p) and os.path.isfile(voices_p)):
        pytest.skip("Kokoro ONNX model files not installed on disk")

    svc = TTSService()
    svc.output_dir = str(tmp_path)
    out = await svc._synthesize_kokoro(
        "Say one more word.",
        str(tmp_path / "kokoro_smoke.mp3"),
        voice="male_deep",
        emotion="whisper",
    )
    assert out is not None and os.path.isfile(out) and os.path.getsize(out) > 500
