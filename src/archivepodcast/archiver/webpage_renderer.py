"""Module to render static webpages for ArchivePodcast."""

import base64
import json
import mimetypes
import time
from pathlib import Path
from typing import TYPE_CHECKING

import markdown
from anyio import Path as AsyncPath
from jinja2 import Environment, FileSystemLoader

from archivepodcast.constants import APP_DIRECTORY, JSON_INDENT
from archivepodcast.instances.health import health
from archivepodcast.instances.path_cache import s3_file_cache
from archivepodcast.instances.path_helper import get_app_paths
from archivepodcast.instances.profiler import event_times
from archivepodcast.utils.logger import get_logger
from archivepodcast.utils.s3 import s3_delete, s3_get, s3_put

from .webpages import Webpage, Webpages

if TYPE_CHECKING:
    from archivepodcast.archiver.podcast_archiver import APFileList  # pragma: no cover
    from archivepodcast.config import AppConfig, PodcastConfig  # pragma: no cover
    from archivepodcast.utils.health import PodcastArchiverHealthAPI
else:
    AppConfig = object
    PodcastConfig = object
    APFileList = object
logger = get_logger(__name__)

# Ignore system mime.types files (e.g. /etc/apache2/mime.types on macOS) so guessed
# content types are consistent across machines instead of depending on what's installed.
mimetypes.knownfiles = []
mimetypes.init()

TEMPLATE_ENV = Environment(loader=FileSystemLoader(str(APP_DIRECTORY / "templates")), autoescape=True)
TEMPLATE_ENV.filters["b64encode"] = lambda s: base64.b64encode(str(s).encode()).decode()


