"""Tests for the post-defense website changes.

Run with:  python manage.py test farmmap.test_tiles_farmers_ranking

Covers: the 2.6-3 m tile grid (one tree per tile, stable, size clamped); trees
with more than one disease; farms with several farmers (who can do what); the
estimated farm size and how it tightens the "is this photo on this farm"
check; the dashboard's most-diseased-farm ranking; and that the map and
dashboard pages render.
"""
import datetime
import math
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from farmmap import tiles, views
from farmmap.models import (
    DiseaseClass, Farm, FarmMember, RubberTree, disease_names_for, farms_for_user,
)

PW = "pw-Strong-123"
AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}


def metres_to_deg_lat(m):
    return math.degrees(m / tiles.EARTH_RADIUS_M)


# --------------------------------------------------------------------------
# Tile grid
# --------------------------------------------------------------------------
class TileSizeTests(SimpleTestCase):
    @override_settings(FARM_TILE_SIZE_M=2.8)
    def test_value_in_range_is_used(self):
        self.assertEqual(tiles.get_tile_size_m(), 2.8)

    @override_settings(FARM_TILE_SIZE_M=10)
    def test_too_big_is_pulled_down_to_3_m(self):
        self.assertEqual(tiles.get_tile_size_m(), 3.0)

    @override_settings(FARM_TILE_SIZE_M=0.5)
    def test_too_small_is_pulled_up_to_2_6_m(self):
        self.assertEqual(tiles.get_tile_size_m(), 2.6)

    @override_settings(FARM_TILE_SIZE_M="not a number")
    def test_garbage_falls_back_to_default(self):
        self.assertEqual(tiles.get_tile_size_m(), tiles.DEFAULT_TILE_SIZE_M)

    @override_settings(FARM_TILE_SIZE_M=float("nan"))
    def test_nan_falls_back_to_default(self):
        self.assertEqual(tiles.get_tile_size_m(), tiles.DEFAULT_TILE_SIZE_M)

    def test_default_setting_is_within_2_6_to_3_m(self):
        self.assertGreaterEqual(tiles.get_tile_size_m(), 2.6)
        self.assertLessEqual(tiles.get_tile_size_m(), 3.0)


class TileGeometryTests(SimpleTestCase):
    REF = 7.0

    def test_a_tile_is_about_the_set_size_on_the_ground(self):
        (s, w), (n, e) = tiles.tile_bounds(100, 200, 3.0, self.REF)
        height_m = math.radians(n - s) * tiles.EARTH_RADIUS_M
        width_m = math.radians(e - w) * tiles.EARTH_RADIUS_M * math.cos(math.radians(self.REF))
        self.assertAlmostEqual(height_m, 3.0, places=6)
        self.assertAlmostEqual(width_m, 3.0, places=6)

    def test_a_position_is_inside_its_own_tile(self):
        lat, lng = 6.9213, 122.0746
        row, col = tiles.snap(lat, lng, 3.0, self.REF)
        (s, w), (n, e) = tiles.tile_bounds(row, col, 3.0, self.REF)
        self.assertTrue(s <= lat < n)
        self.assertTrue(w <= lng < e)

    def test_neighbouring_tiles_share_an_edge(self):
        (_, _), (n, e) = tiles.tile_bounds(10, 10, 2.6, self.REF)
        (s2, w2), _ = tiles.tile_bounds(11, 11, 2.6, self.REF)
        self.assertAlmostEqual(n, s2, places=12)
        self.assertAlmostEqual(e, w2, places=12)

    def test_grid_reference_is_rounded_to_half_a_degree(self):
        self.assertEqual(tiles.grid_ref_lat([6.92, 6.93]), 7.0)
        self.assertEqual(tiles.grid_ref_lat([6.6]), 6.5)
        self.assertEqual(tiles.grid_ref_lat([]), 0.0)


