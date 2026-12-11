import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING

import pytest

from archivepodcast.downloader.helpers import find_source_leaks, tree_no_episodes
from tests.constants import DUMMY_RSS_STR

if TYPE_CHECKING:
    from pathlib import Path


def test_tree_no_episodes_none() -> None:
    """Test tree_no_episodes with None input."""
    assert tree_no_episodes(None) is True


def test_tree_no_episodes_with_episodes() -> None:
    """Test tree_no_episodes with episodes present."""
    tree = ET.fromstring(bytes(DUMMY_RSS_STR, encoding="utf-8"))
    assert tree_no_episodes(ET.ElementTree(tree)) is False


def test_tree_no_episodes_with_episodes_disk(tmp_path: Path) -> None:
    """Test tree_no_episodes with episodes present."""
    rss_path = tmp_path / "test.rss"
    rss_path.write_text(DUMMY_RSS_STR)

    with rss_path.open() as file:
        tree = ET.parse(file)

    assert tree_no_episodes(tree) is False


TOKEN = "FakeToken0123456789abcdefABCDEF00"  # Not a real token


@pytest.mark.parametrize(
    ("source_url", "feed_text", "leaks"),
    [
        # Patreon style: token in the query, reused as a path segment in signed enclosure urls
        (f"https://www.patreon.com/rss/111?auth={TOKEN}&show=222", f"/api/rss/u/{TOKEN}/e/1.mp3?sig=x", 1),
        (f"https://www.patreon.com/rss/111?auth={TOKEN}&show=222", "collection/222 clean", 0),
        # Token-like path segment
        (f"https://feeds.example.com/private/{TOKEN}/feed.xml", f"https://feeds.example.com/private/{TOKEN}/", 1),
        # Readable slugs are not secrets
        ("https://feeds.example.com/my-awesome-podcast-feed/rss", "https://example.com/my-awesome-podcast-feed", 0),
        # Basic auth password
        ("https://user:hunter2hunter2@example.com/feed", "hunter2hunter2", 1),
    ],
)
def test_find_source_leaks(source_url: str, feed_text: str, leaks: int) -> None:
    """Secrets from the source url are found anywhere in the feed."""
    tree: ET.ElementTree[ET.Element] = ET.ElementTree(
        ET.fromstring(f"<rss><channel><link>{feed_text}</link></channel></rss>")
    )
    assert len(find_source_leaks(tree, source_url)) == leaks
