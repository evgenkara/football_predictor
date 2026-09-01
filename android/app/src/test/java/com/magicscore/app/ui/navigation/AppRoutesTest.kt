package com.magicscore.app.ui.navigation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class AppRoutesTest {
    @Test
    fun `matches is the stable initial route`() {
        assertEquals("matches", AppRoutes.MATCHES)
    }

    @Test
    fun `builds match detail route from canonical positive ID`() {
        assertEquals("match/42", AppRoutes.matchDetail(42))
    }

    @Test
    fun `rejects non-positive match IDs`() {
        assertThrows(IllegalArgumentException::class.java) {
            AppRoutes.matchDetail(0)
        }
    }
}