class AssignTilesTests(SimpleTestCase):
    LAT, LNG = 6.9, 122.0

    def row_of_trees(self, n, spacing_m):
        step = metres_to_deg_lat(spacing_m)
        return [(i, self.LAT + i * step, self.LNG) for i in range(n)]

    def test_every_tree_gets_its_own_tile(self):
        # 40 trees all reporting the exact same GPS fix.
        items = [(i, self.LAT, self.LNG) for i in range(40)]
        assigned, size, _ = tiles.assign_tiles(items)
        self.assertEqual(len(assigned), 40)
        self.assertEqual(len(set(assigned.values())), 40)
        self.assertGreaterEqual(size, 2.6)
        self.assertLessEqual(size, 3.0)

    def test_oldest_tree_keeps_the_square_its_fix_is_in(self):
        items = [(i, self.LAT, self.LNG) for i in range(5)]
        assigned, size, ref = tiles.assign_tiles(items)
        self.assertEqual(assigned[0], tiles.snap(self.LAT, self.LNG, size, ref))

    def test_a_pushed_tree_lands_next_to_its_own_square(self):
        items = [(i, self.LAT, self.LNG) for i in range(2)]
        assigned, size, ref = tiles.assign_tiles(items)
        home = tiles.snap(self.LAT, self.LNG, size, ref)
        r, c = assigned[1]
        self.assertEqual(max(abs(r - home[0]), abs(c - home[1])), 1)

    def test_trees_in_separate_squares_are_not_moved(self):
        items = self.row_of_trees(10, 6.0)   # 6 m apart: always different squares
        assigned, size, ref = tiles.assign_tiles(items)
        for key, lat, lng in items:
            self.assertEqual(assigned[key], tiles.snap(lat, lng, size, ref))

    def test_a_tile_does_not_move_when_more_trees_are_added(self):
        first = self.row_of_trees(8, 6.0)
        a1, size, ref = tiles.assign_tiles(first)
        # Same farm, a few more trees, one of them on top of an old one.
        more = first + [(100, first[3][1], first[3][2]), (101, self.LAT + 0.0002, self.LNG + 0.0002)]
        a2, _, _ = tiles.assign_tiles(more)
        for key, _, _ in first:
            self.assertEqual(a1[key], a2[key])

    def test_same_input_gives_the_same_result(self):
        items = [(i, self.LAT, self.LNG) for i in range(25)]
        self.assertEqual(tiles.assign_tiles(items), tiles.assign_tiles(items))

    def test_no_trees_is_fine(self):
        assigned, size, ref = tiles.assign_tiles([])
        self.assertEqual(assigned, {})

    def test_a_pile_up_is_still_one_tree_per_tile(self):
        # 300 trees sharing one fix: the case the ring cache exists for.
        items = [(i, self.LAT, self.LNG) for i in range(300)]
        assigned, _, _ = tiles.assign_tiles(items)
        self.assertEqual(len(set(assigned.values())), len(assigned))
        self.assertEqual(len(assigned), 300)

    def test_a_tree_that_cannot_be_placed_is_left_out_not_doubled_up(self):
        # More trees than squares within reach: nobody shares a tile. The
        # reach is shrunk to 3 tiles (7 x 7 = 49 squares) to keep this fast.
        with mock.patch.object(tiles, "_MAX_SHIFT_TILES", 3):
            items = [(i, self.LAT, self.LNG) for i in range(49 + 3)]
            assigned, _, _ = tiles.assign_tiles(items)
        self.assertEqual(len(assigned), 49)
        self.assertEqual(len(set(assigned.values())), 49)


# --------------------------------------------------------------------------
# Shared fixtures
# --------------------------------------------------------------------------
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.client.raise_request_exception = False
        DiseaseClass.objects.get_or_create(
            name="Healthy", defaults=dict(is_healthy=True, marker_key="healthy", danger_rank=0))
        DiseaseClass.objects.get_or_create(
            name="Pink Disease", defaults=dict(marker_key="pink", danger_rank=2, color_hex="#d63384"))
        DiseaseClass.objects.get_or_create(
            name="Abnormal Leaf Fall", defaults=dict(marker_key="leaf", danger_rank=1, color_hex="#fd7e14"))
        self.alice = User.objects.create_user("alice", password=PW)
        self.bob = User.objects.create_user("bob", password=PW)
        self.carol = User.objects.create_user("carol", password=PW)
        self.boss = User.objects.create_user("boss", password=PW, is_staff=True)   # an administrator
        self.today = datetime.date.today()
        self.farm = Farm.objects.create(owner=self.alice, farm_id="F1", name="Alice Farm", owner_name="Alice")
        self._n = 0

    def login(self, username):
        self.client.logout()
        self.assertTrue(self.client.login(username=username, password=PW))

    def tree(self, farm=None, disease="Healthy", root="Healthy Roots", lat=6.9, lng=122.0):
        self._n += 1
        return RubberTree.objects.create(
            farm=farm or self.farm, tree_id=f"T{self._n:04d}-{(farm or self.farm).pk}", lat=lat, lng=lng,
            disease=disease, root_condition=root, confidence=80, date_scanned=self.today)


