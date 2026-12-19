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
