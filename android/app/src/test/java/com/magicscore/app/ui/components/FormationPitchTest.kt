package com.magicscore.app.ui.components

import com.magicscore.app.domain.LineupPlayer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class FormationPitchTest {
    private fun player(across: Float?, depth: Float?) =
        LineupPlayer(123L, "Test", 1, "G", null, "", across, depth)

    @Test fun `both clubs project onto different halves of one field`() {
        val home = requireNotNull(projectPitchPoint(player(50f, 8f), true))
        val away = requireNotNull(projectPitchPoint(player(50f, 8f), false))
        assertEquals(0.1136f, home.first, 0.0001f)
        assertEquals(0.8864f, away.first, 0.0001f)
        assertEquals(home.second, away.second, 0.0001f)
    }

    @Test fun `missing or invalid provider positions are not fabricated`() {
        assertNull(projectPitchPoint(player(null, 50f), true))
        assertNull(projectPitchPoint(player(30f, null), false))
        assertNull(projectPitchPoint(player(-1f, 50f), true))
        assertNull(projectPitchPoint(player(Float.NaN, 50f), false))
    }
}
