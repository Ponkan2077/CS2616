"""Tests for administrator / farmer roles and farms registered with GPS.

Run with:  python manage.py test farmmap.test_roles_and_registered_gps

How it works: a farmer tells an administrator where their farm is (GPS
coordinates). The administrator registers the farm, picks the farmer, and the
farmer then uploads photos, which are accepted only near the registered point.
"""
import datetime
from decimal import Decimal

from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from farmmap import roles, views
from farmmap.models import DiseaseClass, Farm, FarmMember, RubberTree, farms_for_user

PW = "pw-Strong-123"
AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
FARM_LAT, FARM_LNG = 6.9214, 122.0790


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.client.raise_request_exception = False
        DiseaseClass.objects.get_or_create(
            name="Healthy", defaults=dict(is_healthy=True, marker_key="healthy", danger_rank=0))
        DiseaseClass.objects.get_or_create(
            name="Pink Disease", defaults=dict(marker_key="pink", danger_rank=2, color_hex="#d63384"))
        self.boss = User.objects.create_user("boss", password=PW, is_staff=True)
        self.root = User.objects.create_superuser("root", password=PW)
        self.alice = User.objects.create_user("alice", password=PW)
        self.bob = User.objects.create_user("bob", password=PW)

    def login(self, username):
        self.client.logout()
        self.assertTrue(self.client.login(username=username, password=PW))

    def registered_farm(self, owner=None, farm_id="R1", size=None, **kw):
        return Farm.objects.create(
            owner=owner or self.alice, farm_id=farm_id, name=f"Farm {farm_id}", owner_name="x",
            center_lat=FARM_LAT, center_lng=FARM_LNG, gps_registered=True, size_ha=size, **kw)

    def scan(self, farm, lat, lng, tree_id="T1"):
        return self.client.post("/detection/save/", dict(
            farm_pk=farm.pk, tree_id=tree_id, disease="Pink Disease", confidence="55",
            lat=str(lat), lng=str(lng)), **AJAX)


# --------------------------------------------------------------------------
# Roles
# --------------------------------------------------------------------------
class RoleTests(Base):
    def test_staff_and_superusers_are_administrators(self):
        self.assertTrue(roles.is_admin(self.boss))
        self.assertTrue(roles.is_admin(self.root))
        self.assertEqual(roles.role_label(self.boss), "Administrator")

    def test_everyone_else_is_a_farmer(self):
        self.assertFalse(roles.is_admin(self.alice))
        self.assertEqual(roles.role_label(self.alice), "Farmer")
        self.assertEqual(roles.role_of(AnonymousUser()), roles.FARMER)

    def test_an_inactive_staff_account_is_not_an_administrator(self):
        self.boss.is_active = False
        self.assertFalse(roles.is_admin(self.boss))

    def test_new_sign_ups_are_farmers(self):
        r = self.client.post("/register/", dict(
            username="newbie", password1="Correct-horse-42", password2="Correct-horse-42"))
        self.assertEqual(r.status_code, 302)
        new = User.objects.get(username="newbie")
        self.assertFalse(new.is_staff or new.is_superuser)
        self.assertFalse(roles.is_admin(new))

    def test_navigation_shows_administration_links_to_administrators_only(self):
        self.login("boss")
        self.assertContains(self.client.get("/farms/"), "Users &amp; Roles")
        self.login("alice")
        html = self.client.get("/farms/").content.decode()
        self.assertNotIn("Users &amp; Roles", html)
        self.assertNotIn("Register Farm", html)

    def test_account_menu_names_the_role(self):
        self.login("boss")
        self.assertContains(self.client.get("/farms/"), "Administrator")
        self.login("alice")
        self.assertContains(self.client.get("/farms/"), "Farmer")


