package com.magicscore.app.domain

enum class SearchResultType { Team, Player, Competition }

data class SearchResult(
    val type: SearchResultType,
    val id: Long,
    val name: String,
    val image: String?,
    val subtitle: String?,
)
