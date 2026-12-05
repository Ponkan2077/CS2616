from django.conf import settings

from .map_tiles import tile_config


def static_version(request):
    """Makes STATIC_VERSION available in every template as {{ STATIC_VERSION }},
    for cache-busting static JS/CSS: {% static 'js/x.js' %}?v={{ STATIC_VERSION }}
    See the STATIC_VERSION comment in project/settings.py for why this exists."""
    return {"STATIC_VERSION": settings.STATIC_VERSION}


def map_tiles(request):
    """Makes the street-map tile settings available in every template as
    {{ map_tile_config }}; base.html hands them to the JS (see farmmap/map_tiles.py)."""
    return {"map_tile_config": tile_config()}
