"""Operator setpoints, serialized with feed commands under the live job's lease."""
import threading
import time


def validate(data):
    if not isinstance(data, dict) or set(data) != {'speed_sps', 'duty_percent', 'revision', 'operator'}:
        raise ValueError('Supply conveyor speed, vibration duty and the displayed revision')
    speed, duty = data['speed_sps'], data['duty_percent']
    if type(speed) is not int or not 10 <= speed <= 5000:
        raise ValueError('Conveyor speed must be a whole number from 10 to 5000 steps/s')
    if type(duty) not in (int, float) or not 0 <= duty <= 100 or duty * 10 != round(duty * 10):
        raise ValueError('Vibration PWM must be 0 to 100% in steps of 0.1%')
    if type(data['revision']) is not int or data['revision'] < 0:
        raise ValueError('Invalid motor settings revision')
    if not isinstance(data['operator'], str) or not 1 <= len(data['operator']) <= 160:
        raise ValueError('Operator identity required')


class ManualMotors:
    def __init__(self, feed, settings, window, emit):
        self.feed = feed
        self.settings = settings
        self.window = window
        self.emit = emit
        self.lock = threading.Lock()
        self.values = {'speed_sps': settings['conveyor']['speed_steps_per_second'],
                       'duty_percent': settings['vibration_motor']['duty_percent']}
        self.feed.vibrate = self.values['duty_percent'] > 0
        self.rms_control = settings['vibration_motor'].get('rms_control')
        self.retry_vibration = False
        self.knob_revision = 0
        self.revision = 0
        self.last_result = None

    def _read_knob(self):
        # A heartbeat can still contain the old speed after a manual form update.
        # Only a new physical detent supersedes that update.
        lidar = getattr(self.feed.controller, 'lidar_feedback', None) or {}
        revision = lidar.get('knob_revision', 0)
        if revision > self.knob_revision and lidar.get('normal_sps') is not None:
            self.knob_revision = revision
            self.values['speed_sps'] = lidar['normal_sps']
            self.revision += 1

    def snapshot(self):
        with self.lock:
            self._read_knob()
            feedback = getattr(self.feed.controller, 'tray_feedback', None) or {}
            return dict(self.values, rms_control=self.rms_control, latest_rms=feedback.get('latest'), revision=self.revision, last_result=self.last_result,
                        available=self.window() is not None)

    def apply(self, command_id, data):
        window = self.window()
        if window is None:
            raise ValueError('Motor controls require a running job or a drained pause')
        with self.lock:
            self._read_knob()
            if data['revision'] != self.revision:
                raise ValueError('Settings changed since this page opened. Review the displayed values.')
        # The HTTP caller waits. The image reader, heartbeat and emergency stop do not.
        try:
            future = self.feed.worker.submit(self._apply, command_id, data, window)
        except RuntimeError as exc:
            raise ValueError('The job is finishing') from exc
        return future.result()

    def _apply(self, command_id, data, window):
        if self.window() != window:
            raise ValueError('Feed state changed before the update. Review the current job state.')
        with self.lock:
            self._read_knob()
            if data['revision'] != self.revision:
                raise ValueError('Motor settings changed before the update. Review the current values.')
            changes = [key for key in self.values if self.values[key] != data[key]]
        if self.retry_vibration and 'duty_percent' not in changes:
            changes.append('duty_percent')
        request = dict(id=command_id, operator=data['operator'], revision=data['revision'],
                       speed_sps=data['speed_sps'], duty_percent=data['duty_percent'],
                       state=window[0], previous_values=dict(self.values), requested_monotonic_ns=time.monotonic_ns())
        self.emit('motor_settings_requested', request)
        outcomes = {}
        result = dict(id=command_id, state='unchanged', outcomes=outcomes)
        acknowledgements = {}
        for key in changes:
            if self.window() != window:
                result.update(state='interrupted', message='Feed state changed during the update.')
                break
            value = data[key]
            restore_vibration = key == 'duty_percent' and (not self.feed.vibrate or self.retry_vibration)
            try:
                if key == 'speed_sps':
                    self.feed.controller.set_conveyor(self.settings['conveyor'], value)
                else:
                    self.feed.controller.set_vibration(self.settings['vibration_motor'], value)
                    self.rms_control = None  # An explicit duty edit selects manual PWM.
                    self.feed.vibrate = value > 0
                    self.retry_vibration = False
            except Exception as exc:
                # A lost response may follow an applied command. Never auto-replay it.
                with self.lock:
                    self.values[key] = None
                if key == 'duty_percent':
                    self.feed.vibrate = False
                    self.retry_vibration = True
                outcomes[key] = 'unconfirmed'
                result.update(state='unconfirmed', message=str(exc))
                break
            with self.lock:
                self.values[key] = value
            acknowledgements[key] = time.monotonic_ns()
            outcomes[key] = 'acknowledged'
            result['state'] = 'acknowledged'
            if restore_vibration and value and window[0] == 'running' and self.window() == window:
                try:
                    self.feed.controller.api('vibration/enabled', enabled=True)
                    outcomes['vibration_enable'] = 'acknowledged'
                    acknowledgements['vibration_enable'] = time.monotonic_ns()
                except Exception as exc:
                    self.retry_vibration = True
                    outcomes['vibration_enable'] = 'unconfirmed'
                    result.update(state='unconfirmed', message=str(exc))
        for key in changes:
            outcomes.setdefault(key, 'not_sent')
        with self.lock:
            if changes:
                self.revision += 1
            self.last_result = dict(result, revision=self.revision, operator=data['operator'])
        self.emit('motor_settings_result', dict(self.last_result, values=dict(self.values),
                                               acknowledged_monotonic_ns=acknowledgements,
                                               finished_monotonic_ns=time.monotonic_ns()))
        return result
