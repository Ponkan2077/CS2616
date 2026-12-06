# RubberGuard: post-defense revisions

Status of each revision requested after the defense. "Done" means it is in the
code and covered by tests (`python manage.py test`).

## Model training and dataset

| Revision | Status |
|---|---|
| Start labeling and annotating datasets now, with reasonable assumptions | Not in this repository (data and notebooks live elsewhere) |
| More than 3 samples per disease class in validation and testing sets | Not in this repository |
| Retrain the CNN with additional data, especially validation and testing | Not in this repository |
| Training and validation curves converge, or have a minimal gap | Not in this repository |

The website only calls the trained model through `farmmap/ai_inference.py`, so a
retrained model needs no website change as long as the class names match the
`DiseaseClass` rows.

## Website: disease visualization

| Revision | Status |
|---|---|
| Separate indicator for trees with more than one disease | Done. In the marker view a tree with several diseases gets an extra ring and a "Multiple diseases" filter and legend entry; in the heatmap its tile is split in two colours and the panel shows a count. |
| Lighter colour palette for disease indicators in the map section | Done (`MAP_LIGHTEN` in `static/js/farm_map.js`). The heatmap uses a bolder tint (`HEAT_LIGHTEN`) so it stays readable on both light and dark map backgrounds. |
| Combined heatmap for all diseases, one colour per disease, no dots | Done. Each tree has its own 2.6 to 3 m tile (`farmmap/tiles.py`, one tree per tile). The heatmap colours the tiles as a matrix of touching cells; the colour is the disease, and the deeper the colour, the more sick trees are nearby. |
| Ask the expert for the right distance threshold for the heatmap | Waiting on the expert. `FARM_HEAT_DISTANCE_M = 6` in `project/settings.py` is a placeholder; change that one number and the map and its scale caption follow. |

## Website: dashboard

| Revision | Status |
|---|---|
| Show which farm has the most detected diseases | Done. A ranking card on the dashboard (`_get_most_affected_farms`). Administrators see every farm in it; a farmer sees only their own. It counts trunk diseases only, which is how the dashboard, farm page and reports already count. The map also counts root diseases, so a farm's number on the dashboard can be lower than the map's total. |

## Farm mapping

| Revision | Status |
|---|---|
| Farmers estimate and enter their farm size | Done (`Farm.size_ha`, in hectares). The administrator enters it when registering the farm, from what the farmer says; the farmer the farm is assigned to can change it later. |
| Extract GPS from uploaded images and plot trees if the position matches the farm | Done. Reading GPS from a photo's EXIF data already existed (`static/js/gps_exif.js`). The farmer gives their farm's GPS coordinates to an administrator, who registers them (see User management). From the first photo, a photo is added to the farm only when its GPS position is near that registered point: within the distance that fits the farm's size (never under 0.5 km), or `FARM_REGISTERED_MATCH_KM` (1 km) when no size is entered. Farms made before this have no registered point and are still judged by where their existing trees are. |

## User management

| Revision | Status |
|---|---|
| ARM user profiles (read as admin role management) | Done. Two roles: **administrator** (a staff or superuser account) and **farmer** (everyone who signs up). Administrators have a Users & Roles page, can open every farm, and register farms. A superuser can promote a farmer to administrator or back; nobody can change their own role. `farmmap/roles.py` holds the rules. If ARM meant something else, tell me. |
| Farmers give an administrator their farm's GPS; the administrator creates the farm for them; they then upload photos | Done. Farmers can no longer create farms. An administrator opens Register Farm, enters the farm's GPS coordinates (pasted as "6.9214, 122.0790"), picks the farmer's account, and optionally the size. The farmer sees the farm straight away. |
| Several farmers registered under one farm | Done (`FarmMember`). Only administrators add or remove farmers; a farmer can leave a farm. Members can scan and view, but cannot change the farm's details. The farmer the farm was assigned to can still set its estimated size. |

Needs `python manage.py migrate` (migrations 0015 and 0016). To make the first administrator, run `python manage.py createsuperuser`; that account can then promote others on the Users & Roles page.

## Mapping infrastructure

| Revision | Status |
|---|---|
| Consider a paid mapping service or an alternative to OpenStreetMap | Done as a setting. The street map now comes from one place (`farmmap/map_tiles.py`) and is chosen by environment variables: `MAP_TILE_PROVIDER` (`osm`, `maptiler`, `stadia` or `custom`) and `MAP_TILE_API_KEY`. |
| OpenStreetMap "usage policy" block | Fixed at its likely cause. Django's default `Referrer-Policy` (`same-origin`) removed the Referer header from tile requests, and OpenStreetMap's tile policy rejects requests without one. `SECURE_REFERRER_POLICY` is now `strict-origin-when-cross-origin`, and the tile layers ask for that policy explicitly. |

### Which map services are used

- Street map: OpenStreetMap's public tile servers (free, no key) unless
  `MAP_TILE_PROVIDER` is set.
- Satellite view on the heatmap: Esri World Imagery (no key in the code). Its
  terms of use should be read before the site is used beyond the thesis.
- Free tiers worth considering for a non-commercial thesis: MapTiler (100,000
  requests a month, no card) and Stadia Maps (200,000 credits a month). Both
  need a paid plan for commercial use (MapTiler Flex about 30 USD a month,
  Stadia Starter about 20 USD a month). Check current limits on their pricing
  pages before choosing.
- Tile keys are visible to the browser by nature. Restrict the key to the
  site's domain in the provider's dashboard.

### Switching provider on PythonAnywhere

1. Create a key at the provider and copy the tile URL they show for raster
   tiles (the `maptiler` and `stadia` presets follow their documented URLs).
2. Web tab, Environment variables: set `MAP_TILE_PROVIDER` and
   `MAP_TILE_API_KEY` (for any other provider, use `custom` and set
   `MAP_TILE_URL` with `{z}`, `{x}`, `{y}` and `{key}`).
3. Reload the web app. If the provider name or key is wrong, the map falls back
   to OpenStreetMap instead of going blank.