# --------------------------------------------------------------------------
# Trees with more than one disease
# --------------------------------------------------------------------------
class MultiDiseaseTests(Base):
    def test_healthy_trunk_and_roots_is_no_disease(self):
        self.assertEqual(disease_names_for("Healthy", "Healthy Roots"), [])

    def test_trunk_disease_only(self):
        self.assertEqual(disease_names_for("Pink Disease", "Healthy Roots"), ["Pink Disease"])

    def test_trunk_and_root_disease_are_two(self):
        self.assertEqual(
            disease_names_for("Pink Disease", "Abnormal Leaf Fall"), ["Pink Disease", "Abnormal Leaf Fall"])

    def test_the_same_disease_twice_is_listed_once(self):
        self.assertEqual(disease_names_for("Pink Disease", "Pink Disease"), ["Pink Disease"])

    def test_a_name_outside_the_catalog_is_ignored(self):
        # Older rows used a plain "Exposed Roots Detected" flag, not a catalog class.
        self.assertEqual(disease_names_for("Healthy", "Exposed Roots Detected"), [])
        self.assertEqual(disease_names_for("Pink Disease", "Exposed Roots Detected"), ["Pink Disease"])

    def test_a_second_healthy_class_is_not_a_disease(self):
        DiseaseClass.objects.create(name="Healthy Roots", is_healthy=True, marker_key="hroots", danger_rank=0)
        self.assertEqual(disease_names_for("Healthy", "Healthy Roots"), [])

    def test_model_properties(self):
        multi = self.tree(disease="Pink Disease", root="Abnormal Leaf Fall")
        single = self.tree(disease="Pink Disease")
        clean = self.tree()
        self.assertTrue(multi.is_multi_disease)
        self.assertFalse(single.is_multi_disease)
        self.assertFalse(clean.is_multi_disease)
        self.assertEqual(multi.disease_names, ["Pink Disease", "Abnormal Leaf Fall"])

    def test_marker_carries_what_the_map_needs(self):
        m = self.tree(disease="Pink Disease", root="Abnormal Leaf Fall").to_marker_dict()
        self.assertTrue(m["is_multi"])
        self.assertEqual(m["diseases"], ["Pink Disease", "Abnormal Leaf Fall"])
        self.assertEqual(len(m["disease_colors"]), 2)


