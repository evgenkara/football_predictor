package com.magicscore.app

import android.graphics.Color
import android.os.Bundle
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import com.magicscore.app.ui.MagicscoreApp
import com.magicscore.app.ui.theme.MagicscoreTheme
import androidx.appcompat.app.AppCompatActivity

class MainActivity : AppCompatActivity() {
    private val appContainer by lazy { AppContainer.create(applicationContext) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
        )
        setContent {
            MagicscoreTheme {
                MagicscoreApp(
                    matchesRepository = appContainer.matchesRepository,
                    matchDetailRepository = appContainer.matchDetailRepository,
                    favoriteStore = appContainer.favoriteStore,
                    searchRepository = appContainer.searchRepository,
                    notificationSettings = appContainer.notificationSettings,
                    reminderScheduler = appContainer.reminderScheduler,
                )
            }
        }
    }
}
