"""Linux server checks. Importing the panel doesn't start services or send commands."""
import base64
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ["TETRA_LAB_CONF"] = "/dev/null"
import tetra_dash as dash
from websockets.datastructures import Headers


class TextPacketTests(unittest.TestCase):
    def setUp(self):
        self.old_mr = dash._sds_mr
        dash._sds_mr = 0
        self.addCleanup(setattr, dash, "_sds_mr", self.old_mr)

    def test_normal_ascii_has_full_sds_tl_header(self):
        self.assertEqual(dash.build_sds_text("MSG TEST"), b"\x82\x00\x01\x01MSG TEST")

    def test_normal_cyrillic_is_preserved_as_ucs2(self):
        self.assertEqual(dash.build_sds_text("Тестовое сообщение"), b"\x82\x00\x01\x1a" + "Тестовое сообщение".encode("utf-16-be"))

    def test_home_matches_yesterdays_successful_packet(self):
        self.assertEqual(dash.build_home_display("IDLE TL", pid=220, layout="sdstl"), bytes.fromhex("dc00010149444c4520544c"))

    def test_home_cyrillic_is_not_replaced_with_question_marks(self):
        self.assertEqual(dash.build_home_display("Тест", pid=220, layout="sdstl"), b"\xdc\x00\x01\x1a" + "Тест".encode("utf-16-be"))

    def test_raw_rejects_instead_of_corrupting_cyrillic(self):
        with self.assertRaisesRegex(ValueError, "SDS-TL"):
            dash.build_home_display("Тест", pid=220, layout="raw")

    def test_unsupported_unicode_is_reported(self):
        with self.assertRaisesRegex(ValueError, "UCS-2"):
            dash.build_sds_text("😀")


class SdsDispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sent = []

        async def send(raw):
            import json
            cmd = json.loads(raw)["SendSds"]
            self.sent.append(cmd)
            dash.STATE.pending[cmd["handle"]].set_result({"success": True})

        self.patches = [
            patch.object(dash, "SDS_SOURCE_ISSI", 2501206),
            patch.object(dash.STATE, "control_ws", SimpleNamespace(send=send)),
            patch.object(dash.STATE, "pending", {}),
            patch.object(dash.STATE, "subscribers", {2501206: {}, 2503492: {}}),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    async def test_manual_home_uses_selected_radio_not_configured_broadcast(self):
        with patch.object(dash, "HOME_DISPLAY_DEST", 0xFFFFFF):
            result = await dash.home_display("IDLE TL", pid=220, layout="sdstl", dest_ssi=2503492)
        self.assertTrue(result["ok"])
        self.assertFalse(self.sent[0]["dest_is_group"])
        self.assertEqual(self.sent[0]["dest_ssi"], 2503492)
        self.assertEqual(result["destinations"], [2503492])

    async def test_result_confirms_bs_acceptance_not_radio_delivery(self):
        result = await dash.send_sds(2503492, "TEST")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["delivery"], "unconfirmed")
        self.assertNotIn("delivered", result)

    async def test_registered_alternate_sender_is_explicit(self):
        result = await dash.send_sds(2501206, "Тестовое сообщение", source_ssi=2503492)
        self.assertTrue(result["ok"])
        self.assertEqual(self.sent[0]["source_ssi"], 2503492)
        self.assertEqual(self.sent[0]["dest_ssi"], 2501206)
        self.assertEqual(bytes(self.sent[0]["payload"])[4:], "Тестовое сообщение".encode("utf-16-be"))

    async def test_unknown_sender_is_rejected_without_transmission(self):
        result = await dash.send_sds(2501206, "TEST", source_ssi=9999999)
        self.assertFalse(result["ok"])
        self.assertEqual(self.sent, [])

    async def test_manual_home_rejects_unregistered_destination(self):
        result = await dash.home_display("TEST", pid=220, layout="sdstl", dest_ssi=9999999)
        self.assertFalse(result["ok"])
        self.assertEqual(self.sent, [])

    async def test_send_failure_cleans_pending_handle(self):
        with patch.object(dash.STATE, "control_ws", SimpleNamespace(send=AsyncMock(side_effect=OSError("offline")))):
            result = await dash.send_sds(2503492, "TEST")
        self.assertFalse(result["ok"])
        self.assertEqual(dash.STATE.pending, {})

    async def test_failed_home_send_is_not_marked_as_displayed(self):
        with patch.object(dash, "_home_shown", ""), patch.object(dash, "HOME_DISPLAY_DEST", 0xFFFFFF), patch.object(dash, "send_sds_payload", new=AsyncMock(return_value={"ok":False,"error":"offline"})) as send:
            self.assertFalse((await dash.home_display("TEST"))["ok"])
            self.assertFalse((await dash.home_display("TEST"))["ok"])
            self.assertEqual(send.await_count, 2)


