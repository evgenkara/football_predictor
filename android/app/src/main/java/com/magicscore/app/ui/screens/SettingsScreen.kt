package com.magicscore.app.ui.screens

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatDelegate
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.Switch
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.os.LocaleListCompat
import androidx.core.content.ContextCompat
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.platform.LocalContext
import com.magicscore.app.R
import com.magicscore.app.data.NotificationSettingsStore
import com.magicscore.app.data.AuthRepository
import kotlinx.coroutines.launch

private data class LanguageChoice(val tag: String, val label: Int)

@Composable fun SettingsScreen(
    notificationSettings: NotificationSettingsStore,
    authRepository: AuthRepository,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val auth by authRepository.state.collectAsState()
    LaunchedEffect(Unit) { authRepository.refreshProfile() }
    val reminders by notificationSettings.matchReminders.collectAsState()
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        notificationSettings.setMatchReminders(granted)
    }
    val current = AppCompatDelegate.getApplicationLocales().toLanguageTags()
        .substringBefore(',').ifBlank { "system" }
    val choices = listOf(
        LanguageChoice("system", R.string.language_system),
        LanguageChoice("en", R.string.language_english),
        LanguageChoice("ru", R.string.language_russian),
        LanguageChoice("uk", R.string.language_ukrainian),
    )
    Column(Modifier.fillMaxSize().padding(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconButton(onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, stringResource(R.string.back)) }
            Text(stringResource(R.string.settings), style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold)
        }
        Text(stringResource(R.string.language), style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp))
        choices.forEach { choice ->
            TextButton(
                onClick = {
                    AppCompatDelegate.setApplicationLocales(
                        if (choice.tag == "system") LocaleListCompat.getEmptyLocaleList()
                        else LocaleListCompat.forLanguageTags(choice.tag),
                    )
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    RadioButton(selected = current == choice.tag || (choice.tag == "system" && current == "system"),
                        onClick = null)
                    Text(stringResource(choice.label))
                }
            }
        }
        Text(stringResource(R.string.account), style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp))
        if (auth.authenticated) {
            Text(auth.username ?: auth.email ?: stringResource(R.string.account),
                modifier = Modifier.padding(horizontal = 12.dp))
            Text("${stringResource(R.string.subscription)}: ${auth.plan}",
                modifier = Modifier.padding(horizontal = 12.dp),
                color = MaterialTheme.colorScheme.primary)
            TextButton(onClick = { scope.launch { authRepository.logout() } }) {
                Text(stringResource(R.string.logout))
            }
        } else {
            if (auth.error) Text(stringResource(R.string.auth_session_error),
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.padding(horizontal = 12.dp))
            TextButton(onClick = { authRepository.startLogin(context) }) {
                Text(stringResource(R.string.login))
            }
            Row {
                TextButton(onClick = { authRepository.openExternal(context, "/account/register/") }) {
                    Text(stringResource(R.string.register))
                }
                TextButton(onClick = { authRepository.openExternal(context, "/account/password-reset/") }) {
                    Text(stringResource(R.string.reset_password))
                }
            }
        }
        Text(stringResource(R.string.notifications), style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp))
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(stringResource(R.string.match_reminders))
                Text(stringResource(R.string.match_reminders_description),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Switch(checked = reminders, onCheckedChange = { enabled ->
                if (!enabled) notificationSettings.setMatchReminders(false)
                else if (Build.VERSION.SDK_INT < 33 || ContextCompat.checkSelfPermission(
                        context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) {
                    notificationSettings.setMatchReminders(true)
                } else permission.launch(Manifest.permission.POST_NOTIFICATIONS)
            })
        }
    }
}
