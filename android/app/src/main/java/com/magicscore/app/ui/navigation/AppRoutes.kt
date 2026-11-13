package com.magicscore.app.ui.navigation

object AppRoutes {
    const val CALENDAR = "calendar"
    const val LIVE = "live"
    const val FAVORITES = "favorites"
    const val MATCH = "match/{id}"
    const val TEAM = "team/{id}"
    const val PLAYER = "player/{id}"
    const val SEARCH = "search"
    const val SETTINGS = "settings"
    const val ACCOUNT = "account"
    const val COMPETITION = "competition/{id}"
    fun match(id: Long) = "match/$id"
    fun team(id: Long) = "team/$id"
    fun player(id: Long) = "player/$id"
    fun competition(id: Long) = "competition/$id"
}
