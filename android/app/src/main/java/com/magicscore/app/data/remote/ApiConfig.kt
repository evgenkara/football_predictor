package com.magicscore.app.data.remote

import com.magicscore.app.BuildConfig
import java.net.URI

/** Configuration boundary for the Magicscore backend only. */
object ApiConfig {
    val baseUrl: String
        get() = validateBaseUrl(BuildConfig.API_BASE_URL, allowLocalHttp = BuildConfig.DEBUG)

    internal fun validateBaseUrl(rawValue: String, allowLocalHttp: Boolean): String {
        val value = rawValue.trim()
        require(value.isNotEmpty()) {
            "The Magicscore API base URL is not configured."
        }

        val uri = runCatching { URI(value) }.getOrElse {
            throw IllegalArgumentException("The Magicscore API base URL is invalid.", it)
        }
        require(uri.host != null && uri.userInfo == null && uri.query == null && uri.fragment == null) {
            "The Magicscore API base URL must be an absolute URL without credentials, query, or fragment."
        }
        require(uri.path == "/api/v1/") {
            "The Magicscore API base URL must end at /api/v1/."
        }

        val secure = uri.scheme.equals("https", ignoreCase = true)
        val permittedEmulatorHttp =
            allowLocalHttp &&
                uri.scheme.equals("http", ignoreCase = true) &&
                uri.host == "10.0.2.2"
        require(secure || permittedEmulatorHttp) {
            "HTTPS is required except for the Android emulator debug endpoint."
        }

        return uri.toASCIIString()
    }
}
