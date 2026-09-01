package com.magicscore.app.data.remote

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class ApiConfigTest {
    @Test
    fun `accepts emulator http URL in debug mode`() {
        val result = ApiConfig.validateBaseUrl(
            rawValue = "http://10.0.2.2:8000/api/v1/",
            allowLocalHttp = true,
        )

        assertEquals("http://10.0.2.2:8000/api/v1/", result)
    }

    @Test
    fun `rejects emulator http URL outside debug mode`() {
        assertThrows(IllegalArgumentException::class.java) {
            ApiConfig.validateBaseUrl(
                rawValue = "http://10.0.2.2:8000/api/v1/",
                allowLocalHttp = false,
            )
        }
    }

    @Test
    fun `accepts https API v1 URL`() {
        val result = ApiConfig.validateBaseUrl(
            rawValue = "https://api.example.test/api/v1/",
            allowLocalHttp = false,
        )

        assertEquals("https://api.example.test/api/v1/", result)
    }

    @Test
    fun `rejects provider or non API v1 path`() {
        assertThrows(IllegalArgumentException::class.java) {
            ApiConfig.validateBaseUrl(
                rawValue = "https://api.example.test/provider/football/",
                allowLocalHttp = false,
            )
        }
    }

    @Test
    fun `rejects embedded credentials`() {
        assertThrows(IllegalArgumentException::class.java) {
            ApiConfig.validateBaseUrl(
                rawValue = "https://user:secret@api.example.test/api/v1/",
                allowLocalHttp = false,
            )
        }
    }
}
