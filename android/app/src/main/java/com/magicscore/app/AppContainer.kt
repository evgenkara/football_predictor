package com.magicscore.app

import com.magicscore.app.data.MatchesRepository
import com.magicscore.app.data.NetworkMatchesRepository
import com.magicscore.app.data.remote.ApiConfig
import com.magicscore.app.data.remote.MagicscoreApi
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory

class AppContainer private constructor(
    val matchesRepository: MatchesRepository,
) {
    companion object {
        @OptIn(ExperimentalSerializationApi::class)
        fun create(baseUrl: String = ApiConfig.baseUrl): AppContainer {
            val validatedBaseUrl = ApiConfig.validateBaseUrl(
                rawValue = baseUrl,
                allowLocalHttp = BuildConfig.DEBUG,
            )
            val json = Json {
                ignoreUnknownKeys = true
                explicitNulls = true
            }
            val retrofit = Retrofit.Builder()
                .baseUrl(validatedBaseUrl)
                .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
                .build()
            val api = retrofit.create(MagicscoreApi::class.java)
            return AppContainer(NetworkMatchesRepository(api))
        }

        fun forRepository(repository: MatchesRepository): AppContainer = AppContainer(repository)
    }
}
