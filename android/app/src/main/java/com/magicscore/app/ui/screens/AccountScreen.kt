package com.magicscore.app.ui.screens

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
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.magicscore.app.R
import com.magicscore.app.data.AuthRepository
import kotlinx.coroutines.launch

/** Account is a first-class navigation destination, not a settings preference. */
@Composable
fun AccountScreen(authRepository: AuthRepository, onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val auth by authRepository.state.collectAsState()
    LaunchedEffect(Unit) { authRepository.refreshProfile() }

    Column(
        Modifier.fillMaxSize().padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Row(Modifier.fillMaxWidth()) {
            IconButton(onClick = onBack) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, stringResource(R.string.back))
            }
            Text(
                stringResource(R.string.account),
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
                modifier = Modifier.padding(12.dp),
            )
        }
        if (auth.authenticated) {
            Text(auth.username ?: auth.email ?: stringResource(R.string.account))
            Text("${stringResource(R.string.subscription)}: ${auth.plan}")
            TextButton(onClick = { scope.launch { authRepository.logout() } }) {
                Text(stringResource(R.string.logout))
            }
        } else {
            if (auth.error) {
                Text(
                    stringResource(R.string.auth_session_error),
                    color = MaterialTheme.colorScheme.error,
                )
            }
            TextButton(onClick = { authRepository.startLogin(context) }) {
                Text(stringResource(R.string.login))
            }
            TextButton(onClick = { authRepository.openExternal(context, "/account/register/") }) {
                Text(stringResource(R.string.register))
            }
            TextButton(onClick = {
                authRepository.openExternal(context, "/account/password-reset/")
            }) {
                Text(stringResource(R.string.reset_password))
            }
        }
    }
}
