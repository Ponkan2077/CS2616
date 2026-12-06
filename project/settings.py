import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Set DJANGO_SECRET_KEY in the environment (PythonAnywhere: Web tab ->
# Environment variables, or the WSGI file) before real farmers use the site.
# The fallback below is the old development key, so nothing changes until the
# variable is set. That key is public on GitHub, so once the variable is set
# the old key should never be used again.
SECRET_KEY = os.environ.get(
    'DJANGO_SECRET_KEY',
    'django-insecure-rubberguard-thesis-prototype-2025-change-in-production',
)

DEBUG = True

ALLOWED_HOSTS = ['*']  # PythonAnywhere: add your .pythonanywhere.com domain here

# Required so Django trusts POST requests coming from this site's own
# domain (Django 4+ requires the scheme to be included explicitly). Only this
# site's host is listed: a "*.pythonanywhere.com" wildcard would also trust
# every other PythonAnywhere customer's site.
CSRF_TRUSTED_ORIGINS = [
    'https://reyursus.pythonanywhere.com',
]

# On a CSRF mismatch (commonly a dropped mobile connection during /login/),
# redirect to a fresh login form instead of showing Django's raw 403 page.
CSRF_FAILURE_VIEW = 'farmmap.views.csrf_failure'

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.staticfiles',
    'django.contrib.sessions',
    'django.contrib.messages',
    'farmmap',
]

MIDDLEWARE = [
    # First, so every HTML/JSON response (the farm map embeds a few thousand
    # markers in its page) is compressed for browsers that accept gzip.
    'django.middleware.gzip.GZipMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'farmmap.middleware.NoCacheForAuthenticatedUsersMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'project.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'farmmap.context_processors.static_version',
                'farmmap.context_processors.map_tiles',
                'farmmap.context_processors.roles',
            ],
        },
    },
]

WSGI_APPLICATION = 'project.wsgi.application'

# SQLite database — stores users, farms, trees, scan history
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
        # SQLite allows one writer at a time. Several farmers syncing bulk
        # uploads at once would otherwise fail after Django's default 5 s
        # wait with "database is locked"; 20 s lets the queue drain instead.
        'OPTIONS': {'timeout': 20},
    }
}

# Shared cache. Django's default (in-memory) cache is separate for every web
# worker, so the login lockout, the daily upload/analyze limits and the
# disease-class lookup would all be counted or cleared per worker. A file
# cache is visible to every worker, so they behave the same with 1, 2 or 3.
# Django creates the folder on first use.
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
        'LOCATION': BASE_DIR / 'django_cache',
    }
}

# Checked on sign-up and password change (not on existing passwords): at
# least 8 characters, not a common password, not all digits, not too close
# to the username. Without this list Django accepts any password, "1234"
# included.
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Sessions stored in the database (requires migrate)
SESSION_ENGINE = 'django.contrib.sessions.backends.db'

# Where Django redirects after login/logout
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'login'

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Manila'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'  # for PythonAnywhere collectstatic

# Browsers send the Referer header on cross-origin requests only if the page's
# Referrer-Policy allows it. Django's default ("same-origin") sends none, so the
# map-tile requests to OpenStreetMap arrived with no Referer, and OpenStreetMap's
# tile usage policy blocks those ("Access blocked: Referer is required").
# This sends just the site's address (no page path) to other sites.
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'

# Street-map tile service. OpenStreetMap's public servers are fine for a thesis
# demo but are not meant for heavy or commercial use. To switch, set these
# environment variables (PythonAnywhere: Web tab -> Environment variables) and
# reload -- no code change. Details in farmmap/map_tiles.py.
#   MAP_TILE_PROVIDER = osm | maptiler | stadia | custom
#   MAP_TILE_API_KEY  = <key from the provider's dashboard>
MAP_TILE_PROVIDER = os.environ.get('MAP_TILE_PROVIDER', 'osm')
MAP_TILE_API_KEY = os.environ.get('MAP_TILE_API_KEY', '')
MAP_TILE_URL = os.environ.get('MAP_TILE_URL', '')
MAP_TILE_ATTRIBUTION = os.environ.get('MAP_TILE_ATTRIBUTION', '')

# Cache-busting suffix appended to every static JS/CSS <script>/<link> tag
# as ?v=<STATIC_VERSION> (see farmmap/context_processors.py). Computed once
# when this process starts, so it changes on its own every time the app is
# reloaded on PythonAnywhere -- no manual version bump needed, and no more
# "I updated the file but the browser is still running the old one."
import time as _time
STATIC_VERSION = str(int(_time.time()))

# Local storage by default; switches to cloud storage automatically if
# configured. See project/storage_config.py for provider setup and
# recommendations -- kept in its own module so switching cloud storage
# providers never requires touching this settings file.
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

from .storage_config import get_storages_setting, CLOUD_STORAGE_ENABLED

if CLOUD_STORAGE_ENABLED:
    STORAGES = {
        'default': get_storages_setting(),
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    }

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# --- GPS quality rules (used by save_detection in farmmap/views.py) ---------
# Worst horizontal accuracy, in metres, a scan's GPS fix may report and still
# be saved. Keep in step with GPS_MAX_ACCURACY_M in static/js/gps_exif.js,
# which applies the same limit on the phone before a photo is accepted.
GPS_MAX_ACCURACY_M = 50
# A new location this far from the average of the farm's existing trees is
# treated as a bad fix (cell-tower or stale position) rather than a real tree.
# Only checked once the farm has FARM_DISTANCE_CHECK_MIN_TREES trees.
FARM_MAX_DISTANCE_KM = 5
FARM_DISTANCE_CHECK_MIN_TREES = 10
# When a farm has an estimated size (hectares), the limit above tightens to
# FARM_SIZE_DISTANCE_FACTOR times the radius of a circle of that area, so a
# photo taken on another farm is refused even if it is only a few hundred
# metres away. Never below FARM_MIN_DISTANCE_KM (size estimates are rough).
FARM_SIZE_DISTANCE_FACTOR = 3
FARM_MIN_DISTANCE_KM = 0.5

# A farm an administrator registered with GPS coordinates: how far from that
# point (km) a photo's GPS may be and still count as taken on the farm, when
# the farm has no size entered. With a size, the size-based limit above applies
# (never below FARM_MIN_DISTANCE_KM). Unlike farms without registered GPS, this
# is checked from the very first photo.
FARM_REGISTERED_MATCH_KM = 1.0

# Farm map tiles: each tree gets its own square tile on the heatmap. The edge
# is kept between 2.6 m and 3 m (see farmmap/tiles.py).
FARM_TILE_SIZE_M = 3.0
# How far (metres) the heatmap tints the tiles around a diseased tree's own
# tile. A placeholder until the expert gives the real distance; the Heatmap
# panel has a slider so different values can be tried on a farm.
FARM_HEAT_DISTANCE_M = 6

# How long (seconds) the signed result from /detection/analyze/ stays valid
# for /detection/save/, so the model isn't run a second time at save.
ANALYSIS_TOKEN_MAX_AGE_S = 2 * 60 * 60
