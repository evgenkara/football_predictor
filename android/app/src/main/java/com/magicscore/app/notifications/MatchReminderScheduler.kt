package com.magicscore.app.notifications

import android.content.Context
import androidx.work.Data
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import com.magicscore.app.R
import com.magicscore.app.domain.MatchSummary
import java.time.Duration
import java.time.Instant
import java.util.concurrent.TimeUnit

class MatchReminderScheduler(context: Context) {
    private val appContext = context.applicationContext
    private val workManager = WorkManager.getInstance(appContext)

    fun schedule(matches: List<MatchSummary>) {
        val now = Instant.now()
        matches.distinctBy { it.id }.forEach { match ->
            val notifyAt = match.kickoff.minus(Duration.ofMinutes(15))
            if (!notifyAt.isAfter(now)) return@forEach
            val request = OneTimeWorkRequestBuilder<MatchReminderWorker>()
                .addTag(MatchReminderWorker.CHANNEL_ID)
                .setInitialDelay(Duration.between(now, notifyAt).toMillis(), TimeUnit.MILLISECONDS)
                .setInputData(Data.Builder()
                    .putLong("match_id", match.id)
                    .putString("title", appContext.getString(R.string.match_starts_soon))
                    .putString("text", "${match.homeTeam.name} — ${match.awayTeam.name}")
                    .build())
                .build()
            workManager.enqueueUniqueWork("match-reminder-${match.id}", ExistingWorkPolicy.REPLACE, request)
        }
    }

    fun cancelAll() = workManager.cancelAllWorkByTag(MatchReminderWorker.CHANNEL_ID)
}
