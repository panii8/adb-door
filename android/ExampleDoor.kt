package com.example.adbdoor

import org.json.JSONArray
import org.json.JSONObject

/**
 * The smallest working door: one tool, `hello`, answered in plain Kotlin.
 *
 * Declare it in the manifest (see the README), set `ADB_DOOR_AUTHORITY` to
 * `com.example.adbdoor.door` on the computer, and the agent will see a tool called `hello`.
 *
 * A real app replaces the body of [handle] with calls into its own code. Anything that talks to
 * the app's data should go through one place, so that a conversation can be logged and undone.
 */
class ExampleDoor : AdbDoorProvider() {

    override fun handle(body: String, timeoutMs: Long): String {
        val request = JSONObject(body)
        if (request.optInt("version") != 1) {
            return error("This door speaks protocol version 1.")
        }
        return when (request.optString("method")) {
            "declarations" -> JSONObject()
                .put("door", "ok")
                .put(
                    "declarations",
                    JSONArray().put(
                        JSONObject()
                            .put("name", "hello")
                            .put("description", "Greets someone by name.")
                            .put(
                                "parameters",
                                JSONObject()
                                    .put("type", "object")
                                    .put("properties", JSONObject().put("name", JSONObject().put("type", "string")))
                                    .put("required", JSONArray().put("name")),
                            ),
                    ),
                )
                .toString()

            "call" -> {
                val args = request.optJSONObject("args") ?: JSONObject()
                when (request.optString("tool")) {
                    "hello" -> JSONObject()
                        .put("door", "ok")
                        .put("result", JSONObject().put("ok", true).put("greeting", "Hello, ${args.optString("name")}!"))
                        .toString()
                    else -> error("Unknown tool: ${request.optString("tool")}")
                }
            }

            else -> error("Unknown method: ${request.optString("method")}")
        }
    }

    private fun error(reason: String): String =
        JSONObject().put("door", "error").put("error", reason).toString()
}
