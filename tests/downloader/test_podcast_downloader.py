"""Tests for PodcastsDownloader functionality."""

import logging
import xml.etree.ElementTree as ET
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
import magic
import pytest
from anyio import Path as AsyncPath

from archivepodcast.downloader.downloader import ATOM, PODCAST, PodcastsDownloader, podcast_guid
from archivepodcast.downloader.helpers import _ffmpeg_convert_check, check_ffmpeg
from archivepodcast.utils.logger import TRACE_LEVEL_NUM
from tests.constants import TEST_WAV_FILE
from tests.models.aiohttp import FakeSession

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture  # pragma: no cover

    from archivepodcast.archiver.podcast_archiver import PodcastArchiver
    from archivepodcast.config import ArchivePodcastConfig
else:
    MockerFixture = object


@pytest.mark.asyncio
async def test_init(
    get_test_config: Callable[[str], ArchivePodcastConfig],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the app can load config and the testing attribute is set."""
    config_file = "testing_true_valid.json"
    config = get_test_config(config_file)
    podcast = config.podcasts[0]

    aiohttp_session = FakeSession(responses={})

    with caplog.at_level(TRACE_LEVEL_NUM):
        PodcastsDownloader(app_config=config.app, s3=False, podcast=podcast, aiohttp_session=aiohttp_session)  # type: ignore[arg-type]  # ty:ignore[invalid-argument-type]

    assert "Initialising AssetDownloader for podcast" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "test_config_name",
    [
        "testing_true_valid.json",
        "testing_true_valid_no_override_info.json",
    ],
)
async def test_download_podcast(
    test_config_name: str,
    get_test_config: Callable[[str], ArchivePodcastConfig],
    mock_podcast_source_rss_valid: MockerFixture,
    apa: PodcastArchiver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test Fetching RSS and assets."""

    # Create the PodcastsDownloader after the mock is in place
    config = get_test_config(test_config_name)
    podcast = apa.podcast_list[0]
    aiohttp_session = aiohttp.ClientSession()

    apd = PodcastsDownloader(app_config=config.app, s3=False, podcast=podcast, aiohttp_session=aiohttp_session)

    try:
        with caplog.at_level(level=logging.DEBUG, logger="archivepodcast.downloader"):
            await apd.download_podcast()

        assert "Downloaded rss feed, processing" in caplog.text
        assert "Podcast title: PyTest Test RSS feed for ArchivePodcast" in caplog.text
        assert "Downloaded asset to:" in caplog.text
        assert "Converting episode" not in caplog.text
        assert "HTTP ERROR:" not in caplog.text
        assert "Download Failed" not in caplog.text
    finally:
        # Clean up the session
        await aiohttp_session.close()
    # assert "str" in caplog.text


@pytest.mark.asyncio
async def test_download_podcast_wav(
    get_test_config: Callable[[str], ArchivePodcastConfig],
    mock_podcast_source_rss_wav: MockerFixture,
    apa: PodcastArchiver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test Fetching RSS and assets."""

    # Create the PodcastsDownloader after the mock is in place
    config_file = "testing_true_valid.json"
    config = get_test_config(config_file)
    podcast = apa.podcast_list[0]
    aiohttp_session = aiohttp.ClientSession()

    apd = PodcastsDownloader(app_config=config.app, s3=False, podcast=podcast, aiohttp_session=aiohttp_session)

    try:
        with caplog.at_level(level=logging.DEBUG, logger="archivepodcast.downloader"):
            await apd.download_podcast()

        assert "Downloaded rss feed, processing" in caplog.text
        assert "Podcast title: PyTest Test RSS feed for ArchivePodcast" in caplog.text
        assert "Downloaded asset to:" in caplog.text
        assert "Converting episode" in caplog.text
        assert "HTTP ERROR:" not in caplog.text
        assert "Download Failed" not in caplog.text
    finally:
        # Clean up the session
        await aiohttp_session.close()


@pytest.mark.asyncio
async def test_download_podcast_wav_wav_exists(
    tmp_path: Path,
    get_test_config: Callable[[str], ArchivePodcastConfig],
    mock_podcast_source_rss_wav: MockerFixture,
    apa: PodcastArchiver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test Fetching RSS and assets."""

    # Create the PodcastsDownloader after the mock is in place
    config_file = "testing_true_valid.json"
    config = get_test_config(config_file)
    podcast = apa.podcast_list[0]
    aiohttp_session = aiohttp.ClientSession()

    apd = PodcastsDownloader(app_config=config.app, s3=False, podcast=podcast, aiohttp_session=aiohttp_session)

    test_podcast_content_dir = Path(tmp_path) / "web" / "content" / "test"

    await AsyncPath(test_podcast_content_dir).mkdir(parents=True, exist_ok=True)

    episode_file_name = "20200101-Test-Episode"
    tmp_wav_path = Path(test_podcast_content_dir) / f"{episode_file_name}.wav"
    tmp_mp3_path = Path(test_podcast_content_dir) / f"{episode_file_name}.mp3"

    tmp_wav_path.write_bytes(TEST_WAV_FILE)

    try:
        with caplog.at_level(level=logging.DEBUG, logger="archivepodcast.downloader"):
            await apd.download_podcast()

        assert "Downloaded rss feed, processing" in caplog.text
        assert "Podcast title: PyTest Test RSS feed for ArchivePodcast" in caplog.text
        assert "Downloaded asset to:" in caplog.text
        assert "Converting episode" in caplog.text
        assert "Removing wav version of" in caplog.text
        assert "HTTP ERROR:" not in caplog.text
        assert "Download Failed" not in caplog.text

        assert not tmp_wav_path.exists()
        assert tmp_mp3_path.exists()
        assert magic.from_file(tmp_mp3_path, mime=True) == "audio/mpeg"  # Check that the file is actually an mp3
    finally:
        # Clean up the session
        await aiohttp_session.close()


@pytest.mark.asyncio
async def test_download_podcast_wav_mp3_exists(
    tmp_path: Path,
    get_test_config: Callable[[str], ArchivePodcastConfig],
    mock_podcast_source_rss_wav: MockerFixture,
    apa: PodcastArchiver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test Fetching RSS and assets."""

    # Create the PodcastsDownloader after the mock is in place
    config_file = "testing_true_valid.json"
    config = get_test_config(config_file)
    podcast = apa.podcast_list[0]
    aiohttp_session = aiohttp.ClientSession()

    apd = PodcastsDownloader(app_config=config.app, s3=False, podcast=podcast, aiohttp_session=aiohttp_session)
    apd._s3 = False

    test_podcast_content_dir = Path(tmp_path) / "web" / "content" / "test"

    test_podcast_content_dir.mkdir(parents=True, exist_ok=True)

    episode_file_name = "20200101-Test-Episode"
    tmp_wav_path = test_podcast_content_dir / f"{episode_file_name}.wav"
    tmp_mp3_path = test_podcast_content_dir / f"{episode_file_name}.mp3"

    tmp_mp3_path.write_text("Test MP3")

    try:
        with caplog.at_level(level=5, logger="archivepodcast.downloader"):
            await apd.download_podcast()

        assert "Downloaded rss feed, processing" in caplog.text
        assert "Podcast title: PyTest Test RSS feed for ArchivePodcast" in caplog.text
        assert "Downloaded asset to:" in caplog.text
        assert "Converting episode" not in caplog.text
        assert f"{episode_file_name}.mp3 exists locally" in caplog.text
        assert "HTTP ERROR:" not in caplog.text
        assert "Download Failed" not in caplog.text

        assert not tmp_wav_path.exists()
    finally:
        # Clean up the session
        await aiohttp_session.close()


def test_no_ffmpeg(tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that the app exists when there is no ffmpeg."""

    monkeypatch.setattr("shutil.which", lambda x: None)

    monkeypatch.setattr("pathlib.Path.exists", lambda x: False)

    with caplog.at_level(level=logging.DEBUG, logger="archivepodcast.downloader"):
        with pytest.raises(SystemExit):
            check_ffmpeg()

    assert "ffmpeg not found" in caplog.text


def test_ffmpeg_convert_check(tmp_path: Path) -> None:
    _ffmpeg_convert_check()


@pytest.mark.asyncio
async def test_fetch_podcast_rss_value_error(
    apd: PodcastsDownloader,
    mock_podcast_source_not_found: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the app can load config and the testing attribute is set."""

    with caplog.at_level(level=logging.DEBUG, logger="archivepodcast.downloader"):
        await apd._download_and_parse_rss()

    assert "[test] RSS download attempt failed with HTTP status 404, not retrying" in caplog.text


@pytest.mark.asyncio
async def test_download_podcast_no_response(
    apd: PodcastsDownloader, get_test_config: Callable[[str], ArchivePodcastConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test _fetch_podcast_rss failure."""

    async def mock_fetch_podcast_rss(*args: Any, **kwargs: Any) -> tuple[None, None]:
        return None, None

    monkeypatch.setattr("archivepodcast.downloader.PodcastsDownloader._fetch_podcast_rss", mock_fetch_podcast_rss)

    tree = await apd.download_podcast()

    assert tree is None
    assert not apd._feed_download_healthy


@pytest.mark.asyncio
async def test_download_and_parse_rss_invalid_xml(
    apd: PodcastsDownloader,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a downloaded feed that isn't valid XML is discarded."""

    async def mock_fetch_podcast_rss(*args: Any, **kwargs: Any) -> tuple[bytes, HTTPStatus]:
        return b"NOT XML", HTTPStatus.OK

    monkeypatch.setattr("archivepodcast.downloader.PodcastsDownloader._fetch_podcast_rss", mock_fetch_podcast_rss)

    with caplog.at_level(level=logging.ERROR, logger="archivepodcast.downloader"):
        tree = await apd._download_and_parse_rss()

    assert tree is None
    assert not apd._feed_download_healthy
    assert "is not valid XML, cannot process podcast feed" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("has_channel", [True, False])
async def test_download_and_parse_rss_channel_not_first(
    apd: PodcastsDownloader, monkeypatch: pytest.MonkeyPatch, *, has_channel: bool
) -> None:
    """Feeds with a leading element (e.g. <html:script>) must still be rewritten, never passed through raw."""
    secret = "https://example.com/rss?auth=SECRET"
    channel = f'<channel><link>{secret}</link><atom:link href="{secret}" rel="self"/></channel>' if has_channel else ""
    feed = (
        '<rss xmlns:atom="http://www.w3.org/2005/Atom" xmlns:html="http://www.w3.org/1999/xhtml">'
        f'<html:script src="/x.js"/>{channel}</rss>'
    ).encode()

    async def mock_fetch_podcast_rss(*args: Any, **kwargs: Any) -> tuple[bytes, HTTPStatus]:
        return feed, HTTPStatus.OK

    monkeypatch.setattr("archivepodcast.downloader.PodcastsDownloader._fetch_podcast_rss", mock_fetch_podcast_rss)

    tree = await apd._download_and_parse_rss()

    if has_channel:
        assert tree is not None
        assert b"SECRET" not in ET.tostring(tree.getroot())
    else:
        assert tree is None


@pytest.mark.asyncio
async def test_fetch_podcast_rss_client_error(apd: PodcastsDownloader) -> None:
    """Test that an aiohttp client error during fetch returns None, None."""

    class RaisingSession:
        def get(self, url: str) -> None:
            raise aiohttp.ClientError

    apd._aiohttp_session = RaisingSession()  # type: ignore[assignment]  # ty:ignore[invalid-assignment]

    content, status = await apd._fetch_podcast_rss()

    assert content is None
    assert status is None


def test_handle_itunes_owner_tag_defaults(apd: PodcastsDownloader) -> None:
    """Test that owner name/email from the source feed are adopted when not set in config."""
    itunes = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
    owner = ET.Element(f"{itunes}owner")
    name = ET.SubElement(owner, f"{itunes}name")
    name.text = "Source Name"
    email = ET.SubElement(owner, f"{itunes}email")
    email.text = "source@example.com"

    apd._podcast.new_name = ""
    apd._podcast.contact_email = ""

    apd._handle_itunes_owner_tag(owner)

    assert apd._podcast.new_name == "Source Name"
    assert name.text == "Source Name"
    assert apd._podcast.contact_email == "source@example.com"
    assert email.text == "source@example.com"


@pytest.mark.parametrize(
    ("file_name", "expected_slug"),
    [
        ("str", "str"),
        ("str ", "str"),
        ("str%", "str"),
        ("str%str", "str-str"),
        (" str", "str"),
        ("str - str", "str---str"),
        ("str_", "str"),
        ("str***", "str"),
        ("str✌️", "str"),
    ],
)
def test_filename_cleanup(apd: PodcastsDownloader, file_name: str, expected_slug: str) -> None:
    """Test filename cleanup."""
    assert apd._cleanup_file_name(file_name) == expected_slug


def test_podcast_guid_spec_example() -> None:
    """PSP-1's own example value."""
    assert podcast_guid("https://podnews.net/rss/") == "9b024349-ccf0-5f69-a609-6b82873eab3c"


def test_apply_psp1(apd: PodcastsDownloader, caplog: pytest.LogCaptureFixture) -> None:
    """Archive gets its own guid, is locked, has a self link, and missing required tags are warned about."""
    channel = ET.fromstring(
        f'<channel><title>t</title><podcast:guid xmlns:podcast="{PODCAST[1:-1]}">source-guid</podcast:guid></channel>'
    )

    with caplog.at_level(logging.WARNING, logger="archivepodcast.downloader"):
        apd._apply_psp1(channel)

    assert [g.text for g in channel.findall(f"{PODCAST}guid")] == [podcast_guid(apd._feed_url())]
    assert channel.findtext(f"{PODCAST}locked") == "yes"
    assert [link.get("href") for link in channel.findall(f"{ATOM}link") if link.get("rel") == "self"] == [
        apd._feed_url()
    ]
    for tag in ("description", "link", "language", "itunes:category", "itunes:explicit"):
        assert f"PSP-1 required <{tag}>" in caplog.text
    assert "required <title>" not in caplog.text


def test_description_kept_when_not_configured(apd: PodcastsDownloader) -> None:
    """An empty configured description must not blank the source's."""
    description = ET.Element("description")
    description.text = "source description"
    apd._podcast.description = ""

    apd._handle_description_tag(description)

    assert description.text == "source description"


def test_strip_foreign_query_strings(apd: PodcastsDownloader, caplog: pytest.LogCaptureFixture) -> None:
    """Off-site url attributes lose their query string, own urls and text are untouched."""
    own = apd._content_url("a.mp3?v=1")
    root = ET.fromstring(
        f'<rss><channel><image href="https://cdn.example.com/a.jpg?token-hash=abc"/><enclosure url="{own}"/>'
        "<guid>https://blog.example.com/?p=123</guid></channel></rss>"
    )

    with caplog.at_level(logging.WARNING, logger="archivepodcast.downloader"):
        apd._strip_foreign_query_strings(root)

    image, enclosure = root.find(".//image"), root.find(".//enclosure")
    assert image is not None
    assert enclosure is not None
    assert image.get("href") == "https://cdn.example.com/a.jpg"
    assert enclosure.get("url") == own
    assert root.findtext(".//guid") == "https://blog.example.com/?p=123"
    assert "<image> href" in caplog.text