# --------------------------------------------------------------------------
# Farms with several farmers
# --------------------------------------------------------------------------
class FarmMemberAccessTests(Base):
    def setUp(self):
        super().setUp()
        FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.t = self.tree(disease="Pink Disease")

    def test_a_member_sees_the_farm_in_their_list(self):
        self.assertIn(self.farm, farms_for_user(self.bob))
        self.assertNotIn(self.farm, farms_for_user(self.carol))

    def test_the_owner_is_not_listed_twice(self):
        FarmMember.objects.create(farm=self.farm, user=self.carol)
        self.assertEqual(farms_for_user(self.alice).filter(pk=self.farm.pk).count(), 1)

    def test_member_can_open_the_farm_page(self):
        self.login("bob")
        self.assertEqual(self.client.get("/farms/F1/").status_code, 200)

    def test_member_sees_the_trees_on_the_inventory_and_tree_page(self):
        self.login("bob")
        self.assertContains(self.client.get("/inventory/"), self.t.tree_id)
        self.assertEqual(self.client.get(f"/inventory/{self.t.tree_id}/").status_code, 200)

    def test_a_stranger_cannot_open_the_farm_or_its_trees(self):
        self.login("carol")
        self.assertEqual(self.client.get("/farms/F1/").status_code, 404)
        self.assertEqual(self.client.get(f"/inventory/{self.t.tree_id}/").status_code, 404)
        self.assertNotContains(self.client.get("/inventory/"), self.t.tree_id)

    def test_member_can_scan_into_the_farm(self):
        self.login("bob")
        r = self.client.post("/detection/save/", dict(
            farm_pk=self.farm.pk, tree_id="MEM1", disease="Pink Disease", confidence="55",
            lat="6.9", lng="122.0"), **AJAX)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(RubberTree.objects.filter(tree_id="F1-MEM1", farm=self.farm).exists())

    def test_a_stranger_cannot_scan_into_the_farm(self):
        self.login("carol")
        self.client.post("/detection/save/", dict(
            farm_pk=self.farm.pk, tree_id="NOPE", disease="Pink Disease", confidence="55",
            lat="6.9", lng="122.0"), **AJAX)
        self.assertFalse(RubberTree.objects.filter(tree_id__endswith="NOPE").exists())

    def test_member_cannot_change_the_size_or_the_farmer_list(self):
        self.login("bob")
        self.assertEqual(self.client.post("/farms/F1/update/", {"size_ha": "5"}).status_code, 403)
        self.assertEqual(self.client.post("/farms/F1/farmers/add/", {"username": "carol"}).status_code, 403)
        self.farm.refresh_from_db()
        self.assertIsNone(self.farm.size_ha)
        self.assertFalse(FarmMember.objects.filter(user=self.carol).exists())

    def test_member_page_hides_the_owner_only_forms(self):
        self.login("bob")
        html = self.client.get("/farms/F1/").content.decode()
        self.assertNotIn("farmers/add", html)
        self.assertNotIn("/update/", html)
        self.assertIn("Leave farm", html)

    def test_owner_page_shows_only_the_size_form(self):
        self.login("alice")
        html = self.client.get("/farms/F1/").content.decode()
        self.assertIn("/update/", html)
        self.assertNotIn("/farmers/add/", html)
        self.assertNotIn('name="gps"', html)

    def test_admin_page_shows_every_form(self):
        self.login("boss")
        html = self.client.get(f"/farms/F1/?pk={self.farm.pk}").content.decode()
        self.assertIn("/farmers/add/", html)
        self.assertIn("/update/", html)
        self.assertIn('name="gps"', html)

    def test_the_assigned_farmer_cannot_add_farmers(self):
        self.login("alice")
        self.assertEqual(self.client.post("/farms/F1/farmers/add/", {"username": "carol"}).status_code, 403)
        self.assertFalse(FarmMember.objects.filter(user=self.carol).exists())

    def test_a_stranger_cannot_use_the_owner_urls(self):
        self.login("carol")
        self.assertEqual(self.client.post("/farms/F1/update/", {"size_ha": "5"}).status_code, 404)
        self.assertEqual(self.client.post("/farms/F1/farmers/add/", {"username": "carol"}).status_code, 404)

    def test_pages_need_a_login(self):
        self.client.logout()
        for url in ("/farms/F1/update/", "/farms/F1/farmers/add/"):
            r = self.client.post(url, {})
            self.assertEqual(r.status_code, 302)
            self.assertIn("/login/", r["Location"])


