import time
import unittest
from unittest.mock import Mock

from beanoflight.actuation_transport import ActuationPlan
from beanoflight.esp32_actuator import (
    GATE_GPIO_MAP,
    FIRMWARE_PROTOCOL,
    ESP32ActuatorService,
    ESP32ProtocolError,
    decode_protocol_line,
    encode_protocol_line,
    gate_indices_to_mask,
    host_to_source_ns,
)
from beanoflight.models import BeanRef


class ESP32ActuatorTests(unittest.TestCase):
    def test_manual_test_waits_for_board_ack_and_blocks_overlaps(self):
        service = ESP32ActuatorService()
        service.connected = service.synchronized = True
        request = service._queue_control("TEST")
        self.assertFalse(request.done.is_set())
        self.assertFalse(service.request_led_test())
        self.assertFalse(service._accept_plan(self._future_plan((0,)))[0])
        serial = Mock()
        service._send_control_requests(serial)
        fields = decode_protocol_line(serial.write.call_args.args[0])
        self.assertEqual(fields, ("TEST", "1"))
        self.assertFalse(request.done.is_set())
        service._handle_line(encode_protocol_line("ACK", 1, "TEST", 0, 100), 100000)
        self.assertTrue(request.done.is_set())
        self.assertFalse(request.error)
        self.assertTrue(service.control_status()["testing"])
        service._handle_line(
            encode_protocol_line("PONG", 2, 1100, 1000, FIRMWARE_PROTOCOL, "boot", "00000000", 0),
            1200000,
        )
        self.assertFalse(service.control_status()["testing"])

    def test_firmware_busy_is_reported_to_test_caller(self):
        service = ESP32ActuatorService()
        service.connected = service.synchronized = True
        request = service._queue_control("TEST")
        service._send_control_requests(Mock())
        service._handle_line(encode_protocol_line("ERR", 1, "BUSY", 100), 100000)
        self.assertTrue(request.done.is_set())
        self.assertIn("BUSY", request.error)

    def test_manual_test_observations_track_outputs_and_reset_on_next_test(self):
        service = ESP32ActuatorService(commissioning=True)
        service.connected = service.synchronized = True
        for sequence in range(2):
            request = service._queue_control("TEST")
            serial = Mock()
            service._send_control_requests(serial)
            request_id = decode_protocol_line(serial.write.call_args.args[0])[1]
            service._handle_line(encode_protocol_line("ACK", request_id, "TEST", 0, 100), 100000)
            self.assertTrue(request.done.is_set())
            self.assertEqual(service.control_status()['test_observations'], [])
            masks = [mask for channel in range(7) for mask in (1 << channel, 0)]
            for i, mask in enumerate(masks):
                board_us = sequence * 4000000 + i * 250000 + 100
                service._handle_line(encode_protocol_line(
                    "PONG", 99, board_us, board_us, FIRMWARE_PROTOCOL, "boot",
                    f"{mask:08X}", int(i < len(masks) - 1)), board_us * 1000 + 100000)
            observations = service.control_status()['test_observations']
            self.assertEqual([o['mask'] for o in observations], masks)
            self.assertFalse(service.control_status()['testing'])

    def test_expired_test_is_not_sent_later(self):
        service = ESP32ActuatorService()
        service.connected = service.synchronized = True
        request = service._queue_control("TEST")
        request.deadline_ns = 0
        serial = Mock()
        service._send_control_requests(serial)
        serial.write.assert_not_called()
        self.assertTrue(request.done.is_set())
        self.assertIn("expired", request.error)

    def test_stop_cancels_queued_test_before_any_output_is_energized(self):
        service = ESP32ActuatorService()
        service.connected = service.synchronized = True
        test = service._queue_control("TEST")
        stop = service._queue_control("ALL_OFF")
        serial = Mock()
        service._send_control_requests(serial)
        self.assertIn("cancelled", test.error)
        serial.write.assert_called_once()
        self.assertEqual(decode_protocol_line(serial.write.call_args.args[0]), ("ALL_OFF", "1"))
        service._handle_line(encode_protocol_line("ACK", 1, "ALL_OFF", 0, 100), 100000)
        self.assertTrue(stop.done.is_set())
        self.assertFalse(service.control_status()["testing"])

    def test_sorting_queue_blocks_manual_test_and_stop_clears_queue(self):
        service = ESP32ActuatorService()
        service.connected = service.synchronized = True
        self.assertTrue(service._accept_plan(self._future_plan((0,)))[0])
        self.assertFalse(service.request_led_test())
        service._queue_control("ALL_OFF")
        service._send_control_requests(Mock())
        self.assertTrue(service._plans.empty())
        self.assertEqual(service._results.qsize(), 1)

    def test_disconnect_discards_test_instead_of_replaying_after_reconnect(self):
        service = ESP32ActuatorService()
        service.connected = service.synchronized = True
        request = service._queue_control("TEST")
        service._fail_controls("Disconnected")
        self.assertEqual(request.error, "Disconnected")
        self.assertTrue(service._controls.empty())

    def test_populated_channels_follow_caml_left_to_right(self):
        self.assertEqual(GATE_GPIO_MAP, {-3: 7, -2: 6, -1: 5, 0: 4, 1: 3, 2: 2, 3: 1})

    def test_gate_mask_encodes_seven_physical_channels_in_reversed_order(self):
        for gate, mask in ((3, 1), (2, 2), (1, 4), (0, 8), (-1, 16), (-2, 32), (-3, 64)):
            with self.subTest(gate=gate):
                self.assertEqual(gate_indices_to_mask((gate,)), mask)
        self.assertEqual(gate_indices_to_mask((-3, -2, -1, 0, 1, 2, 3)), 127)
        self.assertEqual(gate_indices_to_mask((-1, 0, 1)), 28)
        for gate in (-10, -4, 4, 10):
            with self.subTest(gate=gate), self.assertRaises(ESP32ProtocolError):
                gate_indices_to_mask((gate,))

    def test_gate_states_decode_compact_board_mask(self):
        service = ESP32ActuatorService()
        for driver in range(1, 8):
            service._gate_mask = 1 << (driver - 1)
            self.assertEqual([gate for gate, on in service.gate_states.items() if on], [4 - driver])

    def test_old_or_unidentified_firmware_cannot_synchronize(self):
        for fields in ((1, 1000, 900), (1, 1000, 900, "beano-actuator-v1", "1234"),
                       (1, 1000, 900, "beano-actuator-v3-3valve", "1234", "00000000", 0)):
            with self.subTest(fields=fields):
                service = ESP32ActuatorService()
                service.synchronized = True
                with self.assertRaises(ESP32ProtocolError):
                    service._handle_line(encode_protocol_line("PONG", *fields), 1_100_000)
                self.assertFalse(service.synchronized)
                self.assertEqual(len(service._clock_samples), 0)

    def test_matching_firmware_synchronizes(self):
        service = ESP32ActuatorService()
        for request in range(3):
            service._handle_line(
                encode_protocol_line("PONG", request, 1000, 900, FIRMWARE_PROTOCOL, "1234", "00000000", 0),
                1_100_000,
            )
        self.assertTrue(service.synchronized)

    def test_admission_rejects_unpopulated_channel_before_queueing(self):
        service = ESP32ActuatorService()
        service.connected = service.synchronized = True
        plan = self._future_plan((0, 4))
        accepted, detail = service._accept_plan(plan)
        self.assertFalse(accepted)
        self.assertIn("gate 4 has no ESP32 GPIO", detail)
        self.assertTrue(service._plans.empty())
        self.assertEqual(service.plans_rejected, 1)

    def test_scheduled_channels_reach_board_as_compact_mask(self):
        for gates, mask in (
            ((3,), "00000001"),
            ((2,), "00000002"),
            ((1,), "00000004"),
            ((0,), "00000008"),
            ((-1,), "00000010"),
            ((-2,), "00000020"),
            ((-3,), "00000040"),
            ((-3, -2, -1, 0, 1, 2, 3), "0000007F"),
        ):
            with self.subTest(gates=gates):
                service = ESP32ActuatorService()
                service.connected = service.synchronized = True
                service._clock_offset_ns = 0
                self.assertTrue(service._accept_plan(self._future_plan(gates))[0])
                serial = Mock()
                self.assertEqual(service._send_queued_plans(serial), 1)
                fields = decode_protocol_line(serial.write.call_args.args[0])
                self.assertEqual(fields[0], "SCHEDULE")
                self.assertEqual(fields[3], mask)

    def test_commissioning_allows_manual_test_but_rejects_sorting(self):
        service = ESP32ActuatorService(commissioning=True)
        service.connected = service.synchronized = True
        accepted, reason = service._accept_plan(self._future_plan((3,)))
        self.assertFalse(accepted)
        self.assertIn("commissioning", reason)
        self.assertTrue(service._plans.empty())
        self.assertTrue(service.request_led_test())
        self.assertFalse(service.control_status()['sorting_enabled'])

    def test_status_exposes_physical_wiring_and_actual_test_order(self):
        status = ESP32ActuatorService().control_status()
        self.assertEqual([c['physical_valve'] for c in status['channels']],
                         ['V7', 'V6', 'V5', 'V4', 'V3', 'V2', 'V1'])
        self.assertEqual(status['test_sequence'],
                         ['V1 (+V3)', 'V2 (+V2)', 'V3 (+V1)', 'V4 (V0)',
                          'V5 (-V1)', 'V6 (-V2)', 'V7 (-V3)'])

    @staticmethod
    def _future_plan(gates):
        now_ns = time.monotonic_ns()
        return ActuationPlan(
            decision_id="decision-1",
            bean_ref=BeanRef("test-run", 1),
            gate_indices=gates,
            open_monotonic_ns=now_ns + 1_000_000_000,
            close_monotonic_ns=now_ns + 1_010_000_000,
            crossing_monotonic_ns=now_ns + 1_005_000_000,
            open_source_ns=1_000_000_000,
            close_source_ns=1_010_000_000,
            crossing_source_ns=1_005_000_000,
            run_clock_source_ns=0,
            run_clock_monotonic_ns=now_ns,
            run_clock_scale_ppb=1_000_000_000,
        )

    def test_crc_protocol_round_trip_and_corruption_detection(self):
        line = encode_protocol_line("SCHEDULE", 7, 3, "00000002", 1000, 2000)
        self.assertEqual(
            decode_protocol_line(line),
            ("SCHEDULE", "7", "3", "00000002", "1000", "2000"),
        )
        with self.assertRaises(ESP32ProtocolError):
            decode_protocol_line(line.replace("1000", "1001"))

    def test_host_timestamp_maps_back_to_replay_source_clock(self):
        anchor_ns = time.monotonic_ns()
        plan = ActuationPlan(
            "decision-1",
            BeanRef("clock-run", 1),
            (0,),
            anchor_ns + 10_000_000,
            anchor_ns + 20_000_000,
            anchor_ns + 15_000_000,
            10_000_000,
            20_000_000,
            15_000_000,
            0,
            anchor_ns,
            500_000_000,
        )
        self.assertEqual(host_to_source_ns(plan, anchor_ns + 8_000_000), 4_000_000)


if __name__ == "__main__":
    unittest.main()
