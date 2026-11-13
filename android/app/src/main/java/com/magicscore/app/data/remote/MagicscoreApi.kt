package com.magicscore.app.data.remote

import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.Path
import retrofit2.http.Query

interface MagicscoreApi {
    @GET("search/")
    suspend fun search(
        @Query("q") query: String,
        @Header("Accept-Language") language: String,
    ): SearchDto

    @GET("home/")
    suspend fun getHome(
        @Query("date") date: String,
        @Query("timezone") timezone: String,
        @Header("Accept-Language") language: String,
    ): HomeDto

    @GET("matches/{id}/")
    suspend fun getMatch(
        @Path("id") id: Long,
        @Header("Accept-Language") language: String,
    ): MatchDetailDto

    @GET("matches/{id}/analysis/")
    suspend fun getMatchAnalysis(
        @Path("id") id: Long,
        @Header("Accept-Language") language: String,
    ): MatchAnalysisDto

    @GET("teams/{id}/")
    suspend fun getTeam(
        @Path("id") id: Long,
        @Header("Accept-Language") language: String,
    ): TeamDetailDto

    @GET("competitions/{id}/")
    suspend fun getCompetition(
        @Path("id") id: Long,
        @Header("Accept-Language") language: String,
    ): CompetitionDetailDto

    @GET("players/api-football/{id}/")
    suspend fun getPlayer(
        @Path("id") id: Long,
        @Header("Accept-Language") language: String,
    ): PlayerDetailDto
}
