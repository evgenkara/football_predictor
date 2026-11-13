package com.magicscore.app.data

import com.magicscore.app.data.remote.MagicscoreApi
import com.magicscore.app.domain.SearchResult
import com.magicscore.app.domain.SearchResultType

interface SearchRepository {
    suspend fun search(query: String): List<SearchResult>
}

class NetworkSearchRepository(private val api: MagicscoreApi) : SearchRepository {
    override suspend fun search(query: String): List<SearchResult> = translateApiFailures {
        val normalized = query.trim().take(64)
        if (normalized.length < 2) return@translateApiFailures emptyList()
        val payload = api.search(normalized, apiLanguage())
        require(payload.schemaVersion == 1)
        payload.results.mapNotNull { item ->
            val type = when (item.type) {
                "team" -> SearchResultType.Team
                "player" -> SearchResultType.Player
                "competition" -> SearchResultType.Competition
                else -> null
            } ?: return@mapNotNull null
            SearchResult(
                type, item.id, item.displayName,
                item.logo ?: item.photo,
                item.subtitle ?: item.countryName,
            )
        }
    }
}