class FarmMemberManagementTests(Base):
    def add(self, username):
        return self.client.post("/farms/F1/farmers/add/", {"username": username})

    def test_admin_adds_a_farmer(self):
        self.login("boss")
        r = self.add("bob")
        self.assertRedirects(r, f"/farms/F1/?pk={self.farm.pk}")
        self.assertTrue(FarmMember.objects.filter(farm=self.farm, user=self.bob).exists())

    def test_username_match_ignores_case_when_unambiguous(self):
        self.login("boss")
        self.add("BOB")
        self.assertTrue(FarmMember.objects.filter(farm=self.farm, user=self.bob).exists())

    def test_unknown_username_adds_nobody(self):
        self.login("boss")
        r = self.add("nobody-here")
        self.assertFalse(FarmMember.objects.exists())
        self.assertContains(self.client.get(r["Location"]), "No account has the username")

    def test_blank_username_adds_nobody(self):
        self.login("boss")
        self.add("   ")
        self.assertFalse(FarmMember.objects.exists())

    def test_adding_the_owner_is_refused(self):
        self.login("boss")
        self.add("alice")
        self.assertFalse(FarmMember.objects.exists())

    def test_adding_twice_does_not_duplicate(self):
        self.login("boss")
        self.add("bob")
        self.add("bob")
        self.assertEqual(FarmMember.objects.filter(farm=self.farm, user=self.bob).count(), 1)

    def test_inactive_account_cannot_be_added(self):
        self.bob.is_active = False
        self.bob.save()
        self.login("boss")
        self.add("bob")
        self.assertFalse(FarmMember.objects.exists())

    def test_same_farm_id_in_the_other_account_blocks_the_add(self):
        Farm.objects.create(owner=self.bob, farm_id="F1", name="Bob's own", owner_name="Bob")
        self.login("boss")
        self.add("bob")
        self.assertFalse(FarmMember.objects.exists())

    def test_get_does_not_change_anything(self):
        self.login("boss")
        self.assertEqual(self.client.get("/farms/F1/farmers/add/").status_code, 302)
        self.assertFalse(FarmMember.objects.exists())

    def test_admin_removes_a_farmer(self):
        m = FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("boss")
        self.client.post(f"/farms/F1/farmers/{m.pk}/remove/")
        self.assertFalse(FarmMember.objects.filter(pk=m.pk).exists())

    def test_removed_farmer_loses_access(self):
        m = FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("bob")
        self.assertEqual(self.client.get("/farms/F1/").status_code, 200)
        m.delete()
        self.assertEqual(self.client.get("/farms/F1/").status_code, 404)

    def test_a_farmer_can_leave(self):
        m = FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("bob")
        r = self.client.post(f"/farms/F1/farmers/{m.pk}/remove/")
        self.assertRedirects(r, "/farms/", fetch_redirect_response=False)
        self.assertFalse(FarmMember.objects.filter(pk=m.pk).exists())

    def test_one_farmer_cannot_remove_another(self):
        FarmMember.objects.create(farm=self.farm, user=self.bob)
        m2 = FarmMember.objects.create(farm=self.farm, user=self.carol)
        self.login("bob")
        self.assertEqual(self.client.post(f"/farms/F1/farmers/{m2.pk}/remove/").status_code, 403)
        self.assertTrue(FarmMember.objects.filter(pk=m2.pk).exists())

    def test_remove_ignores_a_member_row_of_another_farm(self):
        other_farm = Farm.objects.create(owner=self.alice, farm_id="F2", name="Second", owner_name="Alice")
        m = FarmMember.objects.create(farm=other_farm, user=self.bob)
        self.login("boss")
        self.assertEqual(self.client.post(f"/farms/F1/farmers/{m.pk}/remove/").status_code, 404)
        self.assertTrue(FarmMember.objects.filter(pk=m.pk).exists())

    def test_remove_needs_post(self):
        m = FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("boss")
        self.client.get(f"/farms/F1/farmers/{m.pk}/remove/")
        self.assertTrue(FarmMember.objects.filter(pk=m.pk).exists())

    def test_the_assigned_farmer_cannot_remove_a_farmer(self):
        m = FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("alice")
        self.assertEqual(self.client.post(f"/farms/F1/farmers/{m.pk}/remove/").status_code, 403)
        self.assertTrue(FarmMember.objects.filter(pk=m.pk).exists())

    def test_deleting_a_user_or_farm_clears_the_membership(self):
        FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.bob.delete()
        self.assertFalse(FarmMember.objects.exists())
        FarmMember.objects.create(farm=self.farm, user=self.carol)
        self.farm.delete()
        self.assertFalse(FarmMember.objects.exists())


# --------------------------------------------------------------------------
# Farm size
# --------------------------------------------------------------------------
class ParseSizeTests(SimpleTestCase):
    def test_plain_number(self):
        self.assertEqual(views._parse_size_ha("2.5"), (Decimal("2.50"), ""))

    def test_whitespace_and_thousands_separator(self):
        self.assertEqual(views._parse_size_ha("  1,250.5 ")[0], Decimal("1250.50"))

    def test_blank_means_not_set(self):
        self.assertEqual(views._parse_size_ha(""), (None, ""))
        self.assertEqual(views._parse_size_ha(None), (None, ""))
        self.assertEqual(views._parse_size_ha("   "), (None, ""))

    def test_rounds_to_two_decimals(self):
        self.assertEqual(views._parse_size_ha("1.239")[0], Decimal("1.24"))

    def test_rejects_text_zero_negative_and_non_finite(self):
        for bad in ("abc", "2 ha", "0", "0.001", "-3", "nan", "inf", "-inf", "1e999999"):
            value, error = views._parse_size_ha(bad)
            self.assertIsNone(value, bad)
            self.assertTrue(error, bad)

    def test_rejects_an_absurd_size(self):
        value, error = views._parse_size_ha("100001")
        self.assertIsNone(value)
        self.assertIn("100,000", error)

    def test_accepts_the_largest_allowed(self):
        self.assertEqual(views._parse_size_ha("100000")[0], Decimal("100000.00"))


