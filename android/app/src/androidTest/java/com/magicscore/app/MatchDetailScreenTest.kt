package com.magicscore.app

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import com.magicscore.app.domain.MatchScore
import com.magicscore.app.domain.MatchStatus
import com.magicscore.app.domain.MatchSummary
import com.magicscore.app.domain.SeasonSummary
import com.magicscore.app.domain.TeamSummary
import com.magicscore.app.domain.TournamentSummary
import com.magicscore.app.ui.matchdetail.MatchDetailUiState
import com.magicscore.app.ui.matchdetail.PredictionSectionState
import com.magicscore.app.ui.matchdetail.PrimaryMatchState
import com.magicscore.app.ui.matchdetail.StatisticsSectionState
import com.magicscore.app.ui.screens.MatchDetailScreen
import com.magicscore.app.ui.theme.MagicscoreTheme
import java.time.Instant
import org.junit.Rule
import org.junit.Test

class MatchDetailScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun readyDetailHasCoreStructureAndBackControl() {
        composeRule.setContent {
            MagicscoreTheme {
                MatchDetailScreen(
                    state = MatchDetailUiState(
                        primary = PrimaryMatchState.Ready(match),
                        statistics = StatisticsSectionState.Unavailable,
                        prediction = PredictionSectionState.Unavailable,
                    ),
                    onBack = {},
                    onRetryPrimary = {},
                    onRetryStatistics = {},
                    onRetryPrediction = {},
                )
            }
        }

        composeRule.onNodeWithText("Match Detail").assertIsDisplayed()
        composeRule.onNodeWithText("Alpha FC").assertIsDisplayed()
        composeRule.onNodeWithText("Statistics").assertIsDisplayed()
        composeRule.onNodeWithText("Magicscore Prediction").assertIsDisplayed()
        composeRule.onNodeWithContentDescription("Back to matches").assertIsDisplayed()
    }

    private val match = MatchSummary(
        id = 123,
        kickoff = Instant.parse("2026-09-01T18:30:00Z"),
        status = MatchStatus.Scheduled,
        homeTeam = TeamSummary(1, "Alpha FC", "Alpha"),
        awayTeam = TeamSummary(2, "Beta United", "Beta"),
        tournament = TournamentSummary(10, "Test League", "GB"),
        season = SeasonSummary(20, "2026/27"),
        score = MatchScore(null, null),
    )
}
