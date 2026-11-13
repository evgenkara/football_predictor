package com.magicscore.app

import android.content.Context
import com.magicscore.app.data.FavoriteStore
import com.magicscore.app.data.LocalFavoriteStore
import com.magicscore.app.data.MatchDetailRepository
import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.data.NetworkMatchDetailRepository
import com.magicscore.app.data.NetworkMatchesRepository
import com.magicscore.app.data.NetworkSearchRepository
import com.magicscore.app.data.SearchRepository
import com.magicscore.app.data.NotificationSettingsStore
import com.magicscore.app.data.AuthRepository
import com.magicscore.app.data.AuthSession
import com.magicscore.app.data.BearerInterceptor
import com.magicscore.app.data.SecureTokenStore
import com.magicscore.app.data.remote.AuthApi
import com.magicscore.app.notifications.MatchReminderScheduler
import com.magicscore.app.data.remote.ApiConfig
import com.magicscore.app.data.remote.MagicscoreApi
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import okhttp3.OkHttpClient

class AppContainer private constructor(
    val matchesRepository: MatchesRepository,
    val matchDetailRepository: MatchDetailRepository,
    val favoriteStore: FavoriteStore,
    val searchRepository: SearchRepository,
    val notificationSettings: NotificationSettingsStore,
    val reminderScheduler: MatchReminderScheduler,
    val authRepository: AuthRepository,
) {
    companion object {
        @OptIn(ExperimentalSerializationApi::class)
        fun create(context: Context, baseUrl: String = ApiConfig.baseUrl): AppContainer {
            val validatedBaseUrl = ApiConfig.validateBaseUrl(
                rawValue = baseUrl,
                allowLocalHttp = BuildConfig.DEBUG,
            )
            val json = Json {
                ignoreUnknownKeys = true
                explicitNulls = true
            }
            val converter = json.asConverterFactory("application/json".toMediaType())
            val publicRetrofit = Retrofit.Builder()
                .baseUrl(validatedBaseUrl)
                .addConverterFactory(converter)
                .build()
            val tokenApi = publicRetrofit.create(AuthApi::class.java)
            val authSession = AuthSession(tokenApi, SecureTokenStore(context.applicationContext))
            val authenticatedClient = OkHttpClient.Builder()
                .addInterceptor(BearerInterceptor(authSession)).build()
            val retrofit = Retrofit.Builder().baseUrl(validatedBaseUrl)
                .client(authenticatedClient).addConverterFactory(converter).build()
            val api = retrofit.create(MagicscoreApi::class.java)
            val favoriteStore = LocalFavoriteStore(context.applicationContext)
            val authApi = retrofit.create(AuthApi::class.java)
            return AppContainer(
                matchesRepository = NetworkMatchesRepository(api),
                matchDetailRepository = NetworkMatchDetailRepository(api),
                favoriteStore = favoriteStore,
                searchRepository = NetworkSearchRepository(api),
                notificationSettings = NotificationSettingsStore(context.applicationContext),
                reminderScheduler = MatchReminderScheduler(context.applicationContext),
                authRepository = AuthRepository(
                    validatedBaseUrl, authSession, authApi, favoriteStore,
                ),
            )
        }

        fun forRepositories(
            matchesRepository: MatchesRepository,
            matchDetailRepository: MatchDetailRepository,
            favoriteStore: FavoriteStore,
            searchRepository: SearchRepository,
            notificationSettings: NotificationSettingsStore,
            reminderScheduler: MatchReminderScheduler,
            authRepository: AuthRepository,
        ): AppContainer = AppContainer(
            matchesRepository, matchDetailRepository, favoriteStore, searchRepository,
            notificationSettings, reminderScheduler,
            authRepository,
        )
    }
}
