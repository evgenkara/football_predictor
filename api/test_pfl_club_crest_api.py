"""Official PFL club logos must pass through the mobile match API."""
from django.test import TestCase
from football.models import Team
from api.v1.serializers import serialize_team
from web.services.media import official_pfl_logo_source, team_logo_url

CLUBS = (
    ("Атлет (Київ)", "1577",
     "https://pfl.ua/uploads/2507/iOcb2Z6mZGlM0TkexcqdWZBuPPXwWTCq.png"),
    ("Карбон (Черкаси)", "1593",
     "https://pfl.ua/uploads/2607/02Yq_z3zZX5pDkGVgGY3HgnU-4koqXd2.png"),
)


class PFLClubCrestMobileApiTests(TestCase):
    def test_verified_2b_crests_are_serialized_without_api_football_id(self):
        for name, native_id, url in CLUBS:
            with self.subTest(name=name):
                team = Team.objects.create(name=name, raw_data={
                    "pfl_official_logo": {
                        "provider": "pfl_official",
                        "team_external_id": native_id,
                        "group": "2b", "url": url,
                        "identity_verified": True,
                        "source": "/team/view/" + native_id,
                    },
                })
                self.assertEqual(serialize_team(team)["logo"], url)

    def test_wrong_group_or_unverified_identity_never_produces_crest(self):
        _, native_id, url = CLUBS[1]
        for group, verified in (("2a", True), ("2b", False)):
            self.assertIsNone(team_logo_url(None, pfl_raw_data={
                "pfl_official_logo": {
                    "provider": "pfl_official", "team_external_id": native_id,
                    "group": group, "url": url,
                    "identity_verified": verified,
                    "source": "/team/view/" + native_id,
                },
            }))

    def test_official_id_mapping_is_exact(self):
        for _, native_id, url in CLUBS:
            self.assertEqual(official_pfl_logo_source("2b", native_id, url),
                             "/team/view/" + native_id)
        self.assertIsNone(official_pfl_logo_source("2b", "1594", CLUBS[1][2]))