class FarmSizeViewTests(Base):
    def post(self, value):
        return self.client.post("/farms/F1/update/", {"size_ha": value})

    def test_owner_sets_the_size(self):
        self.login("alice")
        self.post("2.5")
        self.farm.refresh_from_db()
        self.assertEqual(self.farm.size_ha, Decimal("2.50"))

    def test_owner_clears_the_size(self):
        self.farm.size_ha = Decimal("4")
        self.farm.save()
        self.login("alice")
        self.post("")
        self.farm.refresh_from_db()
        self.assertIsNone(self.farm.size_ha)

    def test_a_bad_size_changes_nothing_and_says_why(self):
        self.farm.size_ha = Decimal("4")
        self.farm.save()
        self.login("alice")
        r = self.post("lots")
        self.farm.refresh_from_db()
        self.assertEqual(self.farm.size_ha, Decimal("4.00"))
        self.assertContains(self.client.get(r["Location"]), "must be a number of hectares")

    def test_size_shows_on_the_farm_page(self):
        self.farm.size_ha = Decimal("2.5")
        self.farm.save()
        self.login("alice")
        self.assertContains(self.client.get("/farms/F1/"), "about 2.50 ha (estimate)")

    def test_size_can_be_given_when_registering_a_farm(self):
        self.login("boss")
        self.client.post("/farms/create/", {
            "farm_id": "NEW1", "name": "New Farm", "owner_name": "Alice", "size_ha": "3.2",
            "gps": "6.9, 122.0", "farmer": "alice"})
        farm = Farm.objects.filter(farm_id="NEW1").first()
        self.assertIsNotNone(farm)
        self.assertEqual(farm.size_ha, Decimal("3.20"))

    def test_a_bad_size_when_registering_does_not_create_the_farm(self):
        self.login("boss")
        self.client.post("/farms/create/", {
            "farm_id": "NEW2", "name": "New Farm", "owner_name": "Alice", "size_ha": "-1",
            "gps": "6.9, 122.0", "farmer": "alice"})
        self.assertFalse(Farm.objects.filter(farm_id="NEW2").exists())


class FarmSizeDistanceLimitTests(Base):
    def limit(self, size):
        self.farm.size_ha = None if size is None else Decimal(str(size))
        return views._farm_distance_limit_km(self.farm)

    def test_no_size_uses_the_general_limit(self):
        self.assertEqual(self.limit(None), 5)

    def test_small_farm_gets_the_minimum(self):
        self.assertEqual(self.limit(1), 0.5)

    def test_mid_size_farm_follows_its_size(self):
        # 400 ha circle: radius = sqrt(4 km2 / pi) = 1.128 km, x3 = 3.38 km
        self.assertAlmostEqual(self.limit(400), 3 * math.sqrt(4 / math.pi), places=6)

    def test_huge_farm_is_capped_at_the_general_limit(self):
        self.assertEqual(self.limit(100000), 5)

    @override_settings(FARM_SIZE_DISTANCE_FACTOR=1, FARM_MIN_DISTANCE_KM=0.1)
    def test_settings_drive_it(self):
        self.assertAlmostEqual(self.limit(100), math.sqrt(1 / math.pi), places=6)

    def test_limit_never_exceeds_the_general_setting(self):
        with override_settings(FARM_MAX_DISTANCE_KM=0.2):
            self.assertEqual(self.limit(400), 0.2)

    def test_small_farm_refuses_a_photo_a_big_one_would_accept(self):
        # 2 km north: fine without a size (limit 5 km), too far for a 1 ha farm (0.5 km).
        today = self.today
        RubberTree.objects.bulk_create([
            RubberTree(farm=self.farm, tree_id=f"F1-FILL-{i}", lat=6.9 + i * 0.00005, lng=122.0, date_scanned=today)
            for i in range(10)
        ])
        self.login("alice")
        data = dict(farm_pk=self.farm.pk, disease="Pink Disease", confidence="55", lat="6.918", lng="122.0")

        r = self.client.post("/detection/save/", dict(data, tree_id="NOSIZE"), **AJAX)
        self.assertEqual(r.status_code, 200, r.content)

        self.farm.size_ha = Decimal("1")
        self.farm.save()
        r = self.client.post("/detection/save/", dict(data, tree_id="WITHSIZE"), **AJAX)
        self.assertEqual(r.status_code, 400)
        self.assertIn("from the rest of this farm", r.json()["error"])
        self.assertFalse(RubberTree.objects.filter(tree_id="F1-WITHSIZE").exists())