class AdministratorsOpenEveryFarmTests(Base):
    def setUp(self):
        super().setUp()
        self.f_alice = self.registered_farm(self.alice, "A1")
        self.f_bob = self.registered_farm(self.bob, "B1")

    def test_a_farmer_sees_only_their_own_farms(self):
        self.assertEqual(set(farms_for_user(self.alice)), {self.f_alice})

    def test_an_administrator_sees_all_farms(self):
        self.assertEqual(set(farms_for_user(self.boss)), {self.f_alice, self.f_bob})

    def test_a_farmer_cannot_open_another_farmers_farm(self):
        self.login("alice")
        self.assertEqual(self.client.get("/farms/B1/").status_code, 404)

    def test_an_administrator_can_open_any_farm_page(self):
        self.login("boss")
        self.assertEqual(self.client.get(f"/farms/B1/?pk={self.f_bob.pk}").status_code, 200)

    def test_farm_ids_shared_by_two_older_farms_are_told_apart_by_pk(self):
        twin = Farm.objects.create(owner=self.bob, farm_id="A1", name="Bob's twin", owner_name="b")
        self.login("boss")
        self.assertContains(self.client.get(f"/farms/A1/?pk={twin.pk}"), "Bob&#x27;s twin")
        self.assertContains(self.client.get(f"/farms/A1/?pk={self.f_alice.pk}"), "Farm A1")
        self.assertEqual(self.client.get("/farms/A1/").status_code, 200)   # no hint: the first one

    def test_the_farm_list_links_carry_the_pk_for_administrators_only(self):
        self.login("boss")
        self.assertContains(self.client.get("/farms/"), f"/farms/A1/?pk={self.f_alice.pk}")
        self.login("alice")
        html = self.client.get("/farms/").content.decode()
        self.assertIn("/farms/A1/", html)
        self.assertNotIn("?pk=", html)

    def test_the_dashboard_ranking_covers_every_farm_for_an_administrator(self):
        today = datetime.date.today()
        RubberTree.objects.create(farm=self.f_bob, tree_id="B1-X", lat=FARM_LAT, lng=FARM_LNG,
                                  disease="Pink Disease", confidence=80, date_scanned=today)
        self.login("boss")
        self.assertContains(self.client.get("/"), "Farm B1")
        self.login("alice")
        self.assertNotContains(self.client.get("/"), "Farm B1")

    def test_an_administrator_can_scan_into_a_farm_they_do_not_own(self):
        self.login("boss")
        self.assertEqual(self.scan(self.f_alice, FARM_LAT, FARM_LNG, "ADM1").status_code, 200)


# --------------------------------------------------------------------------
# Reading the coordinates the farmer gave
# --------------------------------------------------------------------------
class ParseGpsTests(SimpleTestCase):
    def ok(self, text, lat, lng):
        got = views._parse_gps(text)
        self.assertEqual(got, (lat, lng, ""), text)

    def bad(self, text, *needles):
        lat, lng, error = views._parse_gps(text)
        self.assertEqual((lat, lng), (None, None), text)
        self.assertTrue(error, text)
        for needle in needles:
            self.assertIn(needle, error, text)

    def test_plain_pairs(self):
        self.ok("6.9214, 122.0790", 6.9214, 122.079)
        self.ok("6.9214,122.0790", 6.9214, 122.079)
        self.ok("  6.9214   122.0790 ", 6.9214, 122.079)
        self.ok("6.9214; 122.0790", 6.9214, 122.079)
        self.ok("-6.5, -122", -6.5, -122.0)

    def test_google_maps_precision_is_rounded_to_six_places(self):
        self.ok("6.92140012345, 122.07900099999", 6.9214, 122.079001)

    def test_hemisphere_letters_and_degree_signs(self):
        self.ok("6.9214° N, 122.0790° E", 6.9214, 122.079)
        self.ok("6.5 S, 122 W", -6.5, -122.0)
        self.ok("6.9214N 122.0790E", 6.9214, 122.079)

    def test_blank_is_refused_with_an_example(self):
        self.bad("", "decimal degrees")
        self.bad("   ", "decimal degrees")

    def test_garbage_and_wrong_counts_are_refused(self):
        for text in ("abc", "6.9214", "6.9, 122.0, 5", "nan, inf", "6.9 122.0 extra", "6°55'17\"N 122°4'E"):
            self.bad(text, "decimal degrees")

    def test_swapped_latitude_and_longitude_is_spotted(self):
        self.bad("122.0790, 6.9214", "Latitude", "swap")

    def test_out_of_range_values(self):
        self.bad("95, 122", "Latitude")
        self.bad("6.9, 190", "Longitude")

    def test_null_island_is_refused(self):
        self.bad("0, 0", "isn't a real farm location")


