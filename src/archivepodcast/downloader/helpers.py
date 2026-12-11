"""Helpers for downloader module."""

import asyncio
import contextlib
import datetime as dt
import random
import shutil
import sys
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

import ffmpeg

from archivepodcast.constants import AP_SELF_TEST
from archivepodcast.utils.logger import get_logger

from .constants import FFMPEG_INFO

if TYPE_CHECKING:
    from anyio import Path as AsyncPath

logger = get_logger(__name__)


async def delay_download(attempt: int) -> None:
    """Sleep for an exponential backoff period based on the attempt number."""
    await asyncio.sleep(random.uniform(0.1, 1) + (0.5 * attempt))


def tree_no_episodes(tree: ET.ElementTree[ET.Element] | None) -> bool:
    """Check if the XML tree has no episodes."""
    if tree is None:
        return True
    return len(tree.findall(".//item")) == 0


_MIN_QUERY_SECRET_LEN = 8  # skip ids/flags like show=123
_MIN_PATH_TOKEN_LEN = 16


def _source_url_secrets(url: str) -> set[str]:
    """Parts of a source feed url that act as credentials: query values, password, token-like path segments."""
    parts = urlsplit(url)
    secrets = {value for _, value in parse_qsl(parts.query) if len(value) >= _MIN_QUERY_SECRET_LEN}
    # ponytail: token heuristic (>=16 chars, letters and digits), slugs like my-podcast-feed don't count
    secrets |= {
        seg
        for seg in parts.path.split("/")
        if len(seg) >= _MIN_PATH_TOKEN_LEN and any(c.isdigit() for c in seg) and any(c.isalpha() for c in seg)
    }
    if parts.password:
        secrets.add(parts.password)
    return secrets


def find_source_leaks(tree: ET.ElementTree[ET.Element], source_url: str) -> set[str]:
    """Return any secrets from the source feed url that still appear anywhere in the feed."""
    xml = ET.tostring(tree.getroot(), encoding="unicode")
    return {secret for secret in _source_url_secrets(source_url) if secret in xml}


def get_file_date_string(channel: ET.Element) -> str:
    """Get the file date string from the channel."""
    file_date_string = "00000000"
    for child in channel:
        if child.tag == "pubDate":
            file_date = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
            with contextlib.suppress(ValueError):
                file_date = parsedate_to_datetime(str(child.text))
            file_date_string = file_date.strftime("%Y%m%d")
    return file_date_string


def convert_to_mp3(input_path: Path | AsyncPath, output_path: Path | AsyncPath) -> None:
    """Convert an audio file to MP3 using ffmpeg."""
    ff_input = ffmpeg.input(filename=Path(input_path))
    ff = ffmpeg.output(
        ff_input,
        filename=Path(output_path),
        codec="libmp3lame",
        aq=4,
        extra_options={"loglevel": "warning", "hide_banner": None},
    )
    ff.run(overwrite_output=True)


def _ffmpeg_convert_check() -> None:
    test_wav_bytes = (
        bytes.fromhex("524946469822000057415645666D7420100000000100010044AC000088580100020010006461746174220000")
        + b"\x00" * 5120
    )
    wav_path = Path("/tmp/test.wav")  # ruff: ignore[hardcoded-temp-file]

    if wav_path.exists():
        wav_path.unlink()

    wav_path.write_bytes(test_wav_bytes)

    mp3_path = wav_path.with_suffix(".mp3")
    logger.info("Performing ffmpeg conversion check")
    convert_to_mp3(input_path=wav_path, output_path=mp3_path)


def check_ffmpeg(*, convert_check: bool = False) -> None:
    """Check if ffmpeg is installed."""
    ffmpeg_paths = [
        Path("/usr/bin/ffmpeg"),
        Path("/usr/local/bin/ffmpeg"),
        Path("C:/Program Files/ffmpeg/bin/ffmpeg.exe"),
        Path("C:/ffmpeg/bin/ffmpeg.exe"),
    ]
    found_manually = any(ffmpeg_path.exists() for ffmpeg_path in ffmpeg_paths)

    if not shutil.which("ffmpeg") and not found_manually:
        logger.error(FFMPEG_INFO)
        sys.exit(1)

    if AP_SELF_TEST or convert_check:
        _ffmpeg_convert_check()  # pragma: no cover # Single statement that is tested elsewhere


check_ffmpeg()