# --------------------------------------------------------------------------
# Dashboard: which farm has the most diseases
# --------------------------------------------------------------------------
class FarmRankingTests(Base):
    def setUp(self):
        super().setUp()
        self.big = Farm.objects.create(owner=self.alice, farm_id="BIG", name="Big Sick Farm", owner_name="Alice")
        self.small = Farm.objects.create(owner=self.alice, farm_id="SML", name="Small Farm", owner_name="Alice")
        for _ in range(3):
            self.tree(self.big, "Pink Disease")
        self.tree(self.big, "Abnormal Leaf Fall")
        for _ in range(6):
            self.tree(self.big)
        self.tree(self.small, "Pink Disease")
        for _ in range(2):
            self.tree(self.small)

    def ranking(self, user=None):
        class R:
            pass
        r = R()
        r.user = user or self.alice
        return views._get_most_affected_farms(r)

    def test_most_diseased_farm_is_first(self):
        ranked = self.ranking()
        self.assertEqual([r["farm_id"] for r in ranked][:2], ["BIG", "SML"])

    def test_numbers_for_a_farm(self):
        top = self.ranking()[0]
        self.assertEqual(top["diseased"], 4)
        self.assertEqual(top["total"], 10)
        self.assertEqual(top["diseased_pct"], 40.0)
        self.assertEqual(top["disease_types"], 2)
        self.assertEqual(top["top_disease"], "Pink Disease")
        self.assertEqual(top["top_disease_count"], 3)
        self.assertEqual(top["top_disease_color"], DiseaseClass.objects.get(name="Pink Disease").color_hex)

    def test_bar_is_relative_to_the_worst_farm(self):
        ranked = self.ranking()
        self.assertEqual(ranked[0]["bar_pct"], 100)
        self.assertEqual(ranked[1]["bar_pct"], 25)

    def test_healthy_trees_are_not_counted_as_diseased(self):
        by_id = {r["farm_id"]: r for r in self.ranking()}
        self.assertEqual(by_id["SML"]["diseased"], 1)
        self.assertEqual(by_id["SML"]["total"], 3)

    def test_a_tie_goes_to_the_farm_with_the_larger_share(self):
        tie = Farm.objects.create(owner=self.alice, farm_id="TIE", name="Tie Farm", owner_name="Alice")
        for _ in range(4):
            self.tree(tie, "Pink Disease")      # 4 of 4 diseased, same count as BIG's 4 of 10
        self.assertEqual(self.ranking()[0]["farm_id"], "TIE")

    def test_farm_with_no_trees_and_no_disease_does_not_divide_by_zero(self):
        Farm.objects.create(owner=self.alice, farm_id="EMPTY", name="Empty", owner_name="Alice")
        by_id = {r["farm_id"]: r for r in self.ranking()}
        self.assertEqual(by_id["EMPTY"]["total"], 0)
        self.assertEqual(by_id["EMPTY"]["diseased_pct"], 0)
        self.assertEqual(by_id["EMPTY"]["top_disease"], "")

    def test_nothing_diseased_gives_zero_bars(self):
        RubberTree.objects.filter(disease="Pink Disease").update(disease="Healthy")
        RubberTree.objects.filter(disease="Abnormal Leaf Fall").update(disease="Healthy")
        self.assertTrue(all(r["bar_pct"] == 0 for r in self.ranking()))

    def test_a_member_ranks_the_farms_they_were_added_to(self):
        FarmMember.objects.create(farm=self.big, user=self.bob)
        self.assertEqual([r["farm_id"] for r in self.ranking(self.bob)], ["BIG"])

    def test_a_stranger_sees_none_of_it(self):
        self.assertEqual(self.ranking(self.carol), [])

    def test_limit_is_respected(self):
        for i in range(10):
            Farm.objects.create(owner=self.alice, farm_id=f"X{i}", name=f"X{i}", owner_name="Alice")
        r = type("R", (), {"user": self.alice})()
        self.assertEqual(len(views._get_most_affected_farms(r, limit=3)), 3)

    def test_dashboard_names_the_worst_farm(self):
        self.login("alice")
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Big Sick Farm")
        self.assertContains(r, "Farm with the Most Diseases")

    def test_dashboard_card_is_hidden_when_nothing_is_diseased(self):
        RubberTree.objects.update(disease="Healthy")
        self.login("alice")
        self.assertNotContains(self.client.get("/"), "Farm with the Most Diseases")

    def test_the_reports_page_still_renders_with_the_new_ranking(self):
        self.login("alice")
        r = self.client.get("/reports/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Big Sick Farm")


