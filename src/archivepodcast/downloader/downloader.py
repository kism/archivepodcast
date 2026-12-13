"""Download and process podcast feeds and media files."""
# and return xml that can be served to download them

import re
import time
import uuid
import xml.etree.ElementTree as ET
from http import HTTPStatus
from urllib.parse import urlsplit

import aiohttp

from archivepodcast.constants import XML_ENCODING
from archivepodcast.instances.health import health
from archivepodcast.utils.log_messages import log_aiohttp_exception
from archivepodcast.utils.logger import get_logger
from archivepodcast.utils.time import warn_if_too_long

from .asset_downloader import AssetDownloader
from .constants import AUDIO_FORMATS, DOWNLOAD_RETRY_COUNT, IMAGE_FORMATS
from .helpers import delay_download, find_source_leaks, get_file_date_string, tree_no_episodes

logger = get_logger(__name__)

ATOM = "{http://www.w3.org/2005/Atom}"
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
PODCAST = "{https://podcastindex.org/namespace/1.0}"
PODCAST_GUID_NAMESPACE = uuid.UUID(
    "ead4c236-bf58-58c6-a2c6-a6b28d128cb6"
)  # https://github.com/Podcast-Standards-Project/PSP-1-Podcast-RSS-Specification#podcastguid
PSP1_MAX_DESCRIPTION_BYTES = 4000


def podcast_guid(feed_url: str) -> str:
    """PSP-1 podcast:guid, UUIDv5 of the feed url without scheme and trailing slashes."""
    return str(uuid.uuid5(PODCAST_GUID_NAMESPACE, re.sub(r"^[a-zA-Z]+://", "", feed_url).rstrip("/")))


# These make the name spaces appear nicer in the generated XML
ET.register_namespace("googleplay", "http://www.google.com/schemas/play-podcasts/1.0")
ET.register_namespace("atom", "http://www.w3.org/2005/Atom")
ET.register_namespace("podcast", "https://podcastindex.org/namespace/1.0")
ET.register_namespace("itunes", "http://www.itunes.com/dtds/podcast-1.0.dtd")
ET.register_namespace("media", "http://search.yahoo.com/mrss/")
ET.register_namespace("sy", "http://purl.org/rss/1.0/modules/syndication/")
ET.register_namespace("content", "http://purl.org/rss/1.0/modules/content/")
ET.register_namespace("wfw", "http://wellformedweb.org/CommentAPI/")
ET.register_namespace("dc", "http://purl.org/dc/elements/1.1/")
ET.register_namespace("slash", "http://purl.org/rss/1.0/modules/slash/")
ET.register_namespace("rawvoice", "http://www.rawvoice.com/rawvoiceRssModule/")
ET.register_namespace("spotify", "http://www.spotify.com/ns/rss/")
ET.register_namespace("feedburner", "http://rssnamespace.org/feedburner/ext/1.0")


