package com.magicscore.app.data

import com.magicscore.app.data.remote.MagicscoreApi
import com.magicscore.app.domain.MatchDetail
import com.magicscore.app.domain.MatchAnalysis
import com.magicscore.app.domain.PlayerDetail
import com.magicscore.app.domain.TeamDetail
import com.magicscore.app.domain.CompetitionDetail
import retrofit2.HttpException

sealed interface LookupResult<out T> {
    data class Found<T>(val value: T) : LookupResult<T>
    data object NotFound : LookupResult<Nothing>
}

interface MatchDetailRepository {
    suspend fun getMatch(id: Long): LookupResult<MatchDetail>
    suspend fun getTeam(id: Long): LookupResult<TeamDetail>
    suspend fun getPlayer(id: Long): LookupResult<PlayerDetail>
    suspend fun getCompetition(id: Long): LookupResult<CompetitionDetail> = LookupResult.NotFound
    suspend fun getAnalysis(id: Long): LookupResult<MatchAnalysis> = LookupResult.NotFound
}

class NetworkMatchDetailRepository(private val api: MagicscoreApi) : MatchDetailRepository {
    override suspend fun getMatch(id: Long) = lookup(id) { api.getMatch(it, apiLanguage()).toDomain() }
    override suspend fun getTeam(id: Long) = lookup(id) { api.getTeam(it, apiLanguage()).toDomain() }
    override suspend fun getPlayer(id: Long) = lookup(id) { api.getPlayer(it, apiLanguage()).toDomain() }
    override suspend fun getCompetition(id: Long) = lookup(id) { api.getCompetition(it, apiLanguage()).toDomain() }
    override suspend fun getAnalysis(id: Long) = lookup(id) { api.getMatchAnalysis(it, apiLanguage()).toDomain() }

    private suspend fun <T> lookup(id: Long, block: suspend (Long) -> T): LookupResult<T> {
        require(id > 0)
        return try {
            LookupResult.Found(translateApiFailures { block(id) })
        } catch (failure: RepositoryException.Http) {
            if (failure.statusCode == 404) LookupResult.NotFound else throw failure
        }
    }
}