class HttpAssetsTests(unittest.TestCase):
    def request(self, path, authenticated=True):
        headers = Headers()
        if authenticated:
            token = base64.b64encode(b"operator:test-password").decode()
            headers["Authorization"] = "Basic " + token
        with patch.multiple(dash, AUTH_REQUIRED=True, DASH_USER="operator", DASH_PASSWORD="test-password"):
            return dash.http_page(None, SimpleNamespace(path=path, headers=headers))

    def test_all_assets_require_authentication(self):
        for path in ("/", "/dash.css", "/dash.js", "/ws"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path, False).status_code, 401)

    def test_assets_have_correct_types_and_uncached_bodies(self):
        for path, mime in (("/", "text/html"), ("/dash.css?v=1", "text/css"), ("/dash.js", "text/javascript")):
            response = self.request(path)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.headers["Content-Type"].startswith(mime))
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertGreater(len(response.body), 100)

    def test_unknown_paths_cannot_read_configuration(self):
        for path in ("/demo.json", "/tetra_dash.py", "/../tetra-lab.conf", "/../../etc/tetra-lab.conf"):
            self.assertEqual(self.request(path).status_code, 404)

    def test_html_sets_session_cookie_and_websocket_passes_through(self):
        response = self.request("/")
        self.assertIn("HttpOnly", response.headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", response.headers["Set-Cookie"])
        self.assertIsNone(self.request("/ws"))


class SubscriberReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_replay_includes_registration_during_start_post(self):
        # systemd becomes active at 12:03; the process and registration were at 12:00.
        started = AsyncMock()
        started.communicate.return_value = (b"Sun 2026-11-29 12:00:00 MSK\n", b"")
        journal = AsyncMock()
        journal.communicate.return_value = (
            b"MmSubscriberUpdate { issi: 2501206, groups: [2501], action: Register }\n", b"")
        old = dash.STATE.subscribers
        self.addCleanup(setattr, dash.STATE, "subscribers", old)
        dash.STATE.subscribers = {}
        with patch.object(dash.asyncio, "create_subprocess_exec", new=AsyncMock(side_effect=[started, journal])) as create, patch.object(dash, "broadcast", new=AsyncMock()):
            await dash.resync_subscribers()
        self.assertIn("ExecMainStartTimestamp", create.call_args_list[0].args)
        self.assertIn("Sun 2026-11-29 12:00:00 MSK", create.call_args_list[1].args)
        self.assertEqual(dash.STATE.subscribers[2501206]["groups"], [2501])

    async def test_replay_does_not_resurrect_deregistered_radio(self):
        journal = AsyncMock()
        journal.communicate.return_value = (
            b"MmSubscriberUpdate { issi: 2501206, groups: [2501], action: Register }\n"
            b"MmSubscriberUpdate { issi: 2501206, groups: [], action: Deregister }\n", b"")
        old = dash.STATE.subscribers
        self.addCleanup(setattr, dash.STATE, "subscribers", old)
        dash.STATE.subscribers = {}
        with patch.object(dash, "station_started_at", new=AsyncMock(return_value="2026-11-29 12:00:00")), patch.object(dash.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=journal)), patch.object(dash, "broadcast", new=AsyncMock()):
            await dash.resync_subscribers()
        self.assertEqual(dash.STATE.subscribers, {})


