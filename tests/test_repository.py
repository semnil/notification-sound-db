from __future__ import annotations

import json
import posixpath
import re
import shutil
import subprocess
import tomllib
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from notification_sound_db.audio import (
    ACTIVE_ABSOLUTE_THRESHOLD_DBFS,
    ACTIVE_FRAME_MS,
    ACTIVE_RELATIVE_THRESHOLD_DB,
    ENVELOPE_MAX_POINTS,
    ENVELOPE_MIN_FRAME_MS,
)
from notification_sound_db.loudness import (
    MOMENTARY_WINDOW_SECONDS,
    SHORT_TERM_WINDOW_SECONDS,
    TAIL_PADDING_SECONDS,
)
from notification_sound_db.site import _spectrum_chart, build_site
from notification_sound_db.validation import validate_repository

ROOT = Path(__file__).resolve().parents[1]


class _InlineCodeFinder(HTMLParser):
    """Collect the inline scripts, styles and event handlers that default-src 'self' blocks."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = sorted({name for name, _ in attrs})
        if tag == "script" and "src" not in names:
            self.found.append("<script> without src")
        if tag == "style":
            self.found.append("<style> element")
        self.found.extend(
            f"{name} attribute on <{tag}>"
            for name in names
            if name == "style" or name.startswith("on")
        )


def test_current_data_is_valid() -> None:
    assert validate_repository(ROOT) == []


@pytest.mark.parametrize(
    ("relative_path", "keys"),
    [
        ("config/sources.json", ("sources", 0, "official_url")),
        ("data/sources/slack.json", ("acquisition", "official_url")),
        ("data/sources/slack.json", ("acquisition", "distribution_url")),
        ("data/sources/slack.json", ("acquisition", "metadata_url")),
    ],
)
def test_validation_rejects_urls_other_than_https(
    tmp_path: Path, relative_path: str, keys: tuple
) -> None:
    for directory in ("config", "data"):
        shutil.copytree(ROOT / directory, tmp_path / directory)
    path = tmp_path / relative_path
    record = json.loads(path.read_text(encoding="utf-8"))
    target = record
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = "javascript:alert(document.domain)"
    path.write_text(json.dumps(record), encoding="utf-8")

    errors = validate_repository(tmp_path)
    assert any(
        error.startswith(f"{relative_path}: ") and "'^https://'" in error for error in errors
    )


def test_requirements_lock_pins_every_runtime_dependency() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    lock = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    pins = {
        canonicalize_name(name): Version(version)
        for name, version in re.findall(r"^([A-Za-z0-9._-]+)==([^\s\\]+)", lock, re.MULTILINE)
    }
    for dependency in map(Requirement, project["dependencies"]):
        name = canonicalize_name(dependency.name)
        assert name in pins, f"{dependency.name} is not pinned in requirements.txt"
        assert dependency.specifier.contains(pins[name]), (
            f"requirements.txt pins {name}=={pins[name]} outside {dependency.specifier}"
        )


def test_bilingual_static_site_builds(tmp_path: Path) -> None:
    destination = build_site(ROOT, tmp_path / "site")
    for readme in ("README.md", "README.ja.md"):
        data = destination / "data"
        assert "](../LICENSE-DATA.md)" in (data / readme).read_text(encoding="utf-8")
        assert (data / "../LICENSE-DATA.md").read_bytes() == (ROOT / "LICENSE-DATA.md").read_bytes()
    assert (destination / "index.html").exists()
    assert (destination / "ja/index.html").exists()
    assert (destination / "methodology.html").exists()
    assert (destination / "ja/methodology.html").exists()
    assert len(list((destination / "sounds").glob("*.html"))) > 0
    assert len(list((destination / "ja/sounds").glob("*.html"))) > 0
    assert (destination / ".nojekyll").exists()
    assert (destination / "assets/language.js").exists()
    assert (destination / "favicon.svg").exists()
    assert (destination / "favicon.svg").read_bytes() == (
        ROOT / "web/static/favicon.svg"
    ).read_bytes()
    assert (destination / "robots.txt").read_text(encoding="utf-8") == (
        "User-agent: *\n"
        "Allow: /\n\n"
        "Sitemap: https://notification-sound-db.semnil.com/sitemap.xml\n"
    )
    english = (destination / "index.html").read_text(encoding="utf-8")
    japanese = (destination / "ja/index.html").read_text(encoding="utf-8")
    assert 'data-source="line"' in english
    assert 'data-source="line"' in japanese
    assert english.count('class="sort-button"') == 8
    assert japanese.count('class="sort-button"') == 8
    assert 'data-sort-integrated="' in english
    assert 'data-sort-true-peak="' in english
    assert '<th class="details-heading">Details</th>' in english
    assert '<th class="details-heading">詳細</th>' in japanese
    assert 'data-label="RMS"' in english
    assert 'data-label="RMS"' in japanese
    assert 'id="table-scroll-controls"' in english
    assert 'id="measurement-table-wrap" class="table-wrap" tabindex="0"' in english
    assert 'src="assets/language.js"' in english
    assert 'src="../assets/language.js"' in japanese
    assert 'hreflang="ja"' in english
    assert 'hreflang="en"' in japanese
    assert 'href="favicon.svg" type="image/svg+xml" sizes="any"' in english
    assert 'href="../favicon.svg" type="image/svg+xml" sizes="any"' in japanese
    verification = (
        '<meta name="google-site-verification" '
        'content="O6oFrJyEg-Om0e19Q1QZpGG3DeKfy0ggL_tQWnAaWgI" />'
    )
    assert verification in english
    assert verification in japanese
    content_security_policy = (
        '<meta http-equiv="Content-Security-Policy" content="default-src \'self\'; '
        "object-src 'none'; base-uri 'none'; form-action 'none'\">"
    )
    for page in destination.rglob("*.html"):
        html = page.read_text(encoding="utf-8")
        assert content_security_policy in html, page
        finder = _InlineCodeFinder()
        finder.feed(html)
        assert finder.found == [], page
    feedback_url = "https://github.com/semnil/notification-sound-db/issues/1"
    assert f'href="{feedback_url}"' in english
    assert f'href="{feedback_url}"' in japanese
    assert ">Report an issue</a>" in english
    assert ">問題を報告</a>" in japanese
    detail_path = next((destination / "sounds").glob("*.html"))
    detail = detail_path.read_text(encoding="utf-8")
    assert 'class="level-chart"' in detail
    assert 'class="chart-level-line"' in detail
    assert "Short-window RMS level over time" in detail
    assert 'class="spectrum-chart"' in detail
    assert 'class="spectrum-bar"' in detail
    assert "Frequency (Hz)" in detail
    assert "Band energy (dBFS)" in detail

    japanese_detail_path = next((destination / "ja/sounds").glob("*.html"))
    japanese_detail = japanese_detail_path.read_text(encoding="utf-8")
    assert "周波数（Hz）" in japanese_detail
    assert "帯域エネルギー（dBFS）" in japanese_detail
    assert "横軸は周波数、縦軸は帯域エネルギーです。" in japanese_detail

    sitemap = ElementTree.parse(destination / "sitemap.xml")
    sitemap_namespace = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    sitemap_urls = sitemap.findall("s:url", sitemap_namespace)
    asset_count = len(list((ROOT / "data/assets").glob("*.json")))
    assert len(sitemap_urls) == 2 * (asset_count + 2)
    locations = {
        node.find("s:loc", sitemap_namespace).text
        for node in sitemap_urls
    }
    assert {
        "https://notification-sound-db.semnil.com/",
        "https://notification-sound-db.semnil.com/ja/",
    } <= locations
    for node in sitemap_urls:
        alternates = node.findall("{http://www.w3.org/1999/xhtml}link")
        assert {alternate.attrib["hreflang"] for alternate in alternates} == {
            "en",
            "ja",
            "x-default",
        }


def test_methodology_language_switch_keeps_current_page(tmp_path: Path) -> None:
    destination = build_site(ROOT, tmp_path / "site")
    english = (destination / "methodology.html").read_text(encoding="utf-8")
    japanese = (destination / "ja/methodology.html").read_text(encoding="utf-8")
    assert 'class="language-link" href="ja/methodology.html"' in english
    assert 'class="language-link" href="../methodology.html"' in japanese


def test_japanese_pages_link_to_japanese_pages(tmp_path: Path) -> None:
    destination = build_site(ROOT, tmp_path / "site")
    outside = []
    for page in sorted((destination / "ja").rglob("*.html")):
        page_path = page.relative_to(destination).as_posix()
        for tag in re.findall(r"<a\b[^>]*>", page.read_text(encoding="utf-8")):
            href = re.search(r'\bhref="([^"]+)"', tag)
            if not href or "language-link" in tag or re.match(r"https?:|#", href[1]):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(page_path), href[1]))
            if not target.startswith(("ja/", "data/")):
                outside.append(f"{page_path} -> {href[1]}")
    assert outside == []


def test_pages_other_than_the_list_have_their_own_title_and_description(tmp_path: Path) -> None:
    destination = build_site(ROOT, tmp_path / "site")

    def head(page: Path) -> tuple[str, str, str]:
        html = page.read_text(encoding="utf-8")
        title = re.search(r"<title>([^<]*)</title>", html)[1]
        description = re.search(r'<meta name="description" content="([^"]*)"', html)[1]
        og = re.search(r'<meta property="og:description" content="([^"]*)"', html)[1]
        return title, description, og

    for prefix in ("", "ja/"):
        list_title, list_description, _ = head(destination / f"{prefix}index.html")
        pages = [destination / f"{prefix}methodology.html"]
        pages += sorted((destination / f"{prefix}sounds").glob("*.html"))
        shared = []
        for page in pages:
            title, description, og = head(page)
            assert og == description, page
            if title == list_title or description == list_description:
                shared.append(page.relative_to(destination).as_posix())
        assert shared == []
        sound = head(next(iter(sorted((destination / f"{prefix}sounds").glob("*.html")))))
        assert "LUFS" in sound[1] and "dBTP" in sound[1]


def test_spectrum_chart_places_frequency_horizontally_and_energy_vertically() -> None:
    asset = {
        "spectrum": {
            "third_octave_band_energy_dbfs": [
                {"center_hz": 25.0, "energy_dbfs": -80.0},
                {"center_hz": 31.5, "energy_dbfs": -20.0},
            ]
        }
    }
    chart = _spectrum_chart(asset)
    low_frequency, high_frequency = chart["bands"]

    assert low_frequency["x"] < high_frequency["x"]
    assert low_frequency["y"] > high_frequency["y"]
    assert low_frequency["height"] < high_frequency["height"]


def test_analysis_profile_matches_implementation() -> None:
    profile = json.loads((ROOT / "config/analysis-profile.json").read_text(encoding="utf-8"))
    assert profile["rms"]["active_frame_milliseconds"] == ACTIVE_FRAME_MS
    assert profile["rms"]["active_absolute_threshold_dbfs"] == ACTIVE_ABSOLUTE_THRESHOLD_DBFS
    assert profile["rms"]["active_relative_threshold_db"] == ACTIVE_RELATIVE_THRESHOLD_DB
    assert profile["rms"]["envelope"]["minimum_frame_milliseconds"] == ENVELOPE_MIN_FRAME_MS
    assert profile["rms"]["envelope"]["maximum_point_count"] == ENVELOPE_MAX_POINTS
    assert profile["loudness"]["momentary_window_seconds"] == MOMENTARY_WINDOW_SECONDS
    assert profile["loudness"]["short_term_window_seconds"] == SHORT_TERM_WINDOW_SECONDS
    assert profile["loudness"]["tail_padding_seconds"] == TAIL_PADDING_SECONDS


def test_repository_contains_no_source_audio_or_vendor_packages() -> None:
    prohibited = {
        ".aif",
        ".aiff",
        ".caf",
        ".dmg",
        ".flac",
        ".m4a",
        ".mp3",
        ".ogg",
        ".opus",
        ".pkg",
        ".wav",
    }
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    found = [
        name
        for name in listing.split("\0")
        if PurePosixPath(name).suffix.lower() in prohibited
    ]
    assert found == []
