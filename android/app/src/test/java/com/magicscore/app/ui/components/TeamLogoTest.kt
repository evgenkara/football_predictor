package com.magicscore.app.ui.components

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class TeamLogoTest {
    @Test fun `canonical Karbon and Atlet crests survive old mobile API`() {
        assertEquals(
            "https://pfl.ua/uploads/2607/02Yq_z3zZX5pDkGVgGY3HgnU-4koqXd2.png",
            effectiveTeamLogoUrl(null, 672L, "https://magicscore.pro/api/v1/"),
        )
        assertEquals(
            "https://pfl.ua/uploads/2507/iOcb2Z6mZGlM0TkexcqdWZBuPPXwWTCq.png",
            effectiveTeamLogoUrl("https://wrong.example/old.png", 718L, "https://magicscore.pro/api/v1/"),
        )
        assertNull(effectiveTeamLogoUrl(null, 100005L, "https://magicscore.pro/api/v1/"))
    }

    @Test fun `server hosted static crest is made absolute`() {
        assertEquals(
            "https://magicscore.pro/static/web/team-logos/26451.png",
            normalizeTeamLogoUrl(
                "/static/web/team-logos/26451.png",
                "https://magicscore.pro/api/v1/",
            ),
        )
    }

    @Test fun `official pfl crest url is preserved`() {
        val url = "https://pfl.ua/uploads/2607/02Yq_z3zZX5pDkGVgGY3HgnU-4koqXd2.png"
        assertEquals(url, normalizeTeamLogoUrl(url, "https://magicscore.pro/api/v1/"))
    }

    @Test fun `untrusted relative asset is not loaded`() {
        assertNull(normalizeTeamLogoUrl("../strange-logo.png", "https://magicscore.pro/api/v1/"))
        assertNull(normalizeTeamLogoUrl("http://insecure.test/logo.png", "https://magicscore.pro/api/v1/"))
    }
}
