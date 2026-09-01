package com.magicscore.app

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class MagicscoreAppTest {
    @get:Rule
    val composeRule = createAndroidComposeRule<MainActivity>()

    @Test
    fun shellDisplaysMagicscoreTitle() {
        composeRule
            .onNodeWithText("Magicscore", useUnmergedTree = true)
            .assertIsDisplayed()
        composeRule
            .onNodeWithText("Match Center", useUnmergedTree = true)
            .assertIsDisplayed()
        composeRule
            .onNodeWithText("Today", useUnmergedTree = true)
            .assertIsDisplayed()
    }
}
