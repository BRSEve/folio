"""Generate the neutral workbook and macOS synthetic recording for library.cjs."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook


def make(folder):
    folder.mkdir(exist_ok=True, parents=True)
    book = Workbook()
    sheet = book.active
    sheet.title = "决议"
    sheet.append(["项目", "核定预算", "币种"])
    sheet.append(["Juniper", 46200, "USD"])
    sheet.append(["Willow", 13200, "USD"])
    book.save(folder / "item-d.xlsx")
    with TemporaryDirectory() as work:
        voice = Path(work) / "voice.aiff"
        words = (
            "Meeting minutes. The committee has reviewed the proposal. "
            "The approved budget for Project Juniper is forty six thousand eight hundred US dollars. "
            "That is the final approved amount."
        )
        subprocess.run(
            ["say", "-v", "Samantha", "-r", "145", "-o", str(voice), words], check=True
        )
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(voice),
                "-ar",
                "16000",
                "-ac",
                "1",
                str(folder / "item-c.wav"),
            ],
            check=True,
        )


if __name__ == "__main__":
    make(Path(sys.argv[1]))
