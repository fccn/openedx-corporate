"""
Tests for the common settings that the app adds to the LMS and CMS.
"""

from types import SimpleNamespace

from partner_catalog.settings.common import plugin_settings

PLATFORM_SEARCH_ENGINE = "search.meilisearch.MeilisearchEngine"


def test_search_engine_is_left_to_the_platform():
    """
    The app does not replace the LMS search engine: the catalog filter it used to install
    dropped every in-course search result (fccn/nau-technical#1238).
    """
    settings = SimpleNamespace(INSTALLED_APPS=[], REST_FRAMEWORK={}, SEARCH_ENGINE=PLATFORM_SEARCH_ENGINE)

    plugin_settings(settings)

    assert settings.SEARCH_ENGINE == PLATFORM_SEARCH_ENGINE