class WebpageRenderer:
    """Class to render static webpages for ArchivePodcast."""

    def __init__(
        self,
        app_config: AppConfig,
        podcast_list: list[PodcastConfig],
        *,
        s3: bool,
        debug: bool,
    ) -> None:
        """Initialise the WebpageRenderer object."""
        self.about_page_exists = False
        self._app_config = app_config
        self._s3 = s3

        self._podcast_list = podcast_list
        self.webpages = Webpages()
        self._debug = debug

        logger.debug("WebpageRenderer initialized with web_root: %s", get_app_paths().web_root)

    async def render_files(self) -> None:
        """Upload static files to s3 and copy index.html."""
        app_paths = get_app_paths()
        render_files_start_time = time.time()
        health.update_core_status(currently_rendering=True)

        await self._load_about_page()  # Done first since it affects the header for everything

        # robots.txt
        robots_txt_content = "User-Agent: *\nDisallow: /\n"
        self.webpages.add(path="robots.txt", mime="text/plain", content=robots_txt_content)

        # favicon.ico override, will be in static too
        favicon_path = app_paths.static_directory / "favicon.ico"
        if favicon_path.is_file():
            with favicon_path.open("rb") as favicon:
                self.webpages.add(path="favicon.ico", mime="image/x-icon", content=favicon.read())

        # Web manifest, rendered so name/theme match the app config
        self.webpages.add(
            path="static/site.webmanifest",
            mime="application/manifest+json",
            content=TEMPLATE_ENV.get_template("site.webmanifest.j2").render(app_config=self._app_config),
        )

        # Static items
        static_items_to_copy = [file for file in app_paths.static_directory.rglob("*") if file.is_file()]

        for item in static_items_to_copy:
            item_relative_path = str(item.relative_to(app_paths.static_directory))
            # Store static files with static/ prefix to match router expectations
            static_path = f"static/{item_relative_path}"
            item_mime = mimetypes.guess_type(item.name)[0] or "application/octet-stream"
            logger.trace("Registering static item: %s, mime: %s", item, item_mime)

            self.webpages.add(path=static_path, mime=item_mime, content=item.read_bytes())

        # Markdown pages
        self._render_markdown_page(
            (APP_DIRECTORY / "templates" / "guide.md").read_text(encoding="utf-8"), "guide.html", guide_layout=True
        )
        health.update_template_status("guide.html", last_rendered=int(time.time()))

        # Templates
        templates_to_render = [
            "index.html.j2",
            "health.html.j2",
            "webplayer.html.j2",
        ]

        logger.debug("Templates to render: %s", templates_to_render)

        for template_path in templates_to_render:
            output_filename = Path(template_path).name.replace(".j2", "")
            output_path = app_paths.web_root / output_filename
            logger.debug("Rendering template: %s to %s", template_path, output_path)

            template = TEMPLATE_ENV.get_template(template_path)
            current_time = int(time.time())
            rendered_output = template.render(
                app_config=self._app_config,
                podcasts=self._podcast_list,
                about_page=self.about_page_exists,
                header=self.webpages.generate_header(output_filename, debug=self._debug),
            )

            self.webpages.add(output_filename, "text/html", rendered_output)
            health.update_template_status(output_filename, last_rendered=current_time)

        logger.debug("Done rendering static pages")

        webpage_list = list({k: v for k, v in self.webpages.get_all_pages().items() if k != "filelist.html"}.values())
        await self._write_webpages(webpage_list)

        health.update_core_status(currently_rendering=False)
        event_times.set_event_time("grab_podcasts/Scrape/_render_files", time.time() - render_files_start_time)

    async def render_filelist_html(self, ap_file_list: APFileList) -> None:
        """Render filelist.html after podcast grabbing completes."""
        await self._check_s3_files()

        template_filename = "filelist.html.j2"
        output_filename = template_filename.replace(".j2", "")

        template = TEMPLATE_ENV.get_template(template_filename)

        current_time = int(time.time())

        rendered_output = template.render(
            app_config=self._app_config,
            base_url=ap_file_list.base_url,
            file_list=ap_file_list.files,
            about_page=self.about_page_exists,
            header=self.webpages.generate_header(output_filename, debug=self._debug),
        )

        self.webpages.add(path=output_filename, mime="text/html", content=rendered_output)
        health.update_template_status(output_filename, last_rendered=current_time)
        await self._write_webpages([self.webpages.get_webpage(output_filename)])

    async def write_health(self, health_api_response: PodcastArchiverHealthAPI) -> None:
        """Write the health and profile json, to disk and s3 if enabled."""
        start_time = time.time()

        health_json = health_api_response.model_dump()
        health_json_str = json.dumps(health_json, indent=JSON_INDENT)

        profile_json_str = event_times.model_dump_json(indent=JSON_INDENT)

        self.webpages.add(path="api/health", mime="application/json", content=health_json_str)
        self.webpages.add(path="api/profile", mime="application/json", content=profile_json_str)

        await self._write_webpages(
            [
                self.webpages.get_webpage("api/health"),
                self.webpages.get_webpage("api/profile"),
            ],
            force_override=True,
        )

        event_times.set_event_time("grab_podcasts/Post Scrape/write_health", time.time() - start_time)

    async def _write_webpages(self, webpages: list[Webpage], *, force_override: bool = False) -> None:
        """Write files to disk, and to s3 if needed."""
        app_paths = get_app_paths()
        s3_uploaded = 0
        s3_skipped = 0

        for webpage in webpages:
            webpage_path = Path(webpage.path)
            directory_path = app_paths.web_root / webpage_path.parent

            directory_path.mkdir(parents=True, exist_ok=True)

            page_path_local = app_paths.web_root / webpage.path
            logger.trace("Writing page locally: %s", page_path_local)
            page_content_bytes = (
                webpage.content.encode("utf-8") if isinstance(webpage.content, str) else webpage.content
            )

            with page_path_local.open("wb") as page:
                page.write(page_content_bytes)

            if self._s3:
                s3_key = webpage_path.as_posix()
                if not force_override and s3_file_cache.check_file_exists(s3_key, len(page_content_bytes)):
                    logger.trace("Skipping upload to S3 for %s as it already exists with the same size.", s3_key)
                    s3_skipped += 1
                    continue

                s3_uploaded += 1
                logger.trace("Writing page s3: %s", s3_key)

                try:
                    await s3_put(self._app_config.s3.bucket, s3_key, page_content_bytes, webpage.mime)
                    logger.trace("Uploaded page to s3: %s", s3_key)
                except Exception:
                    logger.exception("Unhandled s3 error trying to upload the file: %s", s3_key)

        pages_str = webpages[0].path if len(webpages) == 1 else f"{len(webpages)} pages"
        if self._s3:
            logger.info("Wrote %s, s3: %d uploaded, %d skipped (same size)", pages_str, s3_uploaded, s3_skipped)
        else:
            logger.info("Wrote %s", pages_str)

    def _render_markdown_page(self, md_text: str, output_filename: str, *, guide_layout: bool = False) -> None:
        """Render markdown into the shared page template and register it."""
        content = markdown.markdown(md_text, extensions=["tables"])
        if guide_layout:  # Each h2 section becomes a card in a grid, see .guides in main.css
            intro, *sections = content.split("<h2")
            cards = "".join(f'<section class="guide"><h2{section}</section>' for section in sections)
            content = f'{intro}<div class="guides">{cards}</div>'

        rendered_output = TEMPLATE_ENV.get_template("markdown.html.j2").render(
            app_config=self._app_config,
            header=self.webpages.generate_header(output_filename, debug=self._debug),
            content=content,
        )
        self.webpages.add(output_filename, mime="text/html", content=rendered_output)

    async def _load_about_page(self) -> None:
        """Create about page if needed."""
        app_paths = get_app_paths()
        about_page_md_filename = "about.md"
        about_page_md_expected_path: AsyncPath = AsyncPath(app_paths.instance_path / about_page_md_filename)
        about_page_filename = "about.html"

        about_md = ""
        if await about_page_md_expected_path.exists():  # Check if about.html exists, affects index.html so it's first.
            about_md = await about_page_md_expected_path.read_text(encoding="utf-8")
        elif self._s3:  # No local file, fall back to the bucket, e.g. Lambda where SSM can't fit it in the free tier
            about_md = (await s3_get(self._app_config.s3.bucket, about_page_md_filename)).decode("utf-8")

        if about_md:
            self._render_markdown_page(about_md, about_page_filename)
            self.about_page_exists = True
            health.update_core_status(about_page_exists=True)
            logger.info("About page exists, rendering and including")
            await self._write_webpages([self.webpages.get_webpage(about_page_filename)])
        else:
            health.update_core_status(about_page_exists=False)
            logger.debug("About page doesn't exist")

    async def _check_s3_files(self) -> None:
        """Delete unexpected objects from the s3 bucket."""
        logger.debug("Checking state of s3 bucket")
        if not self._s3:
            logger.debug("No s3 client to list files")
            return

        contents_list = await s3_file_cache.get_all(self._app_config.s3.bucket)
        if not contents_list:
            logger.info("No objects found in the bucket.")
            return

        logger.trace("S3 Bucket Contents >>>\n%s", "\n".join(obj["Key"] for obj in contents_list))
        for obj in contents_list:
            # Empty objects are application/x-directory placeholders, no real file should be empty
            if obj["Size"] == 0 or obj["Key"].startswith("/") or "//" in obj["Key"]:
                logger.warning("Unexpected S3 object (empty, leading / or //): %s DELETING", obj["Key"])
                await s3_delete(self._app_config.s3.bucket, obj["Key"])
