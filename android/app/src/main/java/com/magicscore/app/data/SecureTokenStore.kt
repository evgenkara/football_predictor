package com.magicscore.app.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

@Serializable data class StoredAuth(
    val accessToken: String = "",
    val refreshToken: String = "",
    val expiresAtEpochSeconds: Long = 0,
    val pendingState: String = "",
    val pendingVerifier: String = "",
)

class SecureTokenStore(context: Context) {
    private val preferences = context.getSharedPreferences("secure_mobile_auth", Context.MODE_PRIVATE)
    private val json = Json { ignoreUnknownKeys = true }

    @Synchronized fun read(): StoredAuth {
        val encoded = preferences.getString(VALUE, null) ?: return StoredAuth()
        return runCatching {
            val bytes = Base64.decode(encoded, Base64.NO_WRAP)
            val ivLength = bytes[0].toInt() and 0xff
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes, 1, ivLength))
            val clear = cipher.doFinal(bytes, 1 + ivLength, bytes.size - 1 - ivLength)
            json.decodeFromString<StoredAuth>(clear.decodeToString())
        }.getOrElse {
            preferences.edit().remove(VALUE).apply()
            StoredAuth()
        }
    }

    @Synchronized fun write(value: StoredAuth) {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val encrypted = cipher.doFinal(json.encodeToString(StoredAuth.serializer(), value).encodeToByteArray())
        val packed = byteArrayOf(cipher.iv.size.toByte()) + cipher.iv + encrypted
        preferences.edit().putString(VALUE, Base64.encodeToString(packed, Base64.NO_WRAP)).apply()
    }

    @Synchronized fun clear() = preferences.edit().remove(VALUE).apply()

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").run {
            init(KeyGenParameterSpec.Builder(
                ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            ).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build())
            generateKey()
        }
    }

    private companion object {
        const val ALIAS = "magicscore_mobile_oauth_v1"
        const val VALUE = "encrypted_session"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
    }
}
