package dev.atvbridge.tv

import dev.atvbridge.tv.model.CommandPayload
import dev.atvbridge.tv.model.CommandResultPayload
import dev.atvbridge.tv.model.Envelope
import dev.atvbridge.tv.model.HealthUpdatePayload
import dev.atvbridge.tv.model.HelloPayload
import dev.atvbridge.tv.model.InfoResponse
import dev.atvbridge.tv.model.MessageType
import dev.atvbridge.tv.model.PairRequest
import dev.atvbridge.tv.model.PairResponse
import dev.atvbridge.tv.model.PingPongPayload
import dev.atvbridge.tv.model.ProtocolJson
import dev.atvbridge.tv.model.StateUpdatePayload
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.encodeToJsonElement
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Verifies Kotlin `@Serializable` protocol models round-trip cleanly against
 * `protocol/vectors/v1_messages.json` (single source of truth shared with Home Assistant).
 */
class ProtocolSerializationTest {

    private val vectors: JsonObject by lazy {
        val candidates = listOf(
            File("../protocol/vectors/v1_messages.json"),
            File("../../protocol/vectors/v1_messages.json"),
            File("protocol/vectors/v1_messages.json"),
        )
        val file = candidates.firstOrNull { it.isFile }
            ?: error("Could not locate protocol/vectors/v1_messages.json from ${File(".").absolutePath}")
        ProtocolJson.decodeFromString<JsonObject>(file.readText())
    }

    @Test
    fun `http info and pair vectors round-trip identically`() {
        val infoVec = vectors.getValue("info").jsonObject
        val info = ProtocolJson.decodeFromJsonElement<InfoResponse>(infoVec)
        assertEquals(infoVec, ProtocolJson.encodeToJsonElement(info).jsonObject)

        val pairReqVec = vectors.getValue("pair_request").jsonObject
        val pairReq = ProtocolJson.decodeFromJsonElement<PairRequest>(pairReqVec)
        assertEquals(pairReqVec, ProtocolJson.encodeToJsonElement(pairReq).jsonObject)

        val pairRespVec = vectors.getValue("pair_response").jsonObject
        val pairResp = ProtocolJson.decodeFromJsonElement<PairResponse>(pairRespVec)
        assertEquals(pairRespVec, ProtocolJson.encodeToJsonElement(pairResp).jsonObject)
    }

    @Test
    fun `hello envelope vector round-trips identically`() {
        val helloVec = vectors.getValue("hello").jsonObject
        val envelope = ProtocolJson.decodeFromJsonElement<Envelope>(helloVec)
        assertEquals(1, envelope.v)
        assertEquals(MessageType.HELLO, envelope.type)

        val payload = ProtocolJson.decodeFromJsonElement<HelloPayload>(envelope.payload)
        val reencoded = Envelope.create(
            type = envelope.type,
            seq = envelope.seq,
            ts = envelope.ts,
            payload = payload,
        )
        assertEquals(helloVec, ProtocolJson.encodeToJsonElement(reencoded).jsonObject)
    }

    @Test
    fun `state_update vectors preserve explicit nulls and defaults`() {
        for (key in listOf(
            "state_update_playing",
            "state_update_playing_local_artwork",
            "state_update_degraded_audio_fallback",
            "state_update_standby",
        )) {
            val vec = vectors.getValue(key).jsonObject
            val envelope = ProtocolJson.decodeFromJsonElement<Envelope>(vec)
            val payload = ProtocolJson.decodeFromJsonElement<StateUpdatePayload>(envelope.payload)
            val reencoded = Envelope.create(envelope.type, envelope.seq, envelope.ts, payload)
            assertEquals("Mismatch for vector '$key'", vec, ProtocolJson.encodeToJsonElement(reencoded).jsonObject)
        }
    }

    @Test
    fun `health_update vectors round-trip identically`() {
        for (key in listOf("health_update_healthy", "health_update_degraded_unbound")) {
            val vec = vectors.getValue(key).jsonObject
            val envelope = ProtocolJson.decodeFromJsonElement<Envelope>(vec)
            val payload = ProtocolJson.decodeFromJsonElement<HealthUpdatePayload>(envelope.payload)
            val reencoded = Envelope.create(envelope.type, envelope.seq, envelope.ts, payload)
            assertEquals("Mismatch for vector '$key'", vec, ProtocolJson.encodeToJsonElement(reencoded).jsonObject)
        }
    }

    @Test
    fun `ping pong command and ack vectors round-trip identically`() {
        val pingVec = vectors.getValue("ping").jsonObject
        val pingEnv = ProtocolJson.decodeFromJsonElement<Envelope>(pingVec)
        val ping = ProtocolJson.decodeFromJsonElement<PingPongPayload>(pingEnv.payload)
        assertEquals(pingVec, ProtocolJson.encodeToJsonElement(Envelope.create(pingEnv.type, pingEnv.seq, pingEnv.ts, ping)).jsonObject)

        val pongVec = vectors.getValue("pong").jsonObject
        val pongEnv = ProtocolJson.decodeFromJsonElement<Envelope>(pongVec)
        val pong = ProtocolJson.decodeFromJsonElement<PingPongPayload>(pongEnv.payload)
        assertEquals(pongVec, ProtocolJson.encodeToJsonElement(Envelope.create(pongEnv.type, pongEnv.seq, pongEnv.ts, pong)).jsonObject)

        val cmdVec = vectors.getValue("command_play_pause").jsonObject
        val cmdEnv = ProtocolJson.decodeFromJsonElement<Envelope>(cmdVec)
        val cmd = ProtocolJson.decodeFromJsonElement<CommandPayload>(cmdEnv.payload)
        assertEquals(cmdVec, ProtocolJson.encodeToJsonElement(Envelope.create(cmdEnv.type, cmdEnv.seq, cmdEnv.ts, cmd)).jsonObject)

        val ackVec = vectors.getValue("ack").jsonObject
        val ackEnv = ProtocolJson.decodeFromJsonElement<Envelope>(ackVec)
        val ack = ProtocolJson.decodeFromJsonElement<CommandResultPayload>(ackEnv.payload)
        assertEquals(ackVec, ProtocolJson.encodeToJsonElement(Envelope.create(ackEnv.type, ackEnv.seq, ackEnv.ts, ack)).jsonObject)
    }

    @Test
    fun `unknown fields are ignored for forward compatibility`() {
        val raw = """
            {
              "v": 1,
              "type": "command",
              "seq": 99,
              "ts": 1766216430000,
              "extra_top": true,
              "payload": {
                "cmd_id": "cmd-99",
                "action": "pause",
                "future_field": "ignored"
              }
            }
        """.trimIndent()
        val envelope = ProtocolJson.decodeFromString<Envelope>(raw)
        val cmd = ProtocolJson.decodeFromJsonElement<CommandPayload>(envelope.payload)
        assertEquals("cmd-99", cmd.cmdId)
        assertEquals("pause", cmd.action)

        // Ensure explicit nulls appear in serialized ack
        val ackJson = ProtocolJson.encodeToString(CommandResultPayload(cmdId = "cmd-99", ok = true))
        assertTrue(ackJson.contains("\"error_code\":null"))
        assertTrue(ackJson.contains("\"message\":null"))
    }
}
