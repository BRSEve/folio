"""Generate two silent, metadata-free visual QA fixtures using no private media."""

import sys
from pathlib import Path

import av
from PIL import Image, ImageDraw, ImageFont


def make_media(folder):
    folder.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (640, 360), "#e3ded4")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((48, 68, 592, 292), 20, fill="#174c46")
    draw.text(
        (320, 180),
        "QUARTZ 731",
        font=ImageFont.load_default(70),
        anchor="mm",
        fill="white",
    )
    image.save(folder / "item-a.png")
    with av.open(str(folder / "item-b.mp4"), "w") as out:
        stream = out.add_stream("libx264", rate=12)
        stream.width, stream.height, stream.pix_fmt = 640, 360, "yuv420p"
        for i in range(120):
            image = Image.new("RGB", (640, 360), "#f5efdf")
            d = ImageDraw.Draw(image)
            d.rectangle((0, 277, 640, 318), fill="#925b3b")
            d.ellipse((137, 22, 216, 102), fill="#db9d6d")
            d.ellipse((194, 50, 202, 58), fill="#312720")
            d.rounded_rectangle((128, 105, 239, 277), 22, fill="#295f83")
            # First contact at 4 s. The mug rises until 6 s, then stays aloft.
            t = i / 12
            y = round(276 - 112 * min(1, max(0, (t - 4) / 2)))
            hand_x = round(264 + 84 * min(1, max(0, (t - 3) / 1)))
            d.line([(217, 132), (255, 189), (hand_x, y - 34)], fill="#db9d6d", width=22)
            d.ellipse((hand_x - 12, y - 46, hand_x + 12, y - 22), fill="#db9d6d")
            d.rounded_rectangle(
                (344, y - 49, 388, y - 20), 12, outline="#a32523", width=7
            )
            d.rounded_rectangle((367, y - 68, 439, y - 1), 8, fill="#d5352c")
            d.ellipse(
                (367, y - 72, 439, y - 58), fill="#932821", outline="#ec6a60", width=3
            )
            for packet in stream.encode(av.VideoFrame.from_image(image)):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)


if __name__ == "__main__":
    make_media(Path(sys.argv[1]))
