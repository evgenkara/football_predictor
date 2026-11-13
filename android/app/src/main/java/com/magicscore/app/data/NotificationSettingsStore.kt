package com.magicscore.app.data

import android.content.Context
import androidx.core.content.edit
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

class NotificationSettingsStore(context: Context) {
    private val preferences = context.getSharedPreferences("notification_settings", Context.MODE_PRIVATE)
    private val state = MutableStateFlow(preferences.getBoolean("match_reminders", false))
    val matchReminders: StateFlow<Boolean> = state.asStateFlow()

    fun setMatchReminders(enabled: Boolean) {
        preferences.edit { putBoolean("match_reminders", enabled) }
        state.value = enabled
    }
}
