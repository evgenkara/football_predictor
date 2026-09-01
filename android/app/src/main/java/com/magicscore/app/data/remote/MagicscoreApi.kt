package com.magicscore.app.data.remote

import retrofit2.http.GET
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
}