class RadioChannelTests(unittest.IsolatedAsyncioTestCase):
    def test_replay_sorts_monotonic_records_and_waits_for_d_release(self):
        setup = {"__MONOTONIC_TIMESTAMP":"1000000", "MESSAGE":"sending D-SETUP for NEW call call_id=35 gssi=2501"}
        speaker_end = {"__MONOTONIC_TIMESTAMP":"2000000", "MESSAGE":"group call ended uuid=x call_id=Some(35)"}
        active, released = dash.decode_radio_channels([speaker_end, setup])
        self.assertEqual(active, {35:2501})
        self.assertEqual(released, 0)
        release = {"__MONOTONIC_TIMESTAMP":"7000000", "MESSAGE":"-> DRelease { call_identifier: 35, disconnect_cause: ExpiryOfTimer }"}
        self.assertEqual(dash.decode_radio_channels([release, speaker_end, setup]), ({}, 7.0))

    def test_journald_binary_message_is_decoded(self):
        msg = "sending D-SETUP for NEW call call_id=8 gssi=2501"
        self.assertEqual(dash.decode_radio_channels([{"__MONOTONIC_TIMESTAMP":"1000000","MESSAGE":list(msg.encode())}])[0], {8:2501})

    async def test_current_boot_is_required_when_reading_radio_state(self):
        proc = AsyncMock()
        proc.communicate.return_value = (b"",b"")
        proc.returncode = 0
        with patch.object(dash.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)) as create:
            await dash.read_radio_channels("2026-11-29 09:51:59")
        self.assertIn("-b", create.call_args.args)
        self.assertIn("2026-11-29 09:51:59", create.call_args.args)

    async def test_busy_radio_waits_until_the_circuit_is_released(self):
        with patch.object(dash.STATE, "subscribers", {2501206:{"groups":[2501]}}), patch.object(dash, "station_started_at", new=AsyncMock(return_value="now")), patch.object(dash, "read_radio_channels", new=AsyncMock(side_effect=[({35:2501},0),({},0)])) as read, patch.object(dash.asyncio, "sleep", new=AsyncMock()) as sleep:
            result = await dash.wait_for_radio_idle(2501206)
        self.assertTrue(result["ok"])
        self.assertEqual(read.await_count, 2)
        sleep.assert_awaited_once()

    async def test_timeout_does_not_dispatch_a_message(self):
        ws = SimpleNamespace(send=AsyncMock())
        with patch.object(dash, "wait_for_radio_idle", new=AsyncMock(return_value={"ok":False,"error":"busy"})), patch.object(dash, "send_sds", new=AsyncMock()) as send:
            await dash.handle_text_request(ws, {"cmd":"send_sds","dest":2501206,"text":"TEST"})
        send.assert_not_awaited()
        import json
        result = json.loads(ws.send.call_args.args[0])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "busy")

    async def test_waiting_message_does_not_block_other_browser_commands(self):
        import asyncio
        import json
        entered = asyncio.Event()
        waiting = asyncio.Event()

        async def wait(*args):
            entered.set()
            await waiting.wait()

        class Browser:
            send = AsyncMock()

            async def __aiter__(self):
                yield json.dumps({"cmd":"send_sds","dest":2501206,"text":"TEST"})
                await entered.wait()
                yield json.dumps({"cmd":"reset_callsigns"})

        with patch.object(dash, "wait_for_radio_idle", new=wait), patch.object(dash, "send_sds", new=AsyncMock()) as send, patch.object(dash, "broadcast", new=AsyncMock()), patch.object(dash, "reset_callsigns", new=AsyncMock(return_value={"ok":True})) as reset:
            await asyncio.wait_for(dash.browser_handler(Browser()), 1)
        reset.assert_awaited_once()
        send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