# --------------------------------------------------------------------------
# Registering a farm
# --------------------------------------------------------------------------
class RegisterFarmTests(Base):
    def post(self, **kw):
        data = dict(name="Dela Cruz Estate", gps="6.9214, 122.0790", farmer="alice", size_ha="2.5")
        data.update(kw)
        return self.client.post("/farms/create/", data)

    def test_administrator_registers_a_farm_for_a_farmer(self):
        self.login("boss")
        r = self.post()
        farm = Farm.objects.get(name="Dela Cruz Estate")
        self.assertRedirects(r, f"/farms/FARM-001/?pk={farm.pk}")
        self.assertEqual(farm.owner, self.alice)
        self.assertTrue(farm.gps_registered)
        self.assertEqual((farm.center_lat, farm.center_lng), (FARM_LAT, FARM_LNG))
        self.assertEqual(farm.size_ha, Decimal("2.50"))
        self.assertEqual(farm.owner_name, "alice")

    def test_the_farmer_can_use_it_straight_away(self):
        self.login("boss")
        self.post()
        farm = Farm.objects.get()
        self.login("alice")
        self.assertContains(self.client.get("/farms/"), "Dela Cruz Estate")
        self.assertEqual(self.scan(farm, FARM_LAT + 0.0003, FARM_LNG).status_code, 200)

    def test_the_farmers_full_name_is_used_when_the_account_has_one(self):
        self.alice.first_name, self.alice.last_name = "Juan", "Dela Cruz"
        self.alice.save()
        self.login("boss")
        self.post()
        self.assertEqual(Farm.objects.get().owner_name, "Juan Dela Cruz")

    def test_the_registered_point_is_where_an_empty_farm_sits(self):
        self.login("boss")
        self.post()
        self.assertEqual(Farm.objects.get().get_center(), (FARM_LAT, FARM_LNG))

    def test_several_mistakes_are_all_reported_at_once(self):
        self.login("boss")
        r = self.post(name="", gps="nope", farmer="nobody", size_ha="lots")
        self.assertEqual(r.status_code, 200)
        for text in ("farm name", "decimal degrees", "No account has the username", "number of hectares"):
            self.assertContains(r, text)
        self.assertFalse(Farm.objects.exists())

    def test_a_farmer_cannot_register_farms(self):
        self.login("alice")
        self.assertEqual(self.client.get("/farms/create/").status_code, 403)
        self.assertEqual(self.post(name="Mine").status_code, 403)
        self.assertFalse(Farm.objects.exists())

    def test_anonymous_visitors_go_to_the_login_page(self):
        r = self.client.get("/farms/create/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])

    def test_an_inactive_account_cannot_be_given_a_farm(self):
        self.alice.is_active = False
        self.alice.save()
        self.login("boss")
        self.assertContains(self.post(), "No account has the username")


# --------------------------------------------------------------------------
# Editing a registered farm
# --------------------------------------------------------------------------
class EditFarmTests(Base):
    def setUp(self):
        super().setUp()
        self.farm = self.registered_farm(size=Decimal("3"))

    def update(self, **kw):
        return self.client.post(f"/farms/R1/update/?pk={self.farm.pk}", kw)

    def test_administrator_changes_name_location_and_size(self):
        self.login("boss")
        self.update(name="Renamed", gps="7.1, 122.2", size_ha="4")
        self.farm.refresh_from_db()
        self.assertEqual((self.farm.name, self.farm.center_lat, self.farm.center_lng), ("Renamed", 7.1, 122.2))
        self.assertEqual(self.farm.size_ha, Decimal("4.00"))

    def test_a_form_without_a_size_field_leaves_the_size_alone(self):
        self.login("boss")
        self.update(name="Only the name")
        self.farm.refresh_from_db()
        self.assertEqual(self.farm.size_ha, Decimal("3.00"))

    def test_an_empty_gps_box_keeps_the_registered_location(self):
        self.login("boss")
        self.update(name="Same place", gps="", size_ha="3")
        self.farm.refresh_from_db()
        self.assertEqual((self.farm.center_lat, self.farm.center_lng), (FARM_LAT, FARM_LNG))

    def test_a_bad_value_changes_nothing(self):
        self.login("boss")
        self.update(name="Changed", gps="not coordinates", size_ha="9")
        self.farm.refresh_from_db()
        self.assertEqual((self.farm.name, self.farm.size_ha), ("Farm R1", Decimal("3.00")))
        self.assertContains(self.client.get(f"/farms/R1/?pk={self.farm.pk}"), "Couldn&#x27;t read those coordinates")

    def test_giving_an_older_farm_a_location_registers_it(self):
        old = Farm.objects.create(owner=self.alice, farm_id="OLD", name="Old", owner_name="a")
        self.assertFalse(old.gps_registered)
        self.login("boss")
        self.client.post(f"/farms/OLD/update/?pk={old.pk}", dict(gps="6.95, 122.05"))
        old.refresh_from_db()
        self.assertTrue(old.gps_registered)
        self.assertEqual((old.center_lat, old.center_lng), (6.95, 122.05))

    def test_the_assigned_farmer_can_change_only_the_size(self):
        self.login("alice")
        self.update(name="Hijacked", gps="1.0, 1.0", size_ha="5")
        self.farm.refresh_from_db()
        self.assertEqual(self.farm.size_ha, Decimal("5.00"))
        self.assertEqual((self.farm.name, self.farm.center_lat, self.farm.center_lng),
                         ("Farm R1", FARM_LAT, FARM_LNG))

    def test_another_farmer_on_the_farm_cannot_change_anything(self):
        FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("bob")
        self.assertEqual(self.update(size_ha="5").status_code, 403)
        self.farm.refresh_from_db()
        self.assertEqual(self.farm.size_ha, Decimal("3.00"))


# --------------------------------------------------------------------------
# Photos are checked against the registered location
# --------------------------------------------------------------------------
class RegisteredLocationCheckTests(Base):
    def setUp(self):
        super().setUp()
        self.farm = self.registered_farm()
        self.login("alice")

    # ~111.2 km per degree of latitude: 0.0036 deg ~ 0.40 km, 0.0063 ~ 0.70 km,
    # 0.0081 ~ 0.90 km, 0.0108 ~ 1.20 km, 0.03 ~ 3.3 km.
    def test_a_photo_taken_on_the_farm_is_accepted_as_the_very_first_one(self):
        r = self.scan(self.farm, FARM_LAT + 0.0005, FARM_LNG + 0.0005)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.farm.trees.count(), 1)

    def test_a_photo_taken_elsewhere_is_refused_as_the_very_first_one(self):
        r = self.scan(self.farm, FARM_LAT + 0.03, FARM_LNG)
        self.assertEqual(r.status_code, 400)
        self.assertIn("registered location", r.json()["error"])
        self.assertIn("km", r.json()["error"])
        self.assertEqual(self.farm.trees.count(), 0)

    def test_without_a_size_the_default_distance_applies(self):
        self.assertEqual(self.scan(self.farm, FARM_LAT + 0.0081, FARM_LNG, "IN").status_code, 200)      # ~0.9 km
        self.assertEqual(self.scan(self.farm, FARM_LAT + 0.0108, FARM_LNG, "OUT").status_code, 400)     # ~1.2 km

    @override_settings(FARM_REGISTERED_MATCH_KM=0.3)
    def test_the_default_distance_is_a_setting(self):
        self.assertEqual(self.scan(self.farm, FARM_LAT + 0.0036, FARM_LNG).status_code, 400)            # ~0.4 km

    def test_a_small_farm_never_gets_less_than_the_minimum_distance(self):
        self.farm.size_ha = Decimal("1")
        self.farm.save()
        self.assertEqual(self.scan(self.farm, FARM_LAT + 0.0036, FARM_LNG, "IN").status_code, 200)      # ~0.4 km
        self.assertEqual(self.scan(self.farm, FARM_LAT + 0.0063, FARM_LNG, "OUT").status_code, 400)     # ~0.7 km

    def test_a_big_farm_allows_a_wider_spread(self):
        self.farm.size_ha = Decimal("100")      # radius ~0.56 km x 3 = ~1.7 km
        self.farm.save()
        self.assertEqual(self.scan(self.farm, FARM_LAT + 0.0108, FARM_LNG).status_code, 200)            # ~1.2 km

    def test_the_trees_already_there_do_not_move_the_registered_point(self):
        # An older farm is judged from the mean of its trees; a registered one never is.
        today = datetime.date.today()
        RubberTree.objects.bulk_create([
            RubberTree(farm=self.farm, tree_id=f"R1-F{i}", lat=FARM_LAT + 0.03, lng=FARM_LNG, date_scanned=today)
            for i in range(12)
        ])
        self.assertEqual(self.scan(self.farm, FARM_LAT + 0.03, FARM_LNG, "FAR").status_code, 400)
        self.assertEqual(self.scan(self.farm, FARM_LAT, FARM_LNG, "NEAR").status_code, 200)

    def test_older_farms_without_a_registered_location_are_judged_as_before(self):
        old = Farm.objects.create(owner=self.alice, farm_id="OLD", name="Old", owner_name="a")
        self.assertEqual(self.scan(old, FARM_LAT + 0.5, FARM_LNG, "O1").status_code, 200)   # fewer than 10 trees: not judged

    def test_bulk_upload_goes_through_the_same_check(self):
        # Bulk upload saves each photo through /detection/save/, so a photo
        # whose GPS is off the farm is refused with the reason, one by one.
        far = self.scan(self.farm, FARM_LAT + 0.2, FARM_LNG + 0.2, "BULK1")
        near = self.scan(self.farm, FARM_LAT, FARM_LNG, "BULK2")
        self.assertEqual((far.status_code, near.status_code), (400, 200))
        self.assertEqual(self.farm.trees.count(), 1)


