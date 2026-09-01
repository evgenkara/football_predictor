package com.magicscore.app.data.remote

import retrofit2.http.GET
import retrofit2.http.Path
import retrofit2.http.Query

interface MagicscoreApi {
    @GET("health/")
    suspend fun getHealth(): HealthDto

    @GET("matches/")
    suspend fun getMatches(
        @Query("date") date: String,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 100,
    ): PaginatedMatchesDto

    @GET("matches/{id}/")
    suspend fun getMatch(@Path("id") id: Long): MatchDto

    @GET("matches/{id}/statistics/")
    suspend fun getMatchStatistics(@Path("id") id: Long): MatchStatisticsResponseDto

    @GET("matches/{id}/predictions/")
    suspend fun getMatchPredictions(@Path("id") id: Long): MatchPredictionResponseDto
}
