"""Verify the steering channel independently of pedal feedback.

The probe owns no input device. It returns only steering, and only while the
caller holds the car on the brakes with the clutch depressed. No probe for
moving starts. Ignore repeated polls of the same physics packet.
"""
from collections import deque
import math


def expected(axis, limit):
    return max(-1., min(1., axis / limit))


class ParkedCheck:
    BRAKE = .55
    SMALL = .035

    def __init__(self, limit):
        if not .15 <= limit <= 1.:
            raise ValueError('转向行程异常')
        self.limit = limit
        self.phase = 'brake'
        self.start = self.entered = self.last = self.packet = None
        self.axis = 0.
        self.hits = 0

    def _switch(self, phase, now):
        self.phase, self.entered, self.hits = phase, now, 0

    def step(self, f, now):
        if self.phase == 'done':
            raise ValueError('转向校验已结束')
        x, b = f['steer'], f['brake']
        if (not math.isfinite(now) or not -.45 <= f['speed'] <= .45 or
                not 0 <= f['gas'] <= .045 or not 0 <= b <= .75 or not -1 <= x <= 1 or
                f.get('manual') or f.get('online') or f.get('ai') or not f.get('live') or
                f.get('gear', -1) < 0 or f.get('control_lock_time', 0.) > .01):
            raise ValueError('转向校验中断')
        if self.start is None:
            self.start = self.entered = self.last = now
        dt = now - self.last
        if (not 0. <= dt <= .15 or now-self.start > 2.35 or
                self.packet is not None and f['packet'] < self.packet):
            raise ValueError('转向校验超时')
        if self.packet == f['packet']:
            return self.axis
        self.packet, self.last = f['packet'], now
        elapsed = now - self.entered
        if self.phase == 'brake':
            if abs(x) > .025:
                raise ValueError('方向未回正')
            if elapsed > .45:
                raise ValueError('制动无响应')
            if elapsed >= .055 and abs(b-self.BRAKE) < .06:
                self._switch('right', now)
                self.axis = self.SMALL
            return self.axis
        if abs(b-self.BRAKE) > .095:
            raise ValueError('制动校验中断')
        if self.phase in ('center', 'return'):
            if elapsed > .42:
                raise ValueError('方向未回正')
            self.hits = self.hits+1 if abs(x) < .009 else 0
            if self.hits >= 2:
                if self.phase == 'return':
                    self._switch('done', now)
                    return None
                self.axis = -self.SMALL
                self._switch('left', now)
            return self.axis
        positive = self.phase == 'right'
        reading = x if positive else -x
        target = abs(expected(self.axis, self.limit))
        if reading < -.014 or reading > target*1.30+.015:
            raise ValueError('转向方向或幅度异常')
        if elapsed > (.86 if positive else .4):
            raise ValueError('转向无响应')
        self.hits = self.hits+1 if abs(reading-target) < max(.009, target*.24) else 0
        if self.hits >= 2:
            self.axis = 0.
            self._switch('center' if positive else 'return', now)
        elif positive and elapsed > .17 and reading < .012:
            # Some sessions ignore small X writes until a larger input is seen.
            self.axis = min(.28, .84*self.limit, self.axis+min(.035, dt*.95))
        return self.axis


class SteeringWatch:
    """Look for a response to natural steering requests, allowing actuator lag."""
    def __init__(self, verified=False):
        self.verified = verified
        self.requests = deque(maxlen=64)
        self.bad = self.last_ack = self.last_packet = None

    def sent(self, target, now):
        self.requests.append((now, target))

    def check(self, f, now):
        if f['packet'] == self.last_packet:
            return True
        self.last_packet = f['packet']
        x = f['steer']
        recent = [(t, u) for t, u in self.requests if 0. <= now-t <= .13]
        if not recent or abs(recent[-1][1]) < .008:
            self.bad = None
            return True
        if any(abs(u) >= .008 and x*u > 0 and .50*abs(u) <= abs(x) <= 1.55*abs(u)
               for t, u in recent):
            self.verified, self.bad, self.last_ack = True, None, now
            return True
        if self.bad is None:
            self.bad = now
        return now-self.bad < .18