# --------------------------------------------------------------------------
# Who can add or remove the farmers on a farm
# --------------------------------------------------------------------------
class FarmerAssignmentTests(Base):
    def setUp(self):
        super().setUp()
        self.farm = self.registered_farm()

    def test_administrator_adds_a_second_farmer(self):
        self.login("boss")
        r = self.client.post(f"/farms/R1/farmers/add/?pk={self.farm.pk}", {"username": "bob"})
        self.assertRedirects(r, f"/farms/R1/?pk={self.farm.pk}")
        self.assertTrue(FarmMember.objects.filter(farm=self.farm, user=self.bob).exists())
        self.login("bob")
        self.assertEqual(self.scan(self.farm, FARM_LAT, FARM_LNG).status_code, 200)

    def test_the_main_farmer_cannot_add_or_remove_farmers(self):
        m = FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("alice")
        self.assertEqual(self.client.post("/farms/R1/farmers/add/", {"username": "root"}).status_code, 403)
        self.assertEqual(self.client.post(f"/farms/R1/farmers/{m.pk}/remove/").status_code, 403)
        self.assertTrue(FarmMember.objects.filter(pk=m.pk).exists())

    def test_a_farmer_can_still_leave_a_farm(self):
        m = FarmMember.objects.create(farm=self.farm, user=self.bob)
        self.login("bob")
        self.client.post(f"/farms/R1/farmers/{m.pk}/remove/")
        self.assertFalse(FarmMember.objects.filter(pk=m.pk).exists())


