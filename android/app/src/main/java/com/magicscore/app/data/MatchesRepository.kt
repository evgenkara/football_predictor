package com.magicscore.app.data

import com.magicscore.app.data.remote.MagicscoreApi
import com.magicscore.app.domain.TournamentGroup
import java.io.IOException
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import androidx.appcompat.app.AppCompatDelegate
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.SerializationException
import retrofit2.HttpException

interface MatchesRepository {
    suspend fun getMatchesForDate(date: LocalDate): List<TournamentGroup>
}

sealed class RepositoryException(message: String, cause: Throwable? = null) : Exception(message, cause) {
    class Connectivity(cause: IOException) : RepositoryException("connectivity", cause)
    class Http(val statusCode: Int, cause: HttpException) : RepositoryException("http_$statusCode", cause)
    class MalformedResponse(cause: Throwable? = null) : RepositoryException("malformed_response", cause)
}

internal fun apiLanguage(
    applicationTags: String = AppCompatDelegate.getApplicationLocales().toLanguageTags(),
    systemLanguage: String = Locale.getDefault().language,
): String = applicationTags.substringBefore(',').substringBefore('-').takeIf {
    it in setOf("uk", "ru", "en")
} ?: systemLanguage.substringBefore('-').takeIf {
    it in setOf("uk", "ru", "en")
} ?: "en"
internal fun apiTimezone(zoneId: String = ZoneId.systemDefault().id): String = when (zoneId) {
    // Some Android builds still expose the pre-2022 alias, while the VPS tzdata
    // accepts only the canonical IANA spelling.
    "Europe/Kiev" -> "Europe/Kyiv"
    else -> zoneId
}

internal suspend fun <T> translateApiFailures(block: suspend () -> T): T = try {
    block()
} catch (failure: CancellationException) {
    throw failure
} catch (failure: HttpException) {
    throw RepositoryException.Http(failure.code(), failure)
} catch (failure: IOException) {
    throw RepositoryException.Connectivity(failure)
} catch (failure: SerializationException) {
    throw RepositoryException.MalformedResponse(failure)
} catch (failure: IllegalArgumentException) {
    throw RepositoryException.MalformedResponse(failure)
}

class NetworkMatchesRepository(private val api: MagicscoreApi) : MatchesRepository {
    override suspend fun getMatchesForDate(date: LocalDate): List<TournamentGroup> = translateApiFailures {
        val payload = api.getHome(date.toString(), apiTimezone(), apiLanguage())
        require(payload.schemaVersion == 1 && payload.date == date.toString())
        payload.leagues.map { it.toDomain() }
    }
}
