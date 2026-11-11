package com.magicscore.app.ui

import androidx.compose.runtime.Composable
import androidx.compose.ui.res.stringResource
import com.magicscore.app.R
import com.magicscore.app.domain.MatchStatus

/** Formats only a provider-persisted clock; null means a localized status label is required. */
internal fun formatStoredMinute(minute: Int?, extra: Int?): String? {
    val safeMinute = minute?.takeIf { it in 0..150 } ?: return null
    val safeExtra = extra?.takeIf { it in 1..30 }
    return buildString {
        append(safeMinute)
        safeExtra?.let { append("+$it") }
        append('′')
    }
}

@Composable internal fun localizedStatus(status: MatchStatus): String = stringResource(when (status) {
    MatchStatus.Scheduled -> R.string.scheduled
    MatchStatus.Live -> R.string.live
    MatchStatus.Finished -> R.string.finished
    MatchStatus.Postponed -> R.string.postponed
    MatchStatus.Cancelled -> R.string.cancelled
    MatchStatus.Interrupted -> R.string.interrupted
    MatchStatus.Suspended -> R.string.suspended
    MatchStatus.Abandoned -> R.string.abandoned
    MatchStatus.Awarded -> R.string.awarded
    MatchStatus.Walkover -> R.string.walkover
    MatchStatus.Unknown -> R.string.unknown_status
})
