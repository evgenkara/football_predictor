package com.magicscore.app.ui.navigation

object AppRoutes {
    const val MATCHES = "matches"
    const val MATCH_DETAIL = "match/{id}"
    const val FAVORITES = "favorites"
    const val PREDICTIONS = "predictions"
    const val MORE = "more"

    fun matchDetail(matchId: Long): String {
        require(matchId > 0) { "A canonical match ID must be positive." }
        return "match/$matchId"
    }
}
