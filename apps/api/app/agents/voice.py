from app.services.tts_service import TTSService
from app.core.config import settings
from app.core.logging import log_manager

class VoiceAgent:
    def __init__(self):
        self.service = TTSService()
        
    async def generate(self, text: str, voice: str = None) -> str:
        mode = "external-enabled" if getattr(settings, "ALLOW_EXTERNAL_TTS", False) else "local-only"
        await log_manager.broadcast(f"Synthesizing voice ({mode}) for text: '{text[:50]}...'", agent="VoiceAgent")
        result = await self.service.generate_voice(text, voice=voice) if voice else await self.service.generate_voice(text)
        await log_manager.broadcast("Audio synthesis complete.", agent="VoiceAgent")
        return result

    generate_voice = generate
