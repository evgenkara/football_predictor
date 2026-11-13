package com.magicscore.app.data

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.util.Base64
import com.magicscore.app.data.remote.AuthApi
import com.magicscore.app.data.remote.FavoriteRequestDto
import com.magicscore.app.data.remote.MeDto
import com.magicscore.app.BuildConfig
import java.security.MessageDigest
import java.security.SecureRandom
import java.time.Instant
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.runBlocking
import okhttp3.Interceptor
import okhttp3.Response

data class AuthUiState(
    val authenticated: Boolean = false,
    val loading: Boolean = false,
    val username: String? = null,
    val email: String? = null,
    val plan: String = "FREE",
    val error: Boolean = false,
)

interface BearerTokenSource {
    fun accessToken(): String?
    fun refreshBlocking(staleToken: String? = null): String?
}

class AuthSession(private val api: AuthApi, private val store: SecureTokenStore) : BearerTokenSource {
    override fun accessToken(): String? = store.read().let {
        it.accessToken.takeIf { token -> token.isNotBlank() && it.expiresAtEpochSeconds > Instant.now().epochSecond + 15 }
    }

    @Synchronized override fun refreshBlocking(staleToken: String?): String? {
        // Share a token already refreshed by a concurrent request; a rejected
        // bearer must be refreshed even if it has not reached local expiry.
        val current = accessToken()
        if (current != null && (staleToken == null || current != staleToken)) return current
        val saved = store.read()
        if (saved.refreshToken.isBlank()) return null
        return runCatching {
            val token = runBlocking(Dispatchers.IO) { api.refreshToken(refreshToken = saved.refreshToken) }
            saveToken(token.accessToken, token.refreshToken, token.expiresIn)
            token.accessToken
        }.getOrElse { store.clear(); null }
    }

    suspend fun exchange(code: String, verifier: String, redirectUri: String) {
        val token = api.exchangeCode(code = code, redirectUri = redirectUri, codeVerifier = verifier)
        saveToken(token.accessToken, token.refreshToken, token.expiresIn)
    }

    fun setPending(state: String, verifier: String) {
        store.write(store.read().copy(pendingState = state, pendingVerifier = verifier))
    }
    fun pending() = store.read()
    fun clear() = store.clear()
    private fun saveToken(access: String, refresh: String, expiresIn: Long) {
        store.write(StoredAuth(
            accessToken = access, refreshToken = refresh,
            expiresAtEpochSeconds = Instant.now().epochSecond + expiresIn.coerceIn(60, 3600),
        ))
    }
}

class BearerInterceptor(private val session: BearerTokenSource) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val original = chain.request()
        // Public match/analysis endpoints respond with 200 + LOCKED to guests.
        // Expired credentials must be refreshed BEFORE that first request:
        // waiting for HTTP 401 would silently downgrade signed-in users.
        val token = session.accessToken() ?: session.refreshBlocking()
        val first = chain.proceed(if (token == null) original else original.newBuilder()
            .header("Authorization", "Bearer $token").build())
        if (first.code != 401 || token == null) return first
        first.close()
        val refreshed = session.refreshBlocking(staleToken = token)
            ?: return chain.proceed(original)
        return chain.proceed(original.newBuilder().header("Authorization", "Bearer $refreshed").build())
    }
}

class AuthRepository(
    private val baseUrl: String,
    private val session: AuthSession,
    private val authenticatedApi: AuthApi,
    private val favorites: FavoriteStore,
) {
    private val mutableState = MutableStateFlow(AuthUiState(authenticated = session.accessToken() != null))
    val state = mutableState.asStateFlow()
    private val redirectUri = "${BuildConfig.APPLICATION_ID}://oauth2redirect"

    fun startLogin(context: Context) {
        val verifier = randomUrlSafe(64)
        val state = randomUrlSafe(32)
        val challenge = Base64.encodeToString(
            MessageDigest.getInstance("SHA-256").digest(verifier.encodeToByteArray()),
            Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING,
        )
        session.setPending(state, verifier)
        val uri = Uri.parse(baseUrl).buildUpon()
            .appendPath("oauth").appendPath("authorize").appendPath("")
            .appendQueryParameter("response_type", "code")
            .appendQueryParameter("client_id", "magicscore-android")
            .appendQueryParameter("redirect_uri", redirectUri)
            .appendQueryParameter("code_challenge", challenge)
            .appendQueryParameter("code_challenge_method", "S256")
            .appendQueryParameter("state", state).build()
        context.startActivity(Intent(Intent.ACTION_VIEW, uri))
    }

    suspend fun handleRedirect(uri: Uri?) {
        if (uri?.scheme != BuildConfig.APPLICATION_ID || uri.host != "oauth2redirect") return
        val pending = session.pending()
        val code = uri.getQueryParameter("code")
        val returnedState = uri.getQueryParameter("state")
        if (code.isNullOrBlank() || returnedState != pending.pendingState || pending.pendingVerifier.isBlank()) {
            mutableState.value = AuthUiState(error = true)
            session.clear()
            return
        }
        mutableState.value = AuthUiState(loading = true)
        runCatching { session.exchange(code, pending.pendingVerifier, redirectUri); refreshProfile() }
            .onFailure { session.clear(); mutableState.value = AuthUiState(error = true) }
    }

    suspend fun refreshProfile() {
        if (session.accessToken() == null && session.refreshBlocking() == null) {
            mutableState.value = AuthUiState()
            return
        }
        mutableState.value = mutableState.value.copy(loading = true, error = false)
        runCatching {
            val me: MeDto = authenticatedApi.me()
            // Account authorization must not depend on optional favorites sync.
            // A favorites API failure previously left a valid bearer session
            // looking logged out, hiding registered-user analysis in the UI.
            mutableState.value = AuthUiState(
                authenticated = true, username = me.user.username,
                email = me.user.email, plan = me.entitlement.plan,
            )
            try {
                syncFavorites()
            } catch (cancel: kotlinx.coroutines.CancellationException) {
                throw cancel
            } catch (_: Exception) {
                // Retry on the next profile refresh; keep the valid login.
            }
        }.onFailure { mutableState.value = mutableState.value.copy(loading = false, error = true) }
    }

    suspend fun logout() {
        runCatching { authenticatedApi.logout() }
        session.clear()
        mutableState.value = AuthUiState()
    }

    fun openExternal(context: Context, path: String) {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(baseUrl).buildUpon()
            .encodedPath(path).clearQuery().build()))
    }

    private suspend fun syncFavorites() {
        val remote = authenticatedApi.favorites().teams.map { it.team.id }.toSet()
        val local = favorites.teamIds.value
        favorites.mergeTeams(remote)
        (local - remote).forEach { authenticatedApi.addFavorite(FavoriteRequestDto(id = it)) }
    }

    private fun randomUrlSafe(bytes: Int): String = ByteArray(bytes).also {
        SecureRandom().nextBytes(it)
    }.let { Base64.encodeToString(it, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING) }
}
