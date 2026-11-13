package com.magicscore.app.data.remote

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class ApiConfigTest {
    @Test fun `release accepts only canonical https API root`() {
        assertEquals("https://magicscore.pro/api/v1/", ApiConfig.validateBaseUrl("https://magicscore.pro/api/v1/", false))
        assertThrows(IllegalArgumentException::class.java) { ApiConfig.validateBaseUrl("http://magicscore.pro/api/v1/", false) }
        assertThrows(IllegalArgumentException::class.java) { ApiConfig.validateBaseUrl("https://magicscore.pro/", false) }
    }

    @Test fun `debug permits emulator localhost only`() {
        assertEquals("http://10.0.2.2:8000/api/v1/", ApiConfig.validateBaseUrl("http://10.0.2.2:8000/api/v1/", true))
        assertThrows(IllegalArgumentException::class.java) { ApiConfig.validateBaseUrl("http://example.test/api/v1/", true) }
    }
}
