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

    def test_real_canonical_clubs_have_crests_without_pfl_projection(self):
        # Website team pages establish canonical IDs 672 and 718. A missing
        # delivery snapshot must not blank the website and Android match API.
        for team_id, name, url in (
            (672, "Карбон (Черкаси)", CLUBS[1][2]),
            (718, "Атлет (Київ)", CLUBS[0][2]),
        ):
            with self.subTest(team_id=team_id):
                team = Team.objects.create(pk=team_id, name=name, raw_data={})
                self.assertEqual(serialize_team(team)["logo"], url)
                self.assertEqual(team_logo_url(None, team_id=team_id), url)

    def test_canonical_club_page_crest_wins_over_tv_thumbnail(self):
        team = Team.objects.create(pk=672, name="Карбон", raw_data={
            "pfl_official_logo": {
                "provider": "pfl_official",
                "team_external_id": "1593",
                "group": "2b",
                "url": "https://pfl.ua/upload/tv/2b/1593.png",
                "identity_verified": True,
                "source": "/standing-json-tv/2b",
            }
        })
        self.assertEqual(serialize_team(team)["logo"], CLUBS[1][2])

    def test_unknown_canonical_id_cannot_borrow_official_crest(self):
        self.assertIsNone(team_logo_url(None, team_id=999999, pfl_raw_data={}))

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
