"""Reproducible longitudinal following tests. Synthetic boxes, never a game/device.

The real Following and Driver see only delayed, noisy pixel observations and
ego telemetry. The simple plant knows bumper separation, lead speed and FOV.
"""
from collections import deque
import math
from pathlib import Path
import random
import sys
import unittest
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'client'))
from lookout import Following,Sample
from navigation import Route
from pilot import Driver,Profile

DT=.02
STOP=8.+10./3.6
GO=STOP+9.


def lead(mode,t):
    if mode=='parked':
        return 0.
    if mode=='cruise' or t<=8.:
        return 10.
    return max(0.,10.-3.6*(t-8.)) if t<GO else min(10.,1.7*(t-GO))


def project(gap,fov,setback,rng,jitter_px=.35):
    # Horizontal FOV in degrees, 1.84 x 1.47 m lead, camera 1.25 m off ground.
    scale=480./math.tan(math.radians(fov)/2.)/(gap+setback)
    bottom=.44*540+1.25*scale
    def pixel(x,maxval):
        return min(maxval,max(0,round(x+rng.gauss(0.,jitter_px))))
    left,right=pixel(480-.92*scale,960),pixel(480+.92*scale,960)
    top,base=pixel(bottom-1.47*scale,540),pixel(bottom,540)
    return (('car',.94,left,top,right,base),)


class FollowingLoop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        line=np.zeros((1501,3))
        line[:,2]=np.arange(1501)
        cls.path=Route(line,[],[1],(0.,1500.),True)

    def simulate(self,mode,seed=162,*,fov=None,jitter_px=.35):
        parked=mode=='parked'
        if fov is None:
            fov=104. if parked else 80.
        setback=2.2 if fov>=104. else 1.7
        delay,actuation,braking=(9,6,5.25) if parked else (4,3,6.65)
        driver=Driver(self.path,Profile('synthetic',power=3.2,braking=5.15),.90)
        driver.cruise_limit=65.
        follow=Following()
        rng=random.Random(seed)
        v=(55. if parked else 50.)/3.6
        front=100.
        gap=40. if parked else 37.
        rear=front+gap
        depths=deque((gap-(lead(mode,0.)-v)*i*DT for i in range(delay,0,-1)),maxlen=delay+1)
        commands=deque([(0.,0.)]*actuation)
        gas=brake=0.
        rows=[]
        for i in range((900 if parked else 1900)+1):
            t=i*DT
            gap=rear-front
            self.assertGreater(gap,0.,f'{mode} seed {seed}: collision at {t:.2f}s, {v*3.6:.1f} km/h')
            rows.append((t,gap,v*3.6))
            depths.append(gap)
            # Camera at 10 Hz. A 50 Hz driver cannot see newer frames between samples.
            now=100.+t
            if i%5==0:
                boxes=project(depths[0],fov,setback,rng,jitter_px)
                sample=Sample(now-delay*DT,boxes,960,540,12,paint=True,presented=True)
            plan=follow.evaluate(sample,now,v*3.6,'high',engaged=True)
            f=dict(x=0.,y=0.,z=front-2.,yaw=0.,speed=v*3.6,packet=i,steer=0.,gas=gas,brake=brake,
                   gear=1 if v<7. else 2,auto_gear=True,auto_clutch=True,traffic=False,
                   front_guard=plan,velocity=(0.,0.,v))
            cmd=driver.step(f,now)
            self.assertTrue(0.<=cmd.gas<=1. and 0.<=cmd.brake<=1.)
            commands.append((cmd.gas*(1.-cmd.clutch),cmd.brake))
            demand,stop=commands.popleft()
            response=1.-math.exp(-DT/.105)
            gas+=response*(demand-gas)
            brake+=response*(stop-brake)
            next_v=max(0.,v+(2.91*gas-braking*brake-.19-.00035*v*v)*DT)
            front+=.5*(v+next_v)*DT
            rear+=.5*(lead(mode,t)+lead(mode,t+DT))*DT
            v=next_v
        return np.asarray(rows).T

    def test_constant_lead_at_36_kmh(self):
        _,gap,kmh=self.simulate('cruise')
        self.assertAlmostEqual(kmh[-250:].mean(),36.,delta=2.)
        self.assertLess(gap[-250:].mean(),40.)
        self.assertGreater(kmh.min(),1.)

    def test_stops_then_restarts_behind_lead(self):
        t,gap,kmh=self.simulate('restart')
        self.assertLess(kmh[(t>GO-2.) & (t<GO)].max(),.36)
        self.assertGreater(gap.min(),1.)
        self.assertGreater(kmh[(t>GO) & (t<GO+6.)].max(),1.8)
        self.assertGreater(kmh[-250:].mean(),25.)

    def test_wide_camera_late_images_weak_brakes_stationary_lead(self):
        # 104 degrees, 40 m gap, 55 km/h, 180 ms capture and 120 ms pedal delay.
        for seed in range(162,167):
            with self.subTest(seed=seed):
                _,_,kmh=self.simulate('parked',seed)
                self.assertLess(kmh[-100:].max(),.36)

    def test_ultrawide_parked_lead_no_second_launch(self):
        for jitter in (.35,1.2):
            for seed in range(312,317):
                with self.subTest(jitter=jitter,seed=seed):
                    _,gap,kmh=self.simulate('parked',seed,fov=120.,jitter_px=jitter)
                    self.assertGreater(gap.min(),1.)
                    self.assertLess(kmh[-100:].max(),.36)
                    stopped=np.flatnonzero(kmh<.36)[0]
                    self.assertLess(kmh[stopped:].max(),1.)

    def test_no_false_standstill_on_noisy_constant_lead(self):
        # Each of the four edges jitters independently. The lead never stops.
        for fov in (80.,104.):
            for seed in range(312,317):
                with self.subTest(fov=fov,seed=seed):
                    _,gap,kmh=self.simulate('cruise',seed,fov=fov,jitter_px=1.2)
                    self.assertGreater(kmh.min(),1.)
                    self.assertAlmostEqual(kmh[-250:].mean(),36.,delta=5.)
                    self.assertLess(gap[-250:].mean(),40.)


if __name__=='__main__':
    unittest.main()
