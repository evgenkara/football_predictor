package com.magicscore.app.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class MatchStatusFormatterTest {
    @Test fun formatsFirstAndSecondHalfMinutes() {
        assertEquals("34′", formatStoredMinute(34, null))
        assertEquals("67′", formatStoredMinute(67, null))
    }

    @Test fun formatsOnlyTrustedAddedTime() {
        assertEquals("45+2′", formatStoredMinute(45, 2))
        assertEquals("45′", formatStoredMinute(45, 0))
        assertEquals("45′", formatStoredMinute(45, 31))
    }

    @Test fun missingOrInvalidMinuteNeverCreatesClock() {
        assertNull(formatStoredMinute(null, 2))
        assertNull(formatStoredMinute(-1, null))
        assertNull(formatStoredMinute(151, null))
    }
}
