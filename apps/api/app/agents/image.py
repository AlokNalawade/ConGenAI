from app.services.image_service import ImageService
from app.core.logging import log_manager

class ImageAgent:
    def __init__(self):
        self.service = ImageService()
        
    async def generate(
        self,
        prompt: str,
        caption_text: str = None,
        width: int = 1080,
        height: int = 1920,
        comfyui_path: str = None,
        negative_prompt: str = "",
        seed: int = 42,
    ) -> str:
        await log_manager.broadcast(f"Generating scene image...", agent="ImageAgent")
        if comfyui_path or negative_prompt or seed != 42:
            result = await self.service.generate_image(
                prompt,
                caption_text=caption_text,
                width=width,
                height=height,
                comfyui_path=comfyui_path,
                negative_prompt=negative_prompt,
                seed=seed,
            )
        else:
            result = await self.service.generate_image(prompt, caption_text=caption_text, width=width, height=height)
        await log_manager.broadcast("Image generated successfully.", agent="ImageAgent")
        return result

    generate_image = generate
