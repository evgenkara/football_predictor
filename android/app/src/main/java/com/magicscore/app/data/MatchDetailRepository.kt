package com.magicscore.app.data

import com.magicscore.app.data.remote.MagicscoreApi
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.PredictionAvailability
import com.magicscore.app.domain.StatisticsAvailability
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.SerializationException
import retrofit2.HttpException

sealed interface MatchLookupResult {
    data class Found(val match: MatchSummary) : MatchLookupResult
    data object NotFound : MatchLookupResult
}

interface MatchDetailRepository {
    suspend fun getMatch(id: Long): MatchLookupResult
    suspend fun getStatistics(id: Long): StatisticsAvailability
    suspend fun getPrediction(id: Long): PredictionAvailability
}

sealed class MatchDetailRepositoryException(
    message: String,
    cause: Throwable? = null,
) : Exception(message, cause) {
    class Connectivity(cause: IOException) :
        MatchDetailRepositoryException("The Magicscore API could not be reached.", cause)

    class Http(val statusCode: Int, cause: HttpException) :
        MatchDetailRepositoryException("The Magicscore API returned HTTP $statusCode.", cause)

    class MalformedResponse(cause: Throwable? = null) :
        MatchDetailRepositoryException("The Magicscore API returned an invalid response.", cause)
}

class NetworkMatchDetailRepository(
    private val api: MagicscoreApi,
) : MatchDetailRepository {
    override suspend fun getMatch(id: Long): MatchLookupResult {
        require(id > 0) { "A canonical match ID must be positive." }
        return try {
            val match = api.getMatch(id).toDomain()
            require(match.id == id) { "Match response ID does not match the request." }
            MatchLookupResult.Found(match)
        } catch (failure: HttpException) {
            if (failure.code() == 404) MatchLookupResult.NotFound else throw translate(failure)
        } catch (failure: Exception) {
            throw translate(failure)
        }
    }

    override suspend fun getStatistics(id: Long): StatisticsAvailability = translateFailures {
        require(id > 0) { "A canonical match ID must be positive." }
        api.getMatchStatistics(id).toDomain(id)
    }

    override suspend fun getPrediction(id: Long): PredictionAvailability = translateFailures {
        require(id > 0) { "A canonical match ID must be positive." }
        api.getMatchPredictions(id).toDomain(id)
    }

    private suspend fun <T> translateFailures(block: suspend () -> T): T = try {
        block()
    } catch (failure: Exception) {
        throw translate(failure)
    }

    private fun translate(failure: Exception): Exception = when (failure) {
        is CancellationException -> failure
        is MatchDetailRepositoryException -> failure
        is HttpException -> MatchDetailRepositoryException.Http(failure.code(), failure)
        is IOException -> MatchDetailRepositoryException.Connectivity(failure)
        is SerializationException,
        is IllegalArgumentException,
        -> MatchDetailRepositoryException.MalformedResponse(failure)
        else -> MatchDetailRepositoryException.MalformedResponse(failure)
    }
}