# --------------------------------------------------------------------------
# Map page
# --------------------------------------------------------------------------
class FarmMapPageTests(Base):
    def fill(self, n=12):
        """n trees in a line ~6 m apart, plus two sharing one fix, plus a multi-disease tree."""
        step = metres_to_deg_lat(6)
        for i in range(n):
            self.tree(disease="Pink Disease" if i % 3 == 0 else "Healthy", lat=6.9 + i * step, lng=122.0)
        self.tree(lat=6.9, lng=122.0)    # same fix as the first tree
        self.multi = self.tree(disease="Pink Disease", root="Abnormal Leaf Fall", lat=6.9 + 3 * step, lng=122.0001)

    def page(self, url="/map/?farm=F1"):
        self.login("alice")
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        return r

    def test_locked_farm_shows_progress_and_no_grid(self):
        r = self.page()
        self.assertNotIn("tile_grid_json", r.context or {})

    def test_ready_farm_gets_a_tile_grid_for_the_browser(self):
        import json
        self.fill()
        r = self.page()
        grid = json.loads(r.context["tile_grid_json"])
        self.assertGreaterEqual(grid["size_m"], 2.6)
        self.assertLessEqual(grid["size_m"], 3.0)
        self.assertIn("ref_lat", grid)

    def test_every_marker_has_its_own_tile(self):
        import json
        self.fill()
        r = self.page()
        markers = json.loads(r.context["markers_json"])
        placed = [(m["tr"], m["tc"]) for m in markers if "tr" in m]
        self.assertEqual(len(placed), len(markers))
        self.assertEqual(len(set(placed)), len(placed))

    def test_counts_include_root_only_diseases_and_multi(self):
        self.fill()
        r = self.page()
        # 4 trunk-diseased in the line (i = 0,3,6,9) + the multi-disease tree = 5 diseased trees.
        self.assertEqual(r.context["diseased"], 5)
        self.assertEqual(r.context["multi_count"], 1)
        self.assertEqual(r.context["total"], 14)

    def test_page_has_the_new_heatmap_panel_and_no_old_one(self):
        self.fill()
        html = self.page().content.decode()
        for needle in ("heat-legend", "heat-risk", "heat-scale", "heat-stat-multi"):
            self.assertIn(needle, html)
        for gone in ("heat-ramp", "heat-chips", "heat-spread"):
            self.assertNotIn(gone, html)

    def test_heat_distance_placeholder_reaches_the_page(self):
        self.fill()
        with override_settings(FARM_HEAT_DISTANCE_M=9):
            r = self.page()
        self.assertEqual(r.context["heat_distance_m"], 9)
        # ...as the scale-bar caption and as the number the map script spreads heat by.
        self.assertContains(r, "within 9 m")
        self.assertContains(r, "heatDistanceM: 9")

    def test_member_sees_the_same_map(self):
        self.fill()
        FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("bob")
        self.assertEqual(self.client.get("/map/?farm=F1").status_code, 200)

    def test_stranger_is_not_shown_the_farm_map(self):
        self.fill()
        self.login("carol")
        r = self.client.get("/map/?farm=F1")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context.get("no_farms"))
        self.assertNotContains(r, self.multi.tree_id)

    def test_farm_with_one_row_of_identical_fixes_still_renders(self):
        for _ in range(30):
            self.tree(lat=6.9, lng=122.0)
        self.page()
