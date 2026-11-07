package com.magicscore.app.data

import android.content.Context
import androidx.core.content.edit
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

interface FavoriteStore {
    val teamIds: StateFlow<Set<Long>>
    fun toggle(teamId: Long)
}

class LocalFavoriteStore(context: Context) : FavoriteStore {
    private val preferences = context.getSharedPreferences("local_favorites", Context.MODE_PRIVATE)
    private val state = MutableStateFlow(
        preferences.getStringSet(KEY, emptySet()).orEmpty().mapNotNull(String::toLongOrNull).toSet(),
    )
    override val teamIds = state.asStateFlow()

    override fun toggle(teamId: Long) {
        require(teamId > 0)
        val next = state.value.toMutableSet().also {
            if (!it.add(teamId)) it.remove(teamId)
        }.toSet()
        preferences.edit { putStringSet(KEY, next.map(Long::toString).toSet()) }
        state.value = next
    }

    private companion object { const val KEY = "team_ids" }
}
