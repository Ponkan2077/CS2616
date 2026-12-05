"""Which map-tile service the website draws its street map from.

Everything that shows a street map (farm map, tree page, dashboard, bulk upload,
interventions) asks for its tiles through one place, so switching service is a
settings change and not a code change:

    MAP_TILE_PROVIDER   osm (default) | maptiler | stadia | custom
    MAP_TILE_API_KEY    the key from the provider's dashboard (not needed for osm)
    MAP_TILE_URL        only for "custom": a full tile URL with {z}/{x}/{y} in it
                        (put {key} where the API key goes)
    MAP_TILE_ATTRIBUTION  optional; overrides the credit line shown on the map

The key is sent to the visitor's browser (the browser is what downloads tiles),
so it is never secret. In the provider's dashboard, limit it to this site's
domain so nobody else can spend its quota.

The presets are the providers' documented raster-tile URLs; check them against
the provider's dashboard when you create the key, and use "custom" if a provider
changes theirs.
"""
from django.conf import settings

OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_ATTRIBUTION = "© OpenStreetMap contributors"

PROVIDERS = {
    "osm": {
        "url": OSM_TILE_URL,
        "attribution": OSM_ATTRIBUTION,
        "maxNativeZoom": 19,
    },
    "maptiler": {
        "url": "https://api.maptiler.com/maps/streets-v2/{z}/{x}/{y}.png?key={key}",
        "attribution": '© <a href="https://www.maptiler.com/copyright/">MapTiler</a> © OpenStreetMap contributors',
        "maxNativeZoom": 20,
    },
    "stadia": {
        "url": "https://tiles.stadiamaps.com/tiles/alidade_smooth/{z}/{x}/{y}{r}.png?api_key={key}",
        "attribution": '© <a href="https://stadiamaps.com/">Stadia Maps</a> © <a href="https://openmaptiles.org/">OpenMapTiles</a> © OpenStreetMap contributors',
        "maxNativeZoom": 20,
    },
}


def tile_config():
    """The settings the browser needs to build the street-map layer.

    Falls back to OpenStreetMap (and says nothing is wrong) whenever the chosen
    provider is unknown, a key is missing, or a custom URL has no {z}/{x}/{y} --
    a mis-typed setting should leave a working map, not a grey one.
    """
    name = (getattr(settings, "MAP_TILE_PROVIDER", "osm") or "osm").strip().lower()
    key = (getattr(settings, "MAP_TILE_API_KEY", "") or "").strip()
    custom_url = (getattr(settings, "MAP_TILE_URL", "") or "").strip()
    credit = (getattr(settings, "MAP_TILE_ATTRIBUTION", "") or "").strip()

    if name == "custom":
        url = custom_url
        preset = {"attribution": credit or OSM_ATTRIBUTION, "maxNativeZoom": 19}
        usable = all(p in url for p in ("{z}", "{x}", "{y}")) and ("{key}" not in url or bool(key))
    elif name in PROVIDERS and name != "osm":
        preset = PROVIDERS[name]
        url = preset["url"]
        usable = bool(key)
    else:
        name, preset, url, usable = "osm", PROVIDERS["osm"], OSM_TILE_URL, True

    if not usable:
        name, preset, url = "osm", PROVIDERS["osm"], OSM_TILE_URL
    else:
        url = url.replace("{key}", key)

    return {
        "provider": name,
        "url": url,
        "attribution": credit or preset["attribution"],
        "maxNativeZoom": preset["maxNativeZoom"],
        # Sends the site's address (the origin) with each tile request. OpenStreetMap's
        # tile policy requires a valid Referer from websites, and the browser default for
        # this app used to strip it (see SECURE_REFERRER_POLICY in settings.py).
        "referrerPolicy": getattr(settings, "SECURE_REFERRER_POLICY", None) or "strict-origin-when-cross-origin",
    }
