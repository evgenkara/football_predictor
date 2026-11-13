package com.magicscore.app.data.remote

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import retrofit2.http.Body
import retrofit2.http.Field
import retrofit2.http.FormUrlEncoded
import retrofit2.http.GET
import retrofit2.http.POST

interface AuthApi {
    @FormUrlEncoded
    @POST("oauth/token/")
    suspend fun exchangeCode(
        @Field("grant_type") grantType: String = "authorization_code",
        @Field("client_id") clientId: String = "magicscore-android",
        @Field("code") code: String,
        @Field("redirect_uri") redirectUri: String,
        @Field("code_verifier") codeVerifier: String,
    ): TokenDto

    @FormUrlEncoded
    @POST("oauth/token/")
    suspend fun refreshToken(
        @Field("grant_type") grantType: String = "refresh_token",
        @Field("client_id") clientId: String = "magicscore-android",
        @Field("refresh_token") refreshToken: String,
    ): TokenDto

    @POST("oauth/logout/") suspend fun logout()
    @GET("me/") suspend fun me(): MeDto
    @GET("favorites/") suspend fun favorites(): FavoritesDto
    @POST("favorites/") suspend fun addFavorite(@Body request: FavoriteRequestDto)
}

@Serializable data class TokenDto(
    @SerialName("access_token") val accessToken: String,
    @SerialName("refresh_token") val refreshToken: String,
    @SerialName("expires_in") val expiresIn: Long,
)

@Serializable data class MeDto(
    val user: UserDto,
    val entitlement: EntitlementDto,
)
@Serializable data class UserDto(val id: Long, val username: String? = null, val email: String? = null)
@Serializable data class EntitlementDto(val plan: String)
@Serializable data class FavoritesDto(val teams: List<FavoriteTeamDto> = emptyList())
@Serializable data class FavoriteTeamDto(val team: TeamDto)
@Serializable data class FavoriteRequestDto(val type: String = "team", val id: Long)
