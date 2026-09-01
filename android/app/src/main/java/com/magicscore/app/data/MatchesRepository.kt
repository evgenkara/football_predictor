package com.magicscore.app.data

import com.magicscore.app.data.remote.MagicscoreApi
import com.magicscore.app.data.remote.PaginatedMatchesDto
import com.magicscore.app.domain.BackendHealth
import com.magicscore.app.domain.MatchSummary
import java.io.IOException
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.SerializationException
import retrofit2.HttpException

interface MatchesRepository {
    suspend fun getMatchesForDate(date: LocalDate): List<MatchSummary>

    suspend fun checkHealth(): BackendHealth
}

sealed class MatchesRepositoryException(
    message: String,
    cause: Throwable? = null,
) : Exception(message, cause) {
    class Connectivity(cause: IOException) :
        MatchesRepositoryException("The Magicscore API could not be reached.", cause)

    class Http(val statusCode: Int, cause: HttpException) :
        MatchesRepositoryException("The Magicscore API returned HTTP $statusCode.", cause)

    class MalformedResponse(cause: Throwable? = null) :
        MatchesRepositoryException("The Magicscore API returned an invalid response.", cause)
}

class NetworkMatchesRepository(
    private val api: MagicscoreApi,
) : MatchesRepository {
    override suspend fun getMatchesForDate(date: LocalDate): List<MatchSummary> = translateFailures {
        val apiDate = DateTimeFormatter.ISO_LOCAL_DATE.format(date)
        val firstPage = api.getMatches(apiDate, page = 1, pageSize = PAGE_SIZE)
        validatePage(firstPage)

        val expectedPages = if (firstPage.count == 0) {
            1
        } else {
            ((firstPage.count - 1) / PAGE_SIZE) + 1
        }
        if (expectedPages > MAX_PAGES) {
            throw MatchesRepositoryException.MalformedResponse()
        }

        val results = firstPage.results.toMutableList()
        for (page in 2..expectedPages) {
            val payload = api.getMatches(apiDate, page = page, pageSize = PAGE_SIZE)
            validatePage(payload)
            if (payload.count != firstPage.count || payload.results.isEmpty()) {
                throw MatchesRepositoryException.MalformedResponse()
            }
            results += payload.results
        }

        if (results.size != firstPage.count) {
            throw MatchesRepositoryException.MalformedResponse()
        }
        results.map { it.toDomain() }
    }

    override suspend fun checkHealth(): BackendHealth = try {
        if (api.getHealth().status == HEALTHY_STATUS) BackendHealth.Online else BackendHealth.Offline
    } catch (cancellation: CancellationException) {
        throw cancellation
    } catch (_: Exception) {
        BackendHealth.Offline
    }

    private fun validatePage(page: PaginatedMatchesDto) {
        if (page.count < 0 || page.results.size > PAGE_SIZE) {
            throw MatchesRepositoryException.MalformedResponse()
        }
    }

    private suspend fun <T> translateFailures(block: suspend () -> T): T = try {
        block()
    } catch (cancellation: CancellationException) {
        throw cancellation
    } catch (failure: MatchesRepositoryException) {
        throw failure
    } catch (failure: HttpException) {
        throw MatchesRepositoryException.Http(failure.code(), failure)
    } catch (failure: IOException) {
        throw MatchesRepositoryException.Connectivity(failure)
    } catch (failure: SerializationException) {
        throw MatchesRepositoryException.MalformedResponse(failure)
    } catch (failure: IllegalArgumentException) {
        throw MatchesRepositoryException.MalformedResponse(failure)
    } catch (failure: Exception) {
        throw MatchesRepositoryException.MalformedResponse(failure)
    }

    companion object {
        const val PAGE_SIZE = 100
        internal const val MAX_PAGES = 100
        private const val HEALTHY_STATUS = "ok"
    }
}
