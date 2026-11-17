package com.example.adbdoor // change to your own package, or keep it and import this class

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.net.Uri
import android.os.Binder
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.util.Log
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.FileNotFoundException
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * The door: the one way an AI agent on a computer talks to this app, over `adb`.
 *
 * **Two walls, and you need both.**
 *
 * 1. The manifest requires `android.permission.DUMP`. `adb shell` has it and no installed app
 *    can, unless someone grants it through `adb`. The system rejects everyone else before the
 *    call gets here.
 * 2. [requireCable] requires the caller to be user 2000, `shell`. Even if someone granted `DUMP`
 *    to another app with `pm grant`, that app would still not be `shell`.
 *
 * **The transport is two files that do not exist.** The computer runs:
 *
 * ```
 * adb shell -T "content write --uri content://AUTHORITY/request/ID
 *            && content read  --uri content://AUTHORITY/response/ID"
 * ```
 *
 * The request enters through the standard input of `content write` and arrives here as a pipe;
 * the response leaves through another pipe towards `content read`. On the command line only ID
 * travels, a UUID: no data from the user ever goes through it, so there is nothing to escape and
 * no 32,767-character limit on Windows.
 *
 * This class does not interpret the request. It hands the whole JSON text to [handle], which is
 * where your app's contract lives. See docs/PROTOCOL.md for what [handle] receives and returns.
 */
abstract class AdbDoorProvider : ContentProvider() {

    /**
     * Answer one request. [body] is the request JSON; return the response JSON.
     *
     * Runs on a background thread, one thread per request, so it may block for up to
     * [timeoutMs]. It must always return a JSON object with `"door": "ok"` or
     * `"door": "error"` plus an `"error"` string. Throwing is allowed: the exception message is
     * sent back as a door error.
     */
    protected abstract fun handle(body: String, timeoutMs: Long): String

    /** What your app waits per call. The computer waits a little longer. */
    protected open val timeoutMs: Long = 60_000L

    override fun onCreate(): Boolean = true

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        requireCable()
        purgeOld()
        val parts = uri.pathSegments
        if (parts.size != 2 || !VALID_ID.matches(parts[1])) {
            throw FileNotFoundException("The door does not know $uri")
        }
        val id = parts[1]
        return when (parts[0]) {
            "request" -> openRequest(id, mode)
            "response" -> openResponse(id, mode)
            else -> throw FileNotFoundException("The door does not know $uri")
        }
    }

    private fun openRequest(id: String, mode: String): ParcelFileDescriptor {
        if (!mode.startsWith("w")) throw FileNotFoundException("A request is write-only")
        val pending = Pending()
        if (pendings.putIfAbsent(id, pending) != null) {
            throw FileNotFoundException("Request $id already exists")
        }
        val (read, write) = ParcelFileDescriptor.createPipe()
        thread(name = "door-request", isDaemon = true) {
            val response = try {
                val body = ParcelFileDescriptor.AutoCloseInputStream(read).use { readCapped(it) }
                handle(String(body, Charsets.UTF_8), timeoutMs)
            } catch (e: Throwable) {
                Log.e(TAG, "Request $id could not be served", e)
                errorJson("The door could not serve the request: ${e.message ?: e}")
            }
            pending.resolve(response)
        }
        // When we return it, Android closes our copy of this end: when `content write` closes its
        // own, the thread above sees the end of the file.
        return write
    }

    private fun openResponse(id: String, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw FileNotFoundException("A response is read-only")
        val pending = pendings[id] ?: throw FileNotFoundException("There is no request $id")
        val (read, write) = ParcelFileDescriptor.createPipe()
        thread(name = "door-response", isDaemon = true) {
            val text = pending.await(timeoutMs + MARGIN_MS)
                ?: errorJson("The app did not answer in time. The call may still have been applied: check before repeating it.")
            pendings.remove(id)
            try {
                ParcelFileDescriptor.AutoCloseOutputStream(write).use {
                    it.write(text.toByteArray(Charsets.UTF_8))
                }
            } catch (e: IOException) {
                Log.w(TAG, "Nobody read the response of $id", e)
            }
        }
        return read
    }

    // Everything else a ContentProvider can do is closed, and closed *after* looking at who is
    // calling: a door that answers differently depending on who asks has already said too much.

    override fun query(
        uri: Uri,
        projection: Array<out String>?,
        selection: String?,
        selectionArgs: Array<out String>?,
        sortOrder: String?,
    ): Cursor? {
        requireCable()
        throw UnsupportedOperationException(PIPE_ONLY)
    }

    override fun getType(uri: Uri): String? = null

    override fun insert(uri: Uri, values: ContentValues?): Uri? {
        requireCable()
        throw UnsupportedOperationException(PIPE_ONLY)
    }

    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int {
        requireCable()
        throw UnsupportedOperationException(PIPE_ONLY)
    }

    override fun update(
        uri: Uri,
        values: ContentValues?,
        selection: String?,
        selectionArgs: Array<out String>?,
    ): Int {
        requireCable()
        throw UnsupportedOperationException(PIPE_ONLY)
    }

    override fun call(method: String, arg: String?, extras: Bundle?): Bundle? {
        requireCable()
        throw UnsupportedOperationException(PIPE_ONLY)
    }

    /** The second wall. The first one, the `DUMP` permission, is in the manifest. */
    private fun requireCable() {
        val uid = Binder.getCallingUid()
        // The Android user is in the last digits: 2000 in the main profile.
        if (uid % PER_USER_RANGE != SHELL_UID) {
            Log.w(TAG, "Rejected a call from uid $uid: the door only obeys the cable")
            throw SecurityException("This door only obeys adb (uid $SHELL_UID). Uid $uid called.")
        }
    }

    private fun purgeOld() {
        val cutoff = System.currentTimeMillis() - EXPIRY_MS
        val it = pendings.entries.iterator()
        while (it.hasNext()) {
            if (it.next().value.created < cutoff) it.remove()
        }
    }

    private fun readCapped(input: InputStream): ByteArray {
        val out = ByteArrayOutputStream()
        val chunk = ByteArray(16 * 1024)
        var total = 0
        while (true) {
            val n = input.read(chunk)
            if (n < 0) break
            total += n
            if (total > MAX_BYTES) throw IOException("The request is over ${MAX_BYTES / (1024 * 1024)} MB")
            out.write(chunk, 0, n)
        }
        return out.toByteArray()
    }

    private fun errorJson(reason: String): String =
        JSONObject().put("door", "error").put("error", reason).toString()

    private class Pending {
        val created = System.currentTimeMillis()
        private val latch = CountDownLatch(1)
        @Volatile private var text: String? = null

        fun resolve(t: String) {
            text = t
            latch.countDown()
        }

        fun await(ms: Long): String? = if (latch.await(ms, TimeUnit.MILLISECONDS)) text else null
    }

    companion object {
        private const val TAG = "AdbDoor"

        /** `Process.SHELL_UID`, which is not public API. It is the user of `adb shell`. */
        private const val SHELL_UID = 2000
        private const val PER_USER_RANGE = 100_000

        private const val MARGIN_MS = 5_000L

        /** A request whose response nobody came to read is dropped after ten minutes. */
        private const val EXPIRY_MS = 10 * 60_000L

        private const val MAX_BYTES = 8 * 1024 * 1024

        private val VALID_ID = Regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

        private const val PIPE_ONLY = "The door speaks through request/ID and response/ID, nothing else"

        private val pendings = ConcurrentHashMap<String, Pending>()
    }
}
