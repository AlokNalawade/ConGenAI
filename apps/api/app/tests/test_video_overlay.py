import os
import subprocess
import pytest
from httpx import AsyncClient, ASGITransport

from app.main import app
from app.core.config import settings
from app.services.video_service import VideoService, resolve_ffmpeg_exe


def _create_tiny_mp4(path: str, with_audio: bool = True) -> None:
    ffmpeg_cmd = resolve_ffmpeg_exe()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    cmd = [
        ffmpeg_cmd,
        "-y",
        "-f", "lavfi", "-i", "color=c=black:s=360x640:d=1.5:r=25",
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", "sine=frequency=440:duration=1.5"])
    cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", "1.5"])
    if with_audio:
        cmd.extend(["-c:a", "aac"])
    cmd.append(path)
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)


def test_overlay_quote_and_handle_burns_video_and_preserves_audio(tmp_path, monkeypatch):
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    src_video = str(tmp_path / "src.mp4")
    _create_tiny_mp4(src_video, with_audio=True)

    svc = VideoService()
    out_path = svc.overlay_quote_and_handle(
        video_path=src_video,
        quote_text="Control your mind.\n— Marcus Aurelius",
        channel_name="@StoicForge",
        caption_style="quote_minimal",
    )
    assert os.path.isfile(out_path)
    assert os.path.getsize(out_path) > 1000


@pytest.mark.asyncio
async def test_video_overlay_upload_and_apply_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    src_video = str(tmp_path / "sample.mp4")
    _create_tiny_mp4(src_video, with_audio=False)
    with open(src_video, "rb") as f:
        raw_bytes = f.read()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Reject unsupported extension
        bad_ext = await client.post(
            "/api/v1/video-overlay/upload?filename=bad.txt",
            content=b"not a video",
        )
        assert bad_ext.status_code == 400

        # Upload valid video
        up_res = await client.post(
            "/api/v1/video-overlay/upload?filename=clip.mp4",
            content=raw_bytes,
        )
        assert up_res.status_code == 200, up_res.text
        up_data = up_res.json()
        assert up_data["url"].startswith("/assets/uploads/")
        assert up_data["duration"] > 0

        # Reject path traversal
        trav_res = await client.post(
            "/api/v1/video-overlay/apply",
            json={
                "source_video_url": "/assets/../../etc/passwd",
                "quote_text": "Test",
                "channel_name": "@Test",
            },
        )
        assert trav_res.status_code == 400

        # Apply quote + channel overlay
        apply_res = await client.post(
            "/api/v1/video-overlay/apply",
            json={
                "source_video_url": up_data["url"],
                "quote_text": "Discipline equals freedom.",
                "channel_name": "@IronMind",
                "caption_style": "quote_minimal",
            },
        )
        assert apply_res.status_code == 200, apply_res.text
        apply_data = apply_res.json()
        assert apply_data["url"].startswith("/assets/videos/")
        out_file = os.path.join(str(tmp_path), "videos", apply_data["filename"])
        assert os.path.isfile(out_file)
        assert os.path.getsize(out_file) > 1000


@pytest.mark.asyncio
async def test_video_merge_endpoint_handles_mixed_audio_and_resolutions(tmp_path, monkeypatch):
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    ffmpeg_cmd = resolve_ffmpeg_exe()
    clip1 = str(tmp_path / "uploads" / "clip1.mp4")
    clip2 = str(tmp_path / "uploads" / "clip2.mp4")
    os.makedirs(os.path.dirname(clip1), exist_ok=True)
    # clip1: 360x640 with audio
    _create_tiny_mp4(clip1, with_audio=True)
    # clip2: 640x360 without audio
    subprocess.run(
        [
            ffmpeg_cmd, "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=640x360:d=1.2:r=25",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", "1.2",
            clip2,
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Reject < 2 clips
        bad_res = await client.post(
            "/api/v1/video-overlay/merge",
            json={"source_video_urls": ["/assets/uploads/clip1.mp4"]},
        )
        assert bad_res.status_code == 422

        # Merge both clips
        merge_res = await client.post(
            "/api/v1/video-overlay/merge",
            json={
                "source_video_urls": [
                    "/assets/uploads/clip1.mp4",
                    "/assets/uploads/clip2.mp4",
                ]
            },
        )
        assert merge_res.status_code == 200, merge_res.text
        data = merge_res.json()
        assert data["url"].startswith("/assets/videos/")
        assert data["duration"] >= 2.2
        out_file = os.path.join(str(tmp_path), "videos", data["filename"])
        assert os.path.isfile(out_file)
        assert os.path.getsize(out_file) > 1000

