"""Bounded braking after an automatic loss of road guidance in single-player EVO.

No I/O or driver acquisition. The caller owns the pre-existing consent, echo
verification and device. Fold F10, cancellation and manual takeover into manual
on every call. A None result ends that permission immediately.
"""
import math


def _normal(value):
    return ''.join(str(value).casefold().split()).replace('_','').replace('-','')


class BrakeHold:
    TIMEOUT = 8.0
    STOP_HOLD = 1.5
    MAX_AGE = .20
    REPEAT = .10

    def __init__(self):
        self.reset()

    @property
    def active(self):
        return self._session is not None

    def reset(self):
        self._session = None
        self._packet = self._stopped = None
        self._started = self._last = self._physical = 0.
        self._brake = 0.
        self._xyz = None
        self._speed = 0.

    @staticmethod
    def _check(f,now,fg,manual):
        if (not f or fg is not True or manual is not False or not math.isfinite(now)
                or f.get('live') is not True or f.get('status') != 2
                or f.get('online') is not False or f.get('ai') is not False
                or f.get('panic') or f.get('f10') or f.get('in_box') or f.get('pit')
                or f.get('wrong_way') or not 0<=f['gear']<=32
                or not 0<=f.get('age',0.)<=BrakeHold.MAX_AGE
                or not math.isfinite(f.get('control_lock_time',0.)) or f.get('control_lock_time',0.)>.01
                or _normal(f['track'])!='eifel' or _normal(f['layout'])!='freeroam'
                or _normal(f['session_name'])!='freeroam'):
            return None
        alone = f.get('solo') is True and not f.get('traffic') and f.get('active_cars')==1
        traffic = (f.get('traffic') is True and not f.get('solo') and f.get('opponents')
                   and len(f['opponents'])+1==f.get('active_cars'))
        if not (alone or traffic):
            return None
        identity = tuple(f[k] for k in ('track','layout','car','player_id','session','session_name','slot'))
        if (any(v is None for v in identity) or not f['car'] or type(f['packet']) is not int
                or not all(math.isfinite(f[k]) for k in ('x','y','z','yaw'))
                or not -.5<=f['speed']<=600 or not 0<=f['brake']<=1
                or not 0<=f['gas']<=1 or not -1<=f['steer']<=1):
            return None
        return identity

    def begin(self,f,now,echo_ok,fg,manual):
        """Only call on the transition from confirmed, echoed assistance to loss of guidance."""
        already_active = self.active
        self.reset()
        if already_active or echo_ok is not True:
            return False
        try:
            identity = self._check(f,now,fg,manual)
        except (KeyError,TypeError,ValueError,OverflowError):
            return False
        if identity is None:
            return False
        self._session = identity
        self._started = self._last = self._physical = now
        self._packet = f['packet']
        self._xyz = tuple(f[k] for k in 'xyz')
        self._speed = abs(f['speed'])
        if self._speed<=.10:
            self._stopped = now
        # Avoid dropping an existing brake request on the handover frame.
        self._brake = max(float(f['brake']),.42 if self._stopped is not None else .14)
        return True

    def step(self,f,now,fg,manual):
        """Yield steer, gas, brake, clutch. None always means release and stay released."""
        if not self.active:
            return None
        try:
            if (self._check(f,now,fg,manual)==self._session and self._last<=now
                    and now-self._started<self.TIMEOUT and now-self._physical<=self.MAX_AGE+1e-9
                    and (self._stopped is None or now-self._stopped<self.STOP_HOLD)
                    and f['packet']>=self._packet):
                dt = now-self._physical
                if f['packet']==self._packet:
                    # Frequent polls are not new physical frames. Never advance
                    # the pressure ramp or reset the freshness clock on these.
                    if dt<=self.REPEAT+1e-9:
                        self._last = now
                        return (0.,0.,self._brake,1.)
                elif dt>0.:
                    xyz = tuple(f[k] for k in 'xyz')
                    speed = abs(f['speed'])
                    if math.dist(self._xyz,xyz)<=5.+max(speed,self._speed)*dt/3.6:
                        if speed<=.10 and self._stopped is None:
                            self._stopped = now
                        elif speed>.10:
                            self._stopped = None
                        target = .45 if self._stopped is not None else min(.68,.37+speed*.005)
                        self._brake += max(-.42*dt,min(.85*dt,target-self._brake))
                        self._last = self._physical = now
                        self._packet,self._xyz,self._speed = f['packet'],xyz,speed
                        return (0.,0.,self._brake,1.)
        except (KeyError,TypeError,ValueError,OverflowError):
            pass
        self.reset()
        return None