class PodcastsDownloader(AssetDownloader):
    """PodcastDownloader object."""

    async def download_podcast(
        self,
    ) -> ET.ElementTree[ET.Element] | None:
        """Parse the rss, Download all the assets, this is main."""
        self._feed_download_healthy = True
        feed_rss_healthy = True
        tree = await self._download_and_parse_rss()

        if tree:
            if tree_no_episodes(tree):
                # Log the whole damn tree
                logger.critical(
                    "[%s] Downloaded podcast rss has no episodes, full rss:\n%s",
                    self._podcast.name_one_word,
                    ET.tostring(tree.getroot()),
                )
                logger.error(
                    "Downloaded podcast rss %s has no episodes, not writing to disk", self._podcast.name_one_word
                )
                feed_rss_healthy = False
            else:
                # Write rss to disk
                tree.write(
                    str(self._rss_file_path),
                    encoding=XML_ENCODING,
                    xml_declaration=True,
                )
                logger.debug("[%s] Wrote rss to disk: %s", self._podcast.name_one_word, self._rss_file_path)
        else:
            feed_rss_healthy = False
            logger.error("Unable to download podcast, something is wrong, will try to load from file")

        if not feed_rss_healthy:
            self._feed_download_healthy = False

        health.update_podcast_status(
            self._podcast.name_one_word,
            healthy_feed=feed_rss_healthy,
            healthy_download=self._feed_download_healthy,
        )

        return tree

    async def _download_and_parse_rss(self) -> ET.ElementTree[ET.Element] | None:
        """Download and parse the podcast RSS feed."""
        content = None
        for n in range(DOWNLOAD_RETRY_COUNT):
            start_time = time.time()
            content, status = await self._fetch_podcast_rss()
            warn_if_too_long(f"[{self._podcast.name_one_word}] download podcast rss", time.time() - start_time)

            if status in {HTTPStatus.NOT_FOUND, HTTPStatus.FORBIDDEN}:
                logger.error(
                    "[%s] RSS download attempt failed with HTTP status %s, not retrying",
                    self._podcast.name_one_word,
                    status,
                )
                return None
            if status not in {HTTPStatus.OK, HTTPStatus.MOVED_PERMANENTLY, HTTPStatus.FOUND}:
                logger.warning(
                    "[%s] RSS download attempt %d/%d failed with HTTP status %s",
                    self._podcast.name_one_word,
                    n + 1,
                    DOWNLOAD_RETRY_COUNT,
                    status,
                )
            if content is not None:
                break
            await delay_download(n)

        if content is None:
            return None

        logger.debug("[%s] Success fetching podcast RSS", self._podcast.name_one_word)

        try:
            podcast_rss = ET.fromstring(content)
        except ET.ParseError:
            logger.error(  # ruff: ignore[logging-error-instead-of-exception]
                "[%s] Downloaded podcast rss (length %d) is not valid XML, cannot process podcast feed",
                self._podcast.name_one_word,
                len(content),
            )
            self._feed_download_healthy = False
            return None
        logger.debug("[%s] Downloaded rss feed, processing", self._podcast.name_one_word)
        logger.trace(str(podcast_rss))

        # Don't assume <channel> is the first child, some hosts prepend <html:script> for an xslt polyfill.
        channel = podcast_rss.find("channel")
        if channel is None:  # Fail closed, never publish a feed that hasn't been rewritten
            logger.error("[%s] Downloaded podcast rss has no <channel>, not processing", self._podcast.name_one_word)
            self._feed_download_healthy = False
            return None
        await self._process_podcast_rss(channel)
        self._apply_psp1(channel)
        self._strip_foreign_query_strings(podcast_rss)

        tree: ET.ElementTree[ET.Element] = ET.ElementTree(podcast_rss)
        if leaks := find_source_leaks(tree, self._podcast.url.encoded_string()):
            logger.critical(  # Don't log the secrets themselves
                "[%s] Rewritten rss still contains %d secret(s) from the source url, refusing to publish it",
                self._podcast.name_one_word,
                len(leaks),
            )
            self._feed_download_healthy = False
            return None

        return tree

    async def _fetch_podcast_rss(self) -> tuple[bytes | None, HTTPStatus | None]:
        """Fetch the podcast RSS feed."""
        logger.debug(
            "[%s] Starting fetch for podcast RSS: %s", self._podcast.name_one_word, self._podcast.url.encoded_string()
        )
        try:
            async with self._aiohttp_session.get(self._podcast.url.encoded_string()) as response:
                return await response.read(), HTTPStatus(response.status)

        except aiohttp.ClientError as e:
            log_aiohttp_exception(self._podcast.name_one_word, self._podcast.url.encoded_string(), e, logger)
        return None, None

    # region RSS Hell

    def _feed_url(self) -> str:
        return self._app_config.inet_path.encoded_string() + "rss/" + self._podcast.name_one_word

    def _strip_foreign_query_strings(self, root: ET.Element) -> None:
        """Drop query strings from url attributes that still point off-site, they may be signed or carry tokens.

        Text (guids, links, descriptions) is left alone, ?p=123 guids and utm links are harmless and common.
        """
        own_prefix = self._app_config.inet_path.encoded_string()
        stripped: set[str] = set()
        for element in root.iter():
            for attr in ("href", "url", "src"):
                value = element.get(attr, "")
                if "?" in value and not value.startswith(own_prefix):
                    element.set(attr, urlsplit(value)._replace(query="").geturl())
                    stripped.add(f"<{element.tag}> {attr}")
        if stripped:
            logger.warning(
                "[%s] Stripped query strings from off-site urls, consider handling: %s",
                self._podcast.name_one_word,
                ", ".join(sorted(stripped)),
            )

    def _apply_psp1(self, channel: ET.Element) -> None:
        """Add the PSP-1 tags this archive owns, warn about required ones only the source can provide."""
        # The archive is its own feed, so it gets its own guid rather than claiming the source's listing
        for tag, value in ((f"{PODCAST}guid", podcast_guid(self._feed_url())), (f"{PODCAST}locked", "yes")):
            for old in channel.findall(tag):
                channel.remove(old)
            ET.SubElement(channel, tag).text = value

        if not any(link.get("rel") == "self" for link in channel.findall(f"{ATOM}link")):
            ET.SubElement(
                channel, f"{ATOM}link", {"href": self._feed_url(), "rel": "self", "type": "application/rss+xml"}
            )

        for tag in ("title", "description", "link", "language", f"{ITUNES}category", f"{ITUNES}explicit"):
            if channel.find(tag) is None:
                logger.warning(
                    "[%s] Feed is missing PSP-1 required <%s>",
                    self._podcast.name_one_word,
                    tag.replace(ITUNES, "itunes:"),
                )
        if len((channel.findtext("description") or "").encode()) > PSP1_MAX_DESCRIPTION_BYTES:
            logger.warning("[%s] Feed <description> exceeds PSP-1 4000 byte limit", self._podcast.name_one_word)

    async def _process_podcast_rss(self, xml_first_child: ET.Element) -> None:
        """Process the podcast rss and update it with new values."""
        for channel in xml_first_child:
            await self._process_channel_tag(channel)

    async def _process_channel_tag(self, channel: ET.Element) -> None:  # ruff: ignore[complex-structure] # There is no way to avoid this really, there are many tag types
        """Process individual channel tags in the podcast rss."""
        match channel.tag:
            case "link":
                self._handle_link_tag(channel)
            case "title":
                self._handle_title_tag(channel)
            case "description":
                self._handle_description_tag(channel)
            case "{http://www.w3.org/2005/Atom}link":
                self._handle_atom_link_tag(channel)
            case "{http://www.itunes.com/dtds/podcast-1.0.dtd}owner":
                self._handle_itunes_owner_tag(channel)
            case "{http://www.itunes.com/dtds/podcast-1.0.dtd}author":
                self._handle_itunes_author_tag(channel)
            case "{http://www.itunes.com/dtds/podcast-1.0.dtd}new-feed-url":
                self._handle_itunes_new_feed_url_tag(channel)
            case "{http://www.itunes.com/dtds/podcast-1.0.dtd}image":
                await self._handle_itunes_image_tag(channel)
            case "image":
                await self._handle_image_tag(channel)
            case "item":
                await self._handle_item_tag(channel)
            case _:
                logger.trace(
                    "[%s] Unhandled root-level XML tag %s, (under channel.tag) leaving as-is",
                    self._podcast.name_one_word,
                    channel.tag,
                )

    def _handle_link_tag(self, channel: ET.Element) -> None:
        """Handle the link tag in the podcast rss."""
        logger.trace("[%s] Podcast link: %s", self._podcast.name_one_word, str(channel.text))
        channel.text = self._app_config.inet_path.encoded_string()

    def _handle_title_tag(self, channel: ET.Element) -> None:
        """Handle the title tag in the podcast rss."""
        logger.debug("[%s] Source Podcast title: %s", self._podcast.name_one_word, channel.text)
        if self._podcast.new_name != "":
            channel.text = self._podcast.new_name

    def _handle_description_tag(self, channel: ET.Element) -> None:
        """Handle the description tag in the podcast rss."""
        logger.trace("[%s] Podcast description: %s", self._podcast.name_one_word, str(channel.text))
        if self._podcast.description:  # Keep the source's, it's PSP-1 required
            channel.text = self._podcast.description

    def _handle_atom_link_tag(self, channel: ET.Element) -> None:
        """Handle the Atom link tag in the podcast rss."""
        logger.trace("[%s] Atom link: %s", self._podcast.name_one_word, str(channel.attrib["href"]))
        channel.attrib["href"] = self._feed_url()
        channel.text = " "

    def _handle_itunes_owner_tag(self, channel: ET.Element) -> None:
        """Handle the iTunes owner tag in the podcast rss."""
        logger.trace("[%s] iTunes owner: %s", self._podcast.name_one_word, str(channel.text))
        for child in channel:
            if child.tag == "{http://www.itunes.com/dtds/podcast-1.0.dtd}name":
                if self._podcast.new_name == "":
                    self._podcast.new_name = child.text or ""
                child.text = self._podcast.new_name
            if child.tag == "{http://www.itunes.com/dtds/podcast-1.0.dtd}email":
                if self._podcast.contact_email == "":
                    self._podcast.contact_email = child.text or ""
                child.text = self._podcast.contact_email

    def _handle_itunes_author_tag(self, channel: ET.Element) -> None:
        """Handle the iTunes author tag in the podcast rss."""
        logger.trace("[%s] iTunes author: %s", self._podcast.name_one_word, str(channel.text))
        if self._podcast.new_name != "":
            channel.text = self._podcast.new_name

    def _handle_itunes_new_feed_url_tag(self, channel: ET.Element) -> None:
        """Handle the iTunes new-feed-url tag in the podcast rss."""
        logger.trace("[%s] iTunes new-feed-url: %s", self._podcast.name_one_word, str(channel.text))
        channel.text = self._feed_url()

    async def _handle_itunes_image_tag(self, channel: ET.Element) -> None:
        """Handle the iTunes image tag in the podcast rss."""
        logger.trace("[%s] iTunes image: %s", self._podcast.name_one_word, str(channel.attrib["href"]))
        title = self._cleanup_file_name(self._podcast.new_name)
        url = channel.attrib.get("href", "")
        logger.trace("[%s] Image URL: %s", self._podcast.name_one_word, url)
        for filetype in IMAGE_FORMATS:
            if filetype in url:
                await self._download_cover_art(url, title, filetype)
                channel.attrib["href"] = self._content_url(title + filetype)
        channel.text = " "

    async def _handle_image_tag(self, channel: ET.Element) -> None:
        """Handle the image tag in the podcast rss."""
        for child in channel:
            logger.trace("[%s] image > XML tag: %s", self._podcast.name_one_word, child.tag)
            if child.tag == "title":
                logger.trace("[%s] Image title: %s", self._podcast.name_one_word, str(child.text))
                child.text = self._podcast.new_name
            elif child.tag == "link":
                child.text = self._app_config.inet_path.encoded_string()
            elif child.tag == "url":
                title = self._cleanup_file_name(self._podcast.new_name)
                url = child.text or ""
                for filetype in IMAGE_FORMATS:
                    if filetype in url:
                        await self._download_asset(url, title, filetype)
                        child.text = self._content_url(title + filetype)
        channel.text = " "

    async def _handle_item_tag(self, channel: ET.Element) -> None:
        """Handle the item tag in the podcast rss."""
        file_date_string = get_file_date_string(channel)
        title = ""
        for child in channel:
            if child.tag == "title":
                title = str(child.text)
                logger.trace("Episode title: %s", title)

        for child in channel:
            if child.tag == "enclosure" or "{http://search.yahoo.com/mrss/}content" in str(child.tag):
                await self._handle_enclosure_tag(child, title, file_date_string)
            elif child.tag == "{http://www.itunes.com/dtds/podcast-1.0.dtd}image":
                await self._handle_episode_image_tag(child, title, file_date_string)

    async def _handle_enclosure_tag(self, child: ET.Element, title: str, file_date_string: str) -> None:
        """Handle the enclosure tag in the podcast rss."""
        logger.trace("Enclosure, URL: %s", child.attrib.get("url", ""))
        title = self._cleanup_file_name(title)
        url = child.attrib.get("url", "")
        child.attrib["url"] = ""
        for audio_format in AUDIO_FORMATS:
            new_audio_format = audio_format
            if audio_format in url:
                if audio_format == ".wav":
                    new_length = await self._handle_wav(url, title, audio_format, file_date_string)
                    new_audio_format = ".mp3"
                    child.attrib["type"] = "audio/mpeg"
                    child.attrib["length"] = str(new_length)
                else:
                    await self._download_asset(url, title, audio_format, file_date_string)
                child.attrib["url"] = self._content_url(f"{file_date_string}-{title}{new_audio_format}")

    async def _handle_episode_image_tag(
        self,
        child: ET.Element,
        title: str,
        file_date_string: str,
    ) -> None:
        """Handle the episode image tag in the podcast rss."""
        title = self._cleanup_file_name(title)
        url = child.attrib.get("href", "")
        for filetype in IMAGE_FORMATS:
            if filetype in url:
                await self._download_asset(url, title, filetype, file_date_string)
                child.attrib["href"] = self._content_url(f"{file_date_string}-{title}{filetype}")

    # region Helpers

    def _content_url(self, file_name: str) -> str:
        """Public URL of a file in this podcast's content directory."""
        return f"{self._app_config.inet_path.encoded_string()}content/{self._podcast.name_one_word}/{file_name}"

    def _cleanup_file_name(self, file_name: str) -> str:
        """Convert a file name into a URL-safe slug format.

        Standardizes names by removing common podcast prefixes/suffixes and
        converting to hyphenated lowercase alphanumeric format.
        """
        # Standardise. Patterns must stay exactly equivalent to the old replace chain,
        # since the slugs name already-archived files on disk/s3.
        file_name = re.sub(r"\[AUDIO\]|\[Audio\]|\[audio\]|AUDIO|\(Audio Only\)|\(Audio only\)", "", file_name)
        file_name = re.sub(r"Ep\. |Ep: |Episode: |Episode ", "Ep ", file_name)

        # Generate Slug, everything that isn't alphanumeric becomes a hyphen, runs collapse to one
        file_name = re.sub(r"[^a-zA-Z0-9-]", " ", file_name)
        file_name = "-".join(file_name.split())

        logger.trace("[%s] Clean Filename: '%s'", self._podcast.name_one_word, file_name)
        return file_name
