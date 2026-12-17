from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import math, sys, unittest
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'client'))
import around_view as av
from lookout import Following, Sample


def cabin():
    img=np.full((540,960,3),165,dtype=np.uint8)
    img[180:365,230:274]=24
    img[333:490,410:555]=40
    img[240:320,295:695]=84
    return img


class Around(unittest.TestCase):
    def test_cabin_is_not_a_full_frame_lead(self):
        raw=('car',.56,2,326,217,537)
        for huge in [('motorcycle',.34,5,1,960,540),('car',.31,6,53,960,538),
                     ('car',.33,15,45,960,539),('car',.42,0,17,960,537)]:
            d=Mock()
            d.detect.return_value=[]
            self.assertTrue(av.cockpit(cabin()))
            boxes=av.verify_view(d,cabin(),[raw,huge])
            self.assertEqual(boxes,(raw,))
            d.detect.assert_called_once()
            f=Following()
            for t in (1.,1.1,1.2,1.3):
                p=f.evaluate(Sample(t,boxes,960,540,8,cockpit=True),t+.04,12,'high')
                self.assertEqual(p.cap,55/3.6)
            self.assertEqual(f.zones,(1,0,0))

    def test_real_bikes_buses_and_leads_keep_braking(self):
        huge=('car',.41,0,10,960,539)
        for label in ('car','truck','bus','motorcycle'):
            lead=(label,.66,390,200,580,370)
            d=Mock()
            d.detect.return_value=[]
            boxes=av.verify_view(d,cabin(),[lead,huge])
            self.assertEqual(boxes,(lead,))
            p=Following().evaluate(Sample(1.,boxes,960,540,8,cockpit=True),1.05,34,'high')
            self.assertEqual(p.cap,0)
            self.assertGreater(p.brake,0)

    def test_no_cockpit_no_relaxation(self):
        huge=('car',.41,0,10,960,539)
        self.assertEqual(av.verify_view(Mock(),np.full((540,960,3),95,np.uint8),[huge]),(huge,))
        strong=('car',.94,0,10,960,539)
        self.assertEqual(av.verify_view(Mock(),cabin(),[strong]),(strong,))
        left=('car',.65,1,321,218,537)
        self.assertEqual(Following().evaluate(Sample(1.,(left,),960,540,9),1.,22,'high').cap,0)

    def test_recheck_restores_vehicle_on_road(self):
        d=Mock()
        d.detect.return_value=[('truck',.91,130,45,282,130)]
        boxes=av.verify_view(d,cabin(),[('motorcycle',.43,2,3,959,539)])
        self.assertEqual(boxes,(('truck',.91,418,217,570,302),))
        self.assertEqual(Following().evaluate(Sample(1.,boxes,960,540,6,cockpit=True),1.01,22,'high').cap,0)

    def test_window_sector_becomes_forward(self):
        f=Following()
        for i,right in enumerate((210,225,254)):
            boxes=(('car',.68,0,320,right,536),)
            p=f.evaluate(Sample(2+i*.1,boxes,960,540,7,cockpit=True),2+i*.1,20,'high')
        self.assertEqual(p.cap,0)

    def test_risk_is_advisory(self):
        tr=[SimpleNamespace(at=t,center=x,bottom=y,left=x-w/2,right=x+w/2)
                for t,x,y,w in [(1.,.68,.57,.08),(1.1,.668,.577,.084),(1.2,.655,.586,.089)]]
        self.assertGreater(av.sectors([tr])[1],.80)
        self.assertEqual(av.sectors([tr[:2]])[1],0.)

    def test_virtual_mirror_has_to_be_present(self):
        d=Mock()
        d.detect.return_value=[('car',.6,130,24,187,72)]
        img=np.full((540,960,3),175,np.uint8)
        self.assertIsNone(av.mirror_view(d,img))
        d.detect.assert_not_called()
        img[:81,318:642]=42
        img[:36,325:635]=88
        self.assertEqual(av.mirror_view(d,img),1)

    def test_telemetry_sectors_age_and_yaw(self):
        car=lambda x,z:dict(x=x,z=z,y=0.,age=.05)
        f=dict(online=False,traffic=True,x=0.,y=0.,z=0.,yaw=0.,
               opponents=[car(0,12),car(0,-6),car(3,0),car(-4,0)])
        self.assertEqual(av.relative(f),'前 12m  后 6m  左 4m  右 3m')
        self.assertIn('前 4m',av.relative(dict(f,yaw=math.pi/2)))
        self.assertIsNone(av.relative(dict(f,traffic=False)))
        f['opponents'][0]['age']=.8
        self.assertIsNone(av.relative(f))
