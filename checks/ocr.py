"""Real OCR on a mixed text/image PDF. Install requirements-dev + requirements-ocr."""

import io
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from pageforge.api import create_app
from pageforge.settings import Settings


def sample():
    stream = io.BytesIO()
    pdf = Canvas(stream, pagesize=(600, 260))
    pdf.drawString(48, 130, "Native layer 9081")
    pdf.showPage()
    image = Image.new("RGB", (1000, 240), "white")
    draw = ImageDraw.Draw(image)
    draw.text((50, 65), "ORDER 785429", font=ImageFont.load_default(size=80), fill="black")
    pdf.drawImage(ImageReader(image), 20, 40, 560, 140)
    pdf.showPage()
    pdf.save()
    return stream.getvalue()


def main():
    with TemporaryDirectory() as tmp:
        cfg = Settings(Path(tmp), workers=1, enabled_ocr=True, timeout=80)
        with TestClient(
            create_app(cfg), base_url="http://localhost", headers={"X-API-Key": "local"}
        ) as c:
            response = c.post(
                "/api/jobs", files={"file": ("mixed.pdf", sample())}, data={"ocr": "true"}
            )
            path = response.raise_for_status().headers["Location"]
            events = c.get(path + "/events").raise_for_status().text
            assert '"phase": "done"' in events, events[-450:]
            pages = c.get(path + "/pages").json()
            assert "9081" in pages[0]["body"] and pages[0]["method"] != "ocr"
            assert pages[1]["method"] == "ocr" and "785429" in pages[1]["body"].replace(" ", ""), pages
            print([(p["method"], p["body"]) for p in pages])


if __name__ == "__main__":
    main()
