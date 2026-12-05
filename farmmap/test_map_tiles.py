"""Tests for the configurable street-map tile service and the Referer fix.

Run with:  python manage.py test farmmap.test_map_tiles

OpenStreetMap's tile policy blocks requests that carry no Referer. Django's
default Referrer-Policy ("same-origin") sent none on cross-origin tile requests,
so the policy is set explicitly, and the tile service itself is now a setting.
"""
import json
import re

from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings

from farmmap.map_tiles import OSM_TILE_URL, tile_config


class TileConfigTests(SimpleTestCase):
    def test_default_is_openstreetmap_without_a_key(self):
        cfg = tile_config()
        self.assertEqual(cfg["provider"], "osm")
        self.assertEqual(cfg["url"], OSM_TILE_URL)
        self.assertNotIn("{s}", cfg["url"])        # OSM retired the a/b/c subdomains
        self.assertIn("OpenStreetMap", cfg["attribution"])

    @override_settings(MAP_TILE_PROVIDER="maptiler", MAP_TILE_API_KEY="abc123")
    def test_maptiler_preset_puts_the_key_in_the_url(self):
        cfg = tile_config()
        self.assertEqual(cfg["provider"], "maptiler")
        self.assertIn("api.maptiler.com", cfg["url"])
        self.assertIn("key=abc123", cfg["url"])
        self.assertNotIn("{key}", cfg["url"])
        for part in ("{z}", "{x}", "{y}"):
            self.assertIn(part, cfg["url"])
        self.assertIn("MapTiler", cfg["attribution"])

    @override_settings(MAP_TILE_PROVIDER="stadia", MAP_TILE_API_KEY="k-1")
    def test_stadia_preset_puts_the_key_in_the_url(self):
        cfg = tile_config()
        self.assertEqual(cfg["provider"], "stadia")
        self.assertIn("tiles.stadiamaps.com", cfg["url"])
        self.assertIn("api_key=k-1", cfg["url"])

    @override_settings(MAP_TILE_PROVIDER="maptiler", MAP_TILE_API_KEY="")
    def test_provider_without_a_key_falls_back_to_osm(self):
        self.assertEqual(tile_config()["provider"], "osm")

    @override_settings(MAP_TILE_PROVIDER="nonsense", MAP_TILE_API_KEY="x")
    def test_unknown_provider_falls_back_to_osm(self):
        cfg = tile_config()
        self.assertEqual((cfg["provider"], cfg["url"]), ("osm", OSM_TILE_URL))

    @override_settings(MAP_TILE_PROVIDER="MapTiler ", MAP_TILE_API_KEY=" abc ")
    def test_name_and_key_are_trimmed_and_case_insensitive(self):
        cfg = tile_config()
        self.assertEqual(cfg["provider"], "maptiler")
        self.assertIn("key=abc", cfg["url"])

    @override_settings(MAP_TILE_PROVIDER="custom", MAP_TILE_API_KEY="zzz",
                       MAP_TILE_URL="https://tiles.example.com/{z}/{x}/{y}.png?token={key}",
                       MAP_TILE_ATTRIBUTION="© Example")
    def test_custom_url_is_used_with_its_key_and_credit(self):
        cfg = tile_config()
        self.assertEqual(cfg["provider"], "custom")
        self.assertEqual(cfg["url"], "https://tiles.example.com/{z}/{x}/{y}.png?token=zzz")
        self.assertEqual(cfg["attribution"], "© Example")

    @override_settings(MAP_TILE_PROVIDER="custom", MAP_TILE_URL="https://tiles.example.com/tile.png")
    def test_custom_url_without_zxy_falls_back_to_osm(self):
        self.assertEqual(tile_config()["provider"], "osm")

    @override_settings(MAP_TILE_PROVIDER="custom", MAP_TILE_API_KEY="",
                       MAP_TILE_URL="https://tiles.example.com/{z}/{x}/{y}.png?token={key}")
    def test_custom_url_that_needs_a_key_but_has_none_falls_back_to_osm(self):
        self.assertEqual(tile_config()["provider"], "osm")

    @override_settings(MAP_TILE_ATTRIBUTION="© My credit")
    def test_attribution_can_be_overridden_for_any_provider(self):
        self.assertEqual(tile_config()["attribution"], "© My credit")

    def test_referrer_policy_is_sent_to_the_browser_for_tile_requests(self):
        self.assertEqual(tile_config()["referrerPolicy"], "strict-origin-when-cross-origin")


class RefererPolicyTests(TestCase):
    """The actual cause of the OpenStreetMap 'usage policy' block."""

    def test_setting_lets_the_site_address_through_to_other_sites(self):
        self.assertEqual(settings.SECURE_REFERRER_POLICY, "strict-origin-when-cross-origin")

    def test_responses_carry_the_header(self):
        r = self.client.get("/login/")
        self.assertEqual(r["Referrer-Policy"], "strict-origin-when-cross-origin")

    def test_security_middleware_is_what_sets_it(self):
        self.assertIn("django.middleware.security.SecurityMiddleware", settings.MIDDLEWARE)


class PageReceivesTileConfigTests(TestCase):
    def setUp(self):
        User.objects.create_user("t", password="pw-Strong-123")
        self.client.login(username="t", password="pw-Strong-123")

    def config_on(self, path):
        html = self.client.get(path).content.decode()
        m = re.search(r'<script id="rg-map-tiles" type="application/json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(m, f"{path} has no tile config")
        return json.loads(m.group(1))

    def test_pages_carry_the_config(self):
        cfg = self.config_on("/")
        self.assertEqual(cfg["url"], OSM_TILE_URL)

    @override_settings(MAP_TILE_PROVIDER="maptiler", MAP_TILE_API_KEY="abc123")
    def test_configured_provider_reaches_the_page(self):
        cfg = self.config_on("/")
        self.assertEqual(cfg["provider"], "maptiler")
        self.assertIn("key=abc123", cfg["url"])

    def test_no_script_still_hard_codes_a_tile_server(self):
        import pathlib
        js = pathlib.Path(settings.BASE_DIR, "static", "js")
        hits = [p.name for p in js.glob("*.js") if "tile.openstreetmap.org" in p.read_text(encoding="utf-8")
                and p.name != "theme.js"]
        self.assertEqual(hits, [], "page scripts must use RG.baseTileLayer(), not a fixed URL")
