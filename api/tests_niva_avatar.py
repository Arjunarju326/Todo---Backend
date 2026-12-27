from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import NivaCompanionSettings
from api.niva.avatar_prefs import merge_avatar_prefs, normalize_avatar_prefs

User = get_user_model()


class AvatarPrefNormalizeTests(TestCase):
    def test_unknown_outfit_and_festival_are_dropped(self):
        prefs = normalize_avatar_prefs(
            {
                "manualOutfit": "santa-unapproved",
                "festivalOptIn": ["christmas", "made-up", "christmas"],
                "seasonRegion": "mars",
            }
        )
        self.assertEqual(prefs["manualOutfit"], "default")
        self.assertEqual(prefs["festivalOptIn"], ["christmas"])
        self.assertEqual(prefs["seasonRegion"], "midland")

    def test_merge_keeps_opt_in_and_manual_override(self):
        prefs = merge_avatar_prefs(
            {"festivalOptIn": ["onam"]},
            {"outfitMode": "manual", "manualOutfit": "genz_casual"},
        )
        self.assertEqual(prefs["outfitMode"], "manual")
        self.assertEqual(prefs["manualOutfit"], "genz_casual")
        self.assertEqual(prefs["festivalOptIn"], ["onam"])


class AvatarPreferenceApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("avatar_user", password="x")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_get_returns_defaults(self):
        res = self.client.get("/api/niva/avatar/preferences")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["success"])
        self.assertTrue(data["preferences"]["enabled"])
        self.assertEqual(data["preferences"]["festivalOptIn"], [])
        self.assertFalse(data["glbReady"])
        self.assertEqual(data["renderer"], "static-2d")

    def test_patch_rejects_unknown_ids_by_normalizing(self):
        res = self.client.patch(
            "/api/niva/avatar/preferences",
            {"manualOutfit": "not-a-pack", "festivalOptIn": ["diwali", "nope"], "motion": "reduced"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        prefs = res.json()["preferences"]
        self.assertEqual(prefs["manualOutfit"], "default")
        self.assertEqual(prefs["festivalOptIn"], ["diwali"])
        self.assertEqual(prefs["motion"], "reduced")
        stored = NivaCompanionSettings.objects.get(user=self.user).avatar_prefs
        self.assertEqual(stored["festivalOptIn"], ["diwali"])

    def test_signed_out_is_unauthorized(self):
        anon = APIClient()
        res = anon.get("/api/niva/avatar/preferences")
        self.assertIn(res.status_code, (401, 403))