# --------------------------------------------------------------------------
# Users & Roles
# --------------------------------------------------------------------------
class UsersAndRolesTests(Base):
    def test_farmers_cannot_open_it(self):
        self.login("alice")
        self.assertEqual(self.client.get("/manage/users/").status_code, 403)
        self.assertEqual(self.client.post(f"/manage/users/{self.bob.pk}/role/", {"role": "admin"}).status_code, 403)
        self.bob.refresh_from_db()
        self.assertFalse(self.bob.is_staff)

    def test_anonymous_visitors_go_to_the_login_page(self):
        r = self.client.get("/manage/users/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])

    def test_an_administrator_sees_every_account_with_its_role(self):
        self.registered_farm(self.alice)
        self.login("boss")
        html = self.client.get("/manage/users/").content.decode()
        for name in ("alice", "bob", "boss", "root"):
            self.assertIn(name, html)
        self.assertIn("Farmer", html)
        self.assertIn("Administrator", html)

    def test_search_narrows_the_list(self):
        self.login("boss")
        html = self.client.get("/manage/users/", {"q": "ali"}).content.decode()
        self.assertIn("alice", html)
        self.assertNotIn(">bob<", html)

    def test_a_plain_administrator_can_look_but_not_change_roles(self):
        self.login("boss")
        self.assertNotContains(self.client.get("/manage/users/"), "Make administrator")
        self.assertEqual(self.client.post(f"/manage/users/{self.bob.pk}/role/", {"role": "admin"}).status_code, 403)
        self.bob.refresh_from_db()
        self.assertFalse(self.bob.is_staff)

    def test_a_superuser_promotes_and_demotes(self):
        self.login("root")
        self.assertContains(self.client.get("/manage/users/"), "Make administrator")
        self.client.post(f"/manage/users/{self.bob.pk}/role/", {"role": "admin"})
        self.bob.refresh_from_db()
        self.assertTrue(roles.is_admin(self.bob))
        self.client.post(f"/manage/users/{self.bob.pk}/role/", {"role": "farmer"})
        self.bob.refresh_from_db()
        self.assertFalse(roles.is_admin(self.bob))

    def test_a_promoted_account_can_register_farms(self):
        self.login("root")
        self.client.post(f"/manage/users/{self.bob.pk}/role/", {"role": "admin"})
        self.login("bob")
        self.assertEqual(self.client.get("/farms/create/").status_code, 200)

    def test_nobody_can_change_their_own_role(self):
        self.login("root")
        r = self.client.post(f"/manage/users/{self.root.pk}/role/", {"role": "farmer"}, follow=True)
        self.assertContains(r, "can&#x27;t change your own role")
        self.root.refresh_from_db()
        self.assertTrue(roles.is_admin(self.root))

    def test_a_superuser_stays_an_administrator(self):
        other = User.objects.create_superuser("root2", password=PW)
        self.login("root")
        self.client.post(f"/manage/users/{other.pk}/role/", {"role": "farmer"})
        other.refresh_from_db()
        self.assertTrue(roles.is_admin(other))

    def test_an_unknown_role_changes_nothing(self):
        self.login("root")
        self.client.post(f"/manage/users/{self.bob.pk}/role/", {"role": "owner"})
        self.bob.refresh_from_db()
        self.assertFalse(self.bob.is_staff)

    def test_changing_a_role_needs_post(self):
        self.login("root")
        self.client.get(f"/manage/users/{self.bob.pk}/role/", {"role": "admin"})
        self.bob.refresh_from_db()
        self.assertFalse(self.bob.is_staff)
