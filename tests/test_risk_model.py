"""Synthetic inputs only. No recorded trips, live capture or controls."""
import json
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE/'client'), str(BASE/'training')]
import risk_model as risk
import train_risk as train


APPROACH = [(1.,.5,.52,.048),(1.1,.5,.53,.053),(1.2,.5,.54,.058)]
CUT_IN = [(1.,.68,.57,.08),(1.1,.668,.577,.084),(1.2,.655,.586,.089)]


class WarningScore(unittest.TestCase):
    def test_short_invalid_stale_or_reused_timestamps(self):
        for rows in (None,[],APPROACH[:2],APPROACH[::-1],[APPROACH[0]]*3,
                     [(1.,.5,.4,.1),(1.2,.5,.4,.1),(1.5,.5,.4,.1)],
                     [(1.,.5,.4,.1),(1.01,.5,.4,.1),(1.02,.5,.4,.1)]):
            self.assertEqual(risk.predict(rows),0.)
        for row in ((1.2,.5,.4), (math.nan,.5,.4,.08), (1.2,math.inf,.4,.08),
                    (1.2,.5,-.4,.08), (1.2,.5,.4,.0), (1.2,.01,.4,.08)):
            self.assertEqual(risk.predict(APPROACH[:2]+[row]),0.)

    def test_center_closing_warning_and_single_frame_noise(self):
        self.assertGreater(risk.predict(APPROACH),train.THRESHOLD)
        quiet = [(1.+.1*i,.5,.56,w) for i,w in enumerate((.05,.06,.05))]
        self.assertLess(risk.predict(quiet),.1)
        retreat = [(t,x,y,w) for (t,*_),(_,x,y,w) in zip(APPROACH,APPROACH[::-1])]
        self.assertLess(risk.predict(retreat),.1)

    def test_cut_in_mirror_and_parallel_vehicle(self):
        approaching = risk.predict(CUT_IN)
        self.assertGreater(approaching,train.THRESHOLD)
        alternate = [(t+2.,1.-x,y,w) for t,x,y,w in CUT_IN]
        self.assertAlmostEqual(approaching,risk.predict(alternate),places=9)
        parallel = [(t,.5+2.25*w,y,w) for t,_,y,w in CUT_IN]
        self.assertLess(risk.predict(parallel),.15)
        self.assertEqual(approaching,risk.predict([(0.,.5,.4,.1)]+CUT_IN))

    def test_unavailable_or_corrupt_model_is_not_an_alarm(self):
        self.addCleanup(risk._load.cache_clear)
        for data in ('{}','broken','{"format": "wrong"}'):
            with patch.object(Path,'read_text',return_value=data):
                risk._load.cache_clear()
                self.assertEqual(risk.predict(CUT_IN),0.)
        with patch.object(Path,'read_text',side_effect=FileNotFoundError()):
            risk._load.cache_clear()
            self.assertEqual(risk.predict(CUT_IN),0.)

    def test_export_matches_runtime_and_invalid_coefficients_rejected(self):
        document = json.loads(risk.MODEL.read_text(encoding='utf-8'))
        bias,weights = risk.parameters(document)
        self.assertEqual(document['threshold'],train.THRESHOLD)
        self.assertEqual(document['source'],'synthetic')
        self.assertFalse(set(document['training']['families']) & set(train.NOVEL))
        for row in (CUT_IN,APPROACH):
            score = 1./(1.+np.exp(-bias-np.dot(weights,risk.features(row))))
            self.assertAlmostEqual(risk.predict(row),score,places=12)
        with self.assertRaises(ValueError):
            risk.parameters(dict(document,bias=math.nan))
        with self.assertRaises(ValueError):
            risk.parameters(dict(document,features=document['features'][::-1]))

    def test_fit_repeats_and_scene_splits_are_independent(self):
        x,y,_ = train.dataset('train',90)
        test,labels,_ = train.dataset('test',90)
        self.assertFalse(set(map(tuple,x)) & set(map(tuple,test)))
        repeated,expected,_ = train.dataset('train',90)
        np.testing.assert_array_equal(x,repeated)
        np.testing.assert_array_equal(y,expected)
        beta = train.fit(x,y)
        np.testing.assert_allclose(beta,train.fit(repeated,expected))
        p = 1./(1.+np.exp(-beta[0]-test@beta[1:]))
        self.assertGreater(train.metrics(labels,p)['auc'],.85)

    def test_held_out_families_and_tied_auc(self):
        x,y,_ = train.dataset('novel',320)
        bias,weights = risk.parameters(json.loads(risk.MODEL.read_text(encoding='utf-8')))
        score = 1./(1.+np.exp(-bias-x@weights))
        metrics = train.metrics(y,score)
        self.assertGreater(metrics['auc'],.85)
        self.assertGreater(metrics['recall'],.25)
        self.assertLess(metrics['fpr'],.05)
        self.assertEqual(train.metrics(y,np.full_like(y,.5))['auc'],.5)


if __name__=='__main__':
    unittest.main()
