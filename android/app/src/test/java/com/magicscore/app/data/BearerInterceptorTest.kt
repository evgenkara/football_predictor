package com.magicscore.app.data

import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Test

class BearerInterceptorTest {
    private class Tokens(
        var current: String? = null,
        var replacement: String? = null,
    ) : BearerTokenSource {
        var refreshCalls = 0
        var lastStale: String? = null

        override fun accessToken() = current

        override fun refreshBlocking(staleToken: String?): String? {
            refreshCalls++
            lastStale = staleToken
            current = replacement
            return current
        }
    }

    private fun execute(
        tokens: Tokens,
        reply: (Int) -> Int = { 200 },
    ): List<String?> {
        val headers = mutableListOf<String?>()
        val client = OkHttpClient.Builder()
            .addInterceptor(BearerInterceptor(tokens))
            .addInterceptor { chain ->
                headers += chain.request().header("Authorization")
                val code = reply(headers.size)
                Response.Builder()
                    .request(chain.request())
                    .protocol(Protocol.HTTP_1_1)
                    .code(code)
                    .message("test")
                    .body("{}".toResponseBody())
                    .build()
            }
            .build()
        client.newCall(Request.Builder()
            .url("https://magicscore.pro/api/v1/matches/123/analysis/")
            .build()).execute().use { response ->
            assertEquals(200, response.code)
        }
        return headers
    }

    @Test fun expiredBearerIsRefreshedBeforePublicAnalyticsReturnsLocked() {
        val tokens = Tokens(current = null, replacement = "fresh")
        assertEquals(listOf("Bearer fresh"), execute(tokens))
        assertEquals(1, tokens.refreshCalls)
    }

    @Test fun rejectedBearerRefreshesOnceAndRetries() {
        val tokens = Tokens(current = "stale", replacement = "fresh")
        assertEquals(listOf("Bearer stale", "Bearer fresh"), execute(tokens) {
            if (it == 1) 401 else 200
        })
        assertEquals(1, tokens.refreshCalls)
        assertEquals("stale", tokens.lastStale)
    }

    @Test fun anonymousRequestDoesNotRequireCredentials() {
        val tokens = Tokens()
        assertEquals(listOf<String?>(null), execute(tokens))
    }
}
