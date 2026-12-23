"""Transient, local image validation and macOS screenshot text extraction."""
import base64
import binascii
import subprocess
import sys
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import HTTPException
from pydantic import BaseModel, Field

MAX_BYTES = 5 * 1024 * 1024
_ocr_slots = BoundedSemaphore(2)


class ImageInput(BaseModel):
    image: str = Field(max_length=4 * ((MAX_BYTES + 2) // 3) + 32, repr=False)

    def validated_bytes(self) -> bytes:
        prefix, _, encoded = self.image.partition(',')
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            data = b''
        if len(data) > MAX_BYTES:
            raise HTTPException(413, '图片不能超过 5 MB')
        if len(data) >= 24 and (
            prefix == 'data:image/png;base64' and data.startswith(b'\x89PNG\r\n\x1a\n')
            or prefix == 'data:image/jpeg;base64' and data.startswith(b'\xff\xd8\xff')
            or prefix == 'data:image/webp;base64' and data[:4] == b'RIFF' and data[8:12] == b'WEBP'
        ):
            return data
        raise HTTPException(400, '请上传 PNG、JPEG 或 WebP 图片')


class ImageAttachment(ImageInput):
    name: str = Field(min_length=1, max_length=255)


def recognize_image(image: ImageInput) -> str:
    data = image.validated_bytes()
    if sys.platform != 'darwin':
        raise HTTPException(501, '当前服务不支持本地文字识别，请使用视觉模型发送原图，或手动补充文字。')
    if not _ocr_slots.acquire(blocking=False):
        raise HTTPException(429, '图片识别繁忙，请稍后再试。')
    try:
        result = subprocess.run(
            ['/usr/bin/osascript', '-l', 'JavaScript', str(Path(__file__).with_name('image_text.js'))],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=40, check=True,
        )
        text = result.stdout.decode('utf-8').strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise HTTPException(422, '无法识别文字，请裁剪截图、手动填写或改用视觉模型。') from None
    finally:
        _ocr_slots.release()
    if not text:
        raise HTTPException(422, '没有识别到文字，请手动填写或改用视觉模型。')
    return text
