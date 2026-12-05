"""Tile grid for the farm map.

Every tree that has a GPS position gets its own square tile on the map, about
3 m on a side (the real spacing between rubber trees in a row). The heatmap
colours these tiles instead of drawing circles.

How a position becomes a tile
  * The ground is cut into a fixed grid of squares. A square is named by its
    (row, col). The grid does not depend on which trees a farm has, so a tree's
    tile does not move when other trees are added.
  * Two trees can fall in the same square (phone GPS is only good to a few
    metres, and a cached fix can be reused for a whole scanning session). The
    tile is "designated" to one tree, so the later tree is moved to the nearest
    free square. Trees are handled in the order given (oldest first), so a tree
    that already has a tile keeps it.

The browser rebuilds each tile's corners from (row, col) with the same
formulas as tile_bounds() below (see static/js/farm_map.js), so only the row,
column and the two grid numbers are sent to the page.
"""

import math

from django.conf import settings

EARTH_RADIUS_M = 6371008.8

# The tile edge is meant to be between 2.6 m and 3 m. FARM_TILE_SIZE_M in
# project/settings.py picks the value; anything outside the range is pulled in.
MIN_TILE_SIZE_M = 2.6
MAX_TILE_SIZE_M = 3.0
DEFAULT_TILE_SIZE_M = 3.0

# Farthest (in tiles) a tree may be moved from the square its GPS fix is in.
# Past this the tree is not given a tile (it still shows on the Markers view).
_MAX_SHIFT_TILES = 60


def get_tile_size_m():
    try:
        size = float(getattr(settings, "FARM_TILE_SIZE_M", DEFAULT_TILE_SIZE_M))
    except (TypeError, ValueError):
        size = DEFAULT_TILE_SIZE_M
    if not math.isfinite(size):
        size = DEFAULT_TILE_SIZE_M
    return min(max(size, MIN_TILE_SIZE_M), MAX_TILE_SIZE_M)


def grid_ref_lat(lats):
    """Latitude the grid is laid out at: the mean latitude rounded to half a
    degree. Fixed like this (instead of the exact mean) so the tiles do not
    shift every time a tree is added."""
    lats = list(lats)
    if not lats:
        return 0.0
    return round(sum(lats) / len(lats) * 2) / 2


def _xy_m(lat, lng, ref_lat):
    # Local flat-earth metres: x east, y north. Plenty accurate over a farm.
    return (
        math.radians(lng) * EARTH_RADIUS_M * math.cos(math.radians(ref_lat)),
        math.radians(lat) * EARTH_RADIUS_M,
    )


def snap(lat, lng, size_m, ref_lat):
    """The (row, col) of the square a position falls in."""
    x, y = _xy_m(lat, lng, ref_lat)
    return math.floor(y / size_m), math.floor(x / size_m)


def tile_bounds(row, col, size_m, ref_lat):
    """((south, west), (north, east)) corners of a tile, in degrees."""
    cos_ref = math.cos(math.radians(ref_lat))
    south = math.degrees(row * size_m / EARTH_RADIUS_M)
    north = math.degrees((row + 1) * size_m / EARTH_RADIUS_M)
    west = math.degrees(col * size_m / (EARTH_RADIUS_M * cos_ref))
    east = math.degrees((col + 1) * size_m / (EARTH_RADIUS_M * cos_ref))
    return (south, west), (north, east)


def assign_tiles(items, size_m=None, ref_lat=None):
    """Gives every item its own tile.

    items: (key, lat, lng) tuples, handled in the order given.
    Returns {key: (row, col)} plus the grid used: (assignments, size_m, ref_lat).
    An item that cannot be placed within _MAX_SHIFT_TILES of its own square is
    left out of the result.
    """
    items = list(items)
    size_m = size_m or get_tile_size_m()
    if ref_lat is None:
        ref_lat = grid_ref_lat(lat for _, lat, _ in items)

    taken = set()
    assigned = {}
    # For each square that has already been crowded: the ring (distance in
    # tiles) where the last free square was found. Every nearer ring is full
    # by then and stays full, so the next search can start there. This keeps
    # thousands of trees that share one GPS fix from re-scanning the same
    # full squares over and over.
    ring_from = {}

    for key, lat, lng in items:
        row, col = snap(lat, lng, size_m, ref_lat)
        if (row, col) not in taken:
            taken.add((row, col))
            assigned[key] = (row, col)
            continue

        x, y = _xy_m(lat, lng, ref_lat)
        want_col, want_row = x / size_m - 0.5, y / size_m - 0.5   # tile-centre units
        ring = ring_from.get((row, col), 1)
        found = None
        while found is None and ring <= _MAX_SHIFT_TILES:
            best = None
            for dr in range(-ring, ring + 1):
                for dc in range(-ring, ring + 1):
                    if max(abs(dr), abs(dc)) != ring:
                        continue
                    cell = (row + dr, col + dc)
                    if cell in taken:
                        continue
                    dist = (cell[0] - want_row) ** 2 + (cell[1] - want_col) ** 2
                    if best is None or dist < best[0]:
                        best = (dist, cell)
            if best:
                found = best[1]
            else:
                ring += 1
        if found is None:
            continue
        ring_from[(row, col)] = ring
        taken.add(found)
        assigned[key] = found

    return assigned, size_m, ref_lat
